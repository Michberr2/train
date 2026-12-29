"""A Python file written flat (one space for every nested line) is noticed, so it is asked for again as plain text."""
import unittest

import nalu_agent

FLAT = """class Circle:
 def __init__(self, radius):
 self.radius = radius
 def area(self):
 return 3.14159 * self.radius ** 2

class Square:
 def __init__(self, side):
 self.side = side
 def area(self):
 return self.side ** 2
"""

FLAT_TEST = """import unittest
from geometry.shapes import Circle, Square

class TestShapes(unittest.TestCase):
 def test_square_area(self):
 self.assertEqual(Square(3).area(), 9)
 def test_many(self):
 for n in range(3):
 if n:
 self.assertTrue(n)
 else:
 self.assertFalse(n)
 self.assertEqual(
 Square(2).area(),
 4,
 )

def main():
 unittest.main()

if __name__ == "__main__":
 main()
"""


class WrittenFlat(unittest.TestCase):
    def test_flat_files_are_noticed(self):
        self.assertTrue(nalu_agent.written_flat(FLAT))
        self.assertTrue(nalu_agent.written_flat(FLAT_TEST))

    def test_a_few_lines_that_differ_do_not_hide_it(self):
        text = FLAT + 'def f(x):\n """Says\n    more."""\n return x\n'
        self.assertTrue(nalu_agent.written_flat(text))

    def test_files_that_compile_or_are_broken_another_way_are_not(self):
        self.assertFalse(nalu_agent.written_flat("def f(x):\n    return x\n"))
        self.assertFalse(nalu_agent.written_flat("def f(x):\n    if x:\n     return 1\n  return 2\n"))
        self.assertFalse(nalu_agent.written_flat("x = 1\ny = (\n"))
        self.assertFalse(nalu_agent.written_flat("if x:\n y = 1\n"))  # one space, but it compiles


class FromDepths(unittest.TestCase):
    FLAT_F = "def f(items):\n total = 0\n for x in items:\n if x:\n total += x\n return total\n\nprint(f([1, 2]))\n"

    def test_lines_are_set_out_by_their_numbers(self):
        got = nalu_agent.from_depths(self.FLAT_F, "```\n0|def f(items):\n1|total = 0\n1|for x in items:\n2|if x:\n3|total += x\n1|return total\n\n0|print(f([1, 2]))\n```")
        self.assertEqual(got, "def f(items):\n    total = 0\n    for x in items:\n        if x:\n            total += x\n    return total\n\nprint(f([1, 2]))\n")

    def test_a_body_counted_from_zero_is_still_read_right(self):
        got = nalu_agent.from_depths(self.FLAT_F, "0|def f(items):\n0|total = 0\n0|for x in items:\n1|if x:\n2|total += x\n0|return total\n0|print(f([1, 2]))")
        self.assertIn("    for x in items:\n        if x:\n            total += x\n    return total", got)

    def test_a_changed_or_missing_line_or_a_file_that_would_not_compile_gives_nothing(self):
        self.assertIsNone(nalu_agent.from_depths(self.FLAT_F, "0|def f(items):\n1|total = 1\n1|for x in items:\n2|if x:\n3|total += x\n1|return total\n0|print(f([1, 2]))"))
        self.assertIsNone(nalu_agent.from_depths(self.FLAT_F, "0|def f(items):\n1|total = 0"))
        self.assertIsNone(nalu_agent.from_depths(self.FLAT_F, "0|def f(items):\n1|total = 0\n1|for x in items:\n1|if x:\n1|total += x\n1|return total\n0|print(f([1, 2]))"))


if __name__ == "__main__":
    unittest.main()
