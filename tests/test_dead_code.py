"""The dead-code check passes on this repository and catches what it is for."""

from pathlib import Path
import tempfile
import unittest

from scripts import check_dead_code


class DeadCodeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.write("pyproject.toml", '[project.scripts]\napp = "flow_controller.app:main"\n')
        self.write("flow_controller/app.py", "def main():\n    pass\n")

    def write(self, path, text):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")

    def test_repository_has_no_dead_code(self):
        self.assertEqual(check_dead_code.unused_code(check_dead_code.ROOT), [])

    def test_unused_code_is_reported_even_when_a_test_or_itself_calls_it(self):
        self.write("flow_controller/app.py",
                   "def main():\n    pass\n"
                   "class Session:\n"
                   "    def abort(self):\n        return self.abort()\n"
                   "    def paintEvent(self, event):\n        pass\n")
        self.write("tests/test_app.py", "from flow_controller.app import Session\nSession().abort()\n")
        self.assertEqual(check_dead_code.unused_code(self.root),
                         ["flow_controller/app.py: Session",
                          "flow_controller/app.py: Session.abort"])

    def test_unused_file_does_not_keep_the_code_it_calls(self):
        self.write("flow_controller/widgets.py", "class Banner:\n    pass\nclass Card:\n    pass\n")
        self.write("flow_controller/app.py",
                   "from .widgets import Card\ndef main():\n    Card()\n")
        self.write("spike.py", "from flow_controller.widgets import Banner\nBanner()\n")
        self.assertEqual(check_dead_code.unused_code(self.root),
                         ["spike.py", "flow_controller/widgets.py: Banner"])

    def test_names_looked_up_as_text_count_as_used(self):
        self.write("flow_controller/app.py",
                   "def main():\n    getattr(Session(), 'zero_all')()\n    animate(b'level')\n"
                   "class Session:\n    def zero_all(self):\n        pass\n"
                   "    def level(self):\n        pass\n")
        self.assertEqual(check_dead_code.unused_code(self.root), [])


if __name__ == "__main__":
    unittest.main()
