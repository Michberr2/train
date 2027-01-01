"""A question about a web site is answered from the site: pages are read as words and full link addresses, and an answer
that was never read from the site, or quotes what no page said, is not accepted."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import nalu_agent as a  # noqa: E402

SHOP = """<html><head><title> Mystery | Shop </title><style>.x{}</style></head><body>
<script>var hidden = "never shown"</script>
<ul><li><a href="../travel_2/index.html">Travel</a></li><li><a href="index.html#top">Mystery</a></li></ul>
<h1>Mystery</h1>
<article><h3><a href="../../sharp-objects_997/index.html" title="Sharp Objects">Sharp Objects</a></h3><p>£47.82</p></article>
<article><h3><a href="../../in-a-dark_963/index.html" title="In a Dark, Dark Wood">In a Dark, Dark ...</a></h3><p>£19.63</p></article>
<a href="mailto:x@example.com">Mail us</a><a href="javascript:void(0)">Menu</a>
</body></html>"""
URL = "https://shop.example.com/catalogue/category/books/mystery_3/index.html"


class ReadPage(unittest.TestCase):
    def test_words_in_order_full_names_and_full_addresses(self):
        page = a.read_page(SHOP, URL)
        self.assertIn("PAGE: Mystery | Shop", page)
        self.assertLess(page.index("Sharp Objects"), page.index("In a Dark, Dark Wood"))
        self.assertIn("In a Dark, Dark Wood", page)  # the hover title, not only the shortened name
        self.assertIn("£47.82", page)
        self.assertIn("-> https://shop.example.com/catalogue/category/sharp-objects_997/index.html", page)
        self.assertIn("-> https://shop.example.com/catalogue/category/books/travel_2/index.html", page)
        for hidden in ("never shown", "mailto:", "javascript:", ".x{}"):
            self.assertNotIn(hidden, page)

    def test_the_link_that_is_asked_for_is_listed_first_and_the_size_is_kept(self):
        many = "".join(f'<a href="/c/{n}.html">Shelf {n}</a>' for n in range(400)) + '<a href="/c/mystery.html">Mystery</a>'
        page = a.read_page(f"<html><body>{'word ' * 3000}{many}</body></html>", "https://shop.example.com/", wanted="first three mystery titles", size=3000)
        self.assertLessEqual(len(page), 3200)
        links = page[page.index("LINKS ON IT") :]
        self.assertLess(links.index("Mystery -> https://shop.example.com/c/mystery.html"), links.index("Shelf 0"))

    def test_a_menu_is_left_out_of_the_words_but_its_links_stay_and_the_asked_one_is_first(self):
        html = ("<html><body><aside><ul>" + "".join(f'<li><a href="/c/{n}.html"> Shelf {n} </a></li>' for n in range(30))
                + '<li><a href="/c/mystery_3.html">\n Mystery \n</a></li></ul></aside><main-part><p>Welcome to the shop.</p></main-part></body></html>')
        page = a.read_page(html, "https://books.example.com/", wanted="first three book titles in the Mystery category on books.example.com")
        words, links = page.split("LINKS ON IT")
        self.assertIn("Welcome to the shop.", words)
        self.assertNotIn("Shelf 3", words)
        self.assertTrue(links.split("\n")[1].startswith("- Mystery -> https://books.example.com/c/mystery_3.html"), links[:200])
        self.assertIn("Shelf 3 ->", links)

    def test_a_broken_page_is_still_read(self):
        self.assertIn("half a page", a.read_page("<html><body><p>half a page<a href='/x'>go", "https://shop.example.com/"))


class FromTheSite(unittest.TestCase):
    TASK = "What are the first three book titles in the Mystery category on shop.example.com?"

    def agent(self, pages):
        one = a.Agent.__new__(a.Agent)
        one.__dict__["_web_read"] = list(pages)
        return one

    def test_today_in_a_question_about_this_folder_needs_no_web_search(self):
        said = "Nothing is due today: 14 posts are held until their pictures are approved."
        fresh = self.agent([])
        self.assertIn("lookup", fresh._not_from_the_site("is anything going out today?", said))  # nothing was looked at
        looked = self.agent([])
        looked.__dict__["_looked_here"] = 2
        self.assertEqual(looked._not_from_the_site("is anything going out today?", said), "")
        self.assertIn("lookup", looked._not_from_the_site("who won the game today?", "The Jets won."))  # the world, whatever was read here
        self.assertIn("have not read it", looked._not_from_the_site(self.TASK, "They are 'Gone Girl' and 'The Silent Patient'."))

    def test_an_answer_with_nothing_read_is_sent_back(self):
        self.assertIn("have not read it", self.agent([])._not_from_the_site(self.TASK, "They are 'Gone Girl' and 'The Silent Patient'."))
        self.assertIn("have not read it", self.agent([])._not_from_the_site(self.TASK, "I cannot browse, but they are 'Gone Girl' and 'The Silent Patient'."))

    def test_saying_plainly_that_it_could_not_be_read_stands(self):
        self.assertEqual(self.agent([])._not_from_the_site(self.TASK, "I could not read that site: it did not answer."), "")

    def test_names_that_no_page_said_are_sent_back_and_real_ones_stand(self):
        page = a.read_page(SHOP, URL)
        self.assertIn("Gone Girl", self.agent([page])._not_from_the_site(self.TASK, "The first are 'Gone Girl', 'The Silent Patient' and 'Sharp Objects'."))
        self.assertEqual(self.agent([page])._not_from_the_site(self.TASK, "The first two are 'Sharp Objects' and 'In a Dark, Dark Wood'."), "")

    def test_a_name_added_from_memory_is_sent_back(self):
        page = a.read_page(SHOP, URL)
        said = self.agent([page])._not_from_the_site(self.TASK, "The first is 'Sharp Objects' by Gillian Flynn and then 'In a Dark, Dark Wood' by Moira Allen.")
        self.assertIn("Gillian Flynn", said)
        self.assertIn("Moira Allen", said)
        self.assertEqual(self.agent([page + " by Gillian Flynn"])._not_from_the_site(self.TASK, "The first is 'Sharp Objects' by Gillian Flynn."), "")

    def test_requests_that_name_no_site_are_left_alone(self):
        self.assertEqual(self.agent([])._not_from_the_site("fix the bug in cart.py", "Fixed 'total' and 'count'."), "")


class LookedUp(unittest.TestCase):
    RESULTS = """<div class="result"><a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fen.wikipedia.org%2Fwiki%2FList_of_Super_Bowl_champions&amp;rut=abc">List of <b>Super Bowl</b> champions</a>
