import tempfile
import unittest
from pathlib import Path

from shop.files import UnsafePath, safe_join, save_upload


class FileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "uploads"
        self.root.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_traversal_refused(self):
        for name in ("../secret.png", "a/../../x.png", "/etc/passwd.png"):
            with self.assertRaises(UnsafePath):
                safe_join(self.root, name)

    def test_sibling_prefix_refused(self):
        sibling = Path(self.tmp.name) / "uploads-evil"
        sibling.mkdir()
        with self.assertRaises(UnsafePath):
            safe_join(self.root, "../uploads-evil/x.png")

    def test_save(self):
        path = save_upload(self.root, "img/a.PNG", b"data")
        self.assertEqual(path.read_bytes(), b"data")
        with self.assertRaises(UnsafePath):
            save_upload(self.root, "run.exe", b"x")
