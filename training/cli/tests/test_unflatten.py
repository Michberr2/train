"""A Python file written flat (one space for every nested line) is set out in blocks again."""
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


class Unflatten(unittest.TestCase):
    def test_flat_classes_get_their_blocks(self):
        got = nalu_agent.unflatten_python(FLAT)
        scope = {}
        exec(got, scope)
        self.assertEqual(scope["Square"](3).area(), 9)
        self.assertIn("    def area(self):\n        return self.side ** 2", got)

    def test_loops_branches_and_open_brackets(self):
        got = nalu_agent.unflatten_python(FLAT_TEST)
        compile(got, "t.py", "exec")
        self.assertIn("            if n:\n                self.assertTrue(n)\n            else:\n                self.assertFalse(n)", got)
        self.assertIn("\ndef main():\n    unittest.main()", got)

    def test_text_that_compiles_or_is_not_flat_is_left_alone(self):
        good = "def f(x):\n    return x\n"
        self.assertEqual(nalu_agent.unflatten_python(good), good)
        mixed = "def f(x):\n    if x:\n     return 1\n  return 2\n"  # broken, but not the flat pattern
        self.assertEqual(nalu_agent.unflatten_python(mixed), mixed)
        with_string = 'def f():\n x = """a\n b"""\n return x\n'
        self.assertEqual(nalu_agent.unflatten_python(with_string), with_string)

    def test_what_cannot_be_made_to_compile_is_left_alone(self):
        bad = "def f(x):\n return x +\n"
        self.assertEqual(nalu_agent.unflatten_python(bad), bad)


if __name__ == "__main__":
    unittest.main()
