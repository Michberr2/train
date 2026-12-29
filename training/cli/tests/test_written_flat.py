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

    def test_files_that_compile_or_are_broken_another_way_are_not(self):
        self.assertFalse(nalu_agent.written_flat("def f(x):\n    return x\n"))
        self.assertFalse(nalu_agent.written_flat("def f(x):\n    if x:\n     return 1\n  return 2\n"))
        self.assertFalse(nalu_agent.written_flat("x = 1\ny = (\n"))
        self.assertFalse(nalu_agent.written_flat("if x:\n y = 1\n"))  # one space, but it compiles


if __name__ == "__main__":
    unittest.main()
