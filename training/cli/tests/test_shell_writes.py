"""Source files are written with the write tool, not through a command that loses their line breaks."""
import unittest

import nalu_agent

R = nalu_agent._SHELL_WRITES_CODE_RE


class ShellWrites(unittest.TestCase):
    def test_text_pushed_into_a_source_file_is_caught_with_its_path(self):
        self.assertEqual(R.search("mkdir -p geometry && touch geometry/__init__.py && echo 'class Circle: def __init__(self, r): self.r = r' > geometry/shapes.py").group(1), "geometry/shapes.py")
        self.assertEqual(R.search('printf "import sys\\nprint(1)\\n" > t.py').group(1), "t.py")
        self.assertEqual(R.search("cat > app.js << 'EOF'\nconsole.log(1)\nEOF").group(1), "app.js")
        self.assertEqual(R.search("cat << EOF > tests/test_a.py\nx\nEOF").group(1), "tests/test_a.py")

    def test_ordinary_commands_are_left_alone(self):
        for cmd in ("python3 grep.py buy notes.txt", "touch geometry/__init__.py", "python3 -m pytest tests -q > out.txt", "echo done", "echo 'buy milk' > notes.txt",
                    "python3 run.py > result.json", "grep -c 'x' a.py", "echo hi | python3 t.py", "cat a.py", "git diff > change.patch"):
            self.assertIsNone(R.search(cmd), cmd)


if __name__ == "__main__":
    unittest.main()