<a class="result__snippet" href="//duckduckgo.com/l/?uddg=x">The <b>most recent</b> game was won by the Example Team.</a></div>
<div class="result"><a class="result__a" href="https://duckduckgo.com/y.js?ad_domain=shop.example">Buy tickets</a><a class="result__snippet" href="#">An advertisement</a></div>
<div class="result"><a class="result__a" href="https://example.org/winners">Winners &amp; scores</a></div>"""

    def test_results_are_read_with_their_real_addresses_and_no_advertisements(self):
        found = a.search_results(self.RESULTS)
        self.assertEqual(found[0], ("List of Super Bowl champions", "https://en.wikipedia.org/wiki/List_of_Super_Bowl_champions", "The most recent game was won by the Example Team."))
        self.assertEqual(found[1], ("Winners & scores", "https://example.org/winners", ""))
        self.assertEqual(len(found), 2)

    def test_questions_about_the_present_go_to_the_tools_and_plain_ones_do_not(self):
        for q in ("Who won the most recent Super Bowl?", "What is the newest stable Python version?", "what's the weather in Paris today?", "What does the Wikipedia page on llamas say about their lifespan?"):
            self.assertTrue(a.wants_agent(q), q)
        for q in ("What is the capital of France?", "write me a poem about the news", "explain recursion", "hey, how are you?"):
            self.assertFalse(a.wants_agent(q), q)

    def agent(self, pages):
        one = a.Agent.__new__(a.Agent)
        one.__dict__["_web_read"] = list(pages)
        return one

    def test_memory_is_not_an_answer_about_the_present(self):
        q = "Who won the most recent Super Bowl?"
        self.assertIn("lookup", self.agent([])._not_from_the_site(q, "The Kansas City Chiefs won it in 2023."))
        self.assertIn("lookup", self.agent([])._not_from_the_site(q, "I couldn't find it. However, based on my knowledge, the Chiefs won in 2023."))
        self.assertEqual(self.agent([])._not_from_the_site(q, "I could not look that up just now."), "")
        self.assertEqual(self.agent(["Searched on ... The most recent game was won by the Example Team."])._not_from_the_site(q, "The Example Team won it."), "")

    def test_a_question_about_files_here_is_not_a_question_about_the_world(self):
        self.assertEqual(self.agent([])._not_from_the_site("what is the latest commit in this repo?", "It is abc123."), "")


class Place(unittest.TestCase):
    def test_time_and_weather_are_set_out_in_both_kinds_of_degrees(self):
        from datetime import datetime, timezone

        spot = {"name": "Paris", "admin1": "Ile-de-France", "country": "France", "timezone": "Europe/Paris"}
        weather = {"timezone": "Europe/Paris", "current": {"temperature_2m": 5.2, "apparent_temperature": 1.0, "weather_code": 3, "wind_speed_10m": 16.6},
                   "daily": {"temperature_2m_max": [10.5], "temperature_2m_min": [2.0], "precipitation_probability_max": [40]}}
        out = a.place_report(spot, weather, datetime(2027, 1, 1, 3, 0, tzinfo=timezone.utc))
        self.assertIn("PLACE: Paris, Ile-de-France, France", out)
        self.assertIn("LOCAL TIME NOW: 4:00 AM on Friday, January 1, 2027 (Europe/Paris)", out)
        self.assertIn("WEATHER NOW: 5\u00b0C (41\u00b0F), feels like 1\u00b0C (34\u00b0F), overcast, wind 17 km/h (10 mph)", out)
        self.assertIn("TODAY: high 10\u00b0C (51\u00b0F), low 2\u00b0C (36\u00b0F), chance of rain or snow 40%", out)

    def test_a_reply_with_parts_missing_still_gives_the_time(self):
        out = a.place_report({"name": "Tokyo", "country": "Japan", "timezone": "Asia/Tokyo"}, {})
        self.assertIn("PLACE: Tokyo, Japan", out)
        self.assertIn("(Asia/Tokyo)", out)
        self.assertNotIn("WEATHER NOW", out)

    def test_weather_and_time_questions_go_to_the_tools(self):
        for q in ("What's the weather in Paris today?", "What time is it in Tokyo right now?", "what is the temperature in Denver?"):
            self.assertTrue(a.wants_agent(q), q)


class MadeUpAddress(unittest.TestCase):
    def agent(self, said, pages=()):
        import contextlib, io
        one = a.Agent.__new__(a.Agent)
        one.__dict__.update({"_web_read": list(pages), "_said": said})
        one._sub = lambda *k, **kw: None
        return one

    def test_a_guessed_inner_address_becomes_the_front_page(self):
        one = self.agent("first three mystery titles on books.example.com")
        self.assertEqual(one._front_page_if_made_up("https://books.example.com/catalogue/mystery_1/index.html"), "https://books.example.com/")

    def test_addresses_that_were_given_or_listed_are_opened_as_they_are(self):
        url = "https://books.example.com/catalogue/mystery_3/index.html"
        self.assertEqual(self.agent(f"summarize {url}")._front_page_if_made_up(url), url)
        self.assertEqual(self.agent("x", [f"LINKS ON IT\n- Mystery -> {url}"])._front_page_if_made_up(url), url)
        self.assertEqual(self.agent("what does books.example.com/about say")._front_page_if_made_up("https://books.example.com/about"), "https://books.example.com/about")
        # once the site has been read, its other pages may be tried
        self.assertEqual(self.agent("x", ["ADDRESS: https://books.example.com/\nLINKS ON IT\n- Home -> https://books.example.com/index.html"])._front_page_if_made_up("https://books.example.com/page-2.html"), "https://books.example.com/page-2.html")
        self.assertEqual(self.agent("x")._front_page_if_made_up("https://books.example.com/"), "https://books.example.com/")


class SiteNames(unittest.TestCase):
    def test_sites_are_told_from_files_and_mail(self):
        for yes in ("books.toscrape.com", "see https://example.org/a?b=1", "www.va.gov"):
            self.assertTrue(a._SITE_RE.search(yes), yes)
        for no in ("app.py", "sam@example.com", "node.js", "3.0.0", "README.md"):
            self.assertFalse(a._SITE_RE.search(no), no)


if __name__ == "__main__":
    unittest.main()
