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

    def test_a_broken_page_is_still_read(self):
        self.assertIn("half a page", a.read_page("<html><body><p>half a page<a href='/x'>go", "https://shop.example.com/"))


class FromTheSite(unittest.TestCase):
    TASK = "What are the first three book titles in the Mystery category on shop.example.com?"

    def agent(self, pages):
        one = a.Agent.__new__(a.Agent)
        one.__dict__["_web_read"] = list(pages)
        return one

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


class SiteNames(unittest.TestCase):
    def test_sites_are_told_from_files_and_mail(self):
        for yes in ("books.toscrape.com", "see https://example.org/a?b=1", "www.va.gov"):
            self.assertTrue(a._SITE_RE.search(yes), yes)
        for no in ("app.py", "sam@example.com", "node.js", "3.0.0", "README.md"):
            self.assertFalse(a._SITE_RE.search(no), no)


if __name__ == "__main__":
    unittest.main()
