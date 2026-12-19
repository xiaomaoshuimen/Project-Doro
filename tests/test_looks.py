"""全部形象包均在临时目录构造，可在不带任何私人图片的公开副本中运行。"""
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from ui import looks


class LookTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.public = self.root / "public"
        self.private = self.root / "private"
        self.pack = self.public / "default"

    def image(self, path, w=16, h=16):
        image = QImage(w, h, QImage.Format_ARGB32)
        image.fill(Qt.blue)
        self.assertTrue(image.save(str(path), "PNG"))

    def write(self, folder, *items):
        folder.mkdir(parents=True, exist_ok=True)
        self.image(folder / "立绘.png", 12, 16)
        data = {"version": 1, "name": "小云", "looks": items}
        (folder / "config.json").write_text(json.dumps(data, ensure_ascii=False), "utf8")

    def item(self, key="one", **fields):
        return {"id": key, "name": "静坐", "file": "立绘.png"} | fields

    def scan(self):
        return looks.discover(self.public, self.private)

    def test_order_first_id_wins_and_private_cannot_replace_public(self):
        self.assertEqual(self.scan(), {})
        self.write(self.public / "abc", self.item("abc"), self.item("one"))
        self.write(self.pack, self.item(), self.item(name="同名"))
        self.write(self.private / "doro", self.item("doro"), self.item("one"))
        self.write(self.private / "abc", self.item("last"))
        self.write(self.private / "ignored" / "nested", self.item("nested"))
        found = self.scan()
        self.assertEqual(list(found), ["doro", "one", "abc", "last"])
        self.assertEqual(found["one"].path.parent, self.pack)
        self.assertEqual(found["one"].label, "小云 · 静坐")
        self.assertEqual(found["one"].crop, (0, .125, 1))
        self.assertFalse(found["one"].animated)

    def test_optional_square_avatar_and_icon(self):
        self.write(self.pack, self.item(crop=[.1, .2, .8], scale=.8,
                                        avatar="头像.png", icon="图标.png"))
        self.image(self.pack / "头像.png")
        self.image(self.pack / "图标.png")
        look = self.scan()["one"]
        self.assertEqual(look.crop, (.1, .2, .8))
        self.assertEqual(look.scale, .8)
        self.assertFalse(looks.load_art(look).isNull())
        self.assertFalse(looks.load_icon(look.icon).isNull())
        self.assertFalse(looks.load_face(look.avatar).isNull())
        self.image(look.avatar, 12, 16)
        look.icon.unlink()
        self.assertTrue(looks.load_face(look.avatar).isNull())
        self.assertTrue(looks.load_icon(look.icon).isNull())
        fallback = self.scan()["one"]
        self.assertIsNone(fallback.avatar)
        self.assertIsNone(fallback.icon)

    def test_missing_deleted_and_damaged_files(self):
        self.write(self.pack, self.item(), self.item("missing", file="no.png"))
        self.assertEqual(list(self.scan()), ["one"])
        look = self.scan()["one"]
        look.path.write_bytes(b"damaged")
        self.assertTrue(looks.load_art(look).isNull())
        self.assertEqual(self.scan(), {})
        look.path.unlink()
        self.assertTrue(looks.load_art(look).isNull())
        self.assertEqual(self.scan(), {})

    def test_gif_uses_actual_frames_and_revalidates_before_switch(self):
        # 1x1 测试色块，在同一个文件中改变帧数。
        self.write(self.pack, self.item(file="dot.gif"))
        path = self.pack / "dot.gif"
        header = b"GIF89a" + bytes.fromhex("01000100800000000000ffffff")
        frame = bytes.fromhex("21f904000a0000002c0000000001000100000202440100")
        path.write_bytes(header + frame + b";")
        still = self.scan()["one"]
        self.assertFalse(still.animated)
        path.write_bytes(header + frame * 2 + b";")
        self.assertTrue(looks.load_art(still).isNull())
        self.assertTrue(self.scan()["one"].animated)
        path.write_bytes(header + frame * 301 + b";")
        self.assertEqual(self.scan(), {})

    def test_broken_manifests_and_sibling_entries_are_isolated(self):
        self.write(self.pack, None, [], {}, self.item("bad id"), self.item(name="\n"),
                   self.item("a", scale=True), self.item("b", scale=1.6), self.item("c", scale=.49),
                   self.item("d", crop=[0, 0]), self.item("e", crop=[0, .75, 1]),
                   self.item("f", crop=[True, .1, .7]), self.item("g", crop=[.2, 0, 1]),
                   self.item("h", crop=[0, 0, 0]), self.item())
        other = self.private / "other"
        self.write(other, self.item("good"))
        config = other / "config.json"
        text = config.read_text("utf8")
        for broken in ("{", "[]", "x" * 65537, text.replace('"version": 1', '"version": true'),
                       text.replace('"version": 1', '"version": 2'), text.replace('"looks"', '"items"')):
            with self.subTest(first=broken[:40]):
                config.write_text(broken, "utf8")
                self.assertEqual(list(self.scan()), ["one"])

    def test_oversized_sprites_and_unsupported_formats(self):
        self.write(self.pack, self.item())
        file = self.pack / "立绘.png"
        self.image(file, 4097, 1025)
        self.assertEqual(self.scan(), {})
        self.image(file, 4000, 2200)
        self.assertEqual(self.scan(), {})
        self.image(file, 1000, 2)
        self.assertEqual(self.scan(), {})
        self.write(self.pack, self.item(file="wrong.gif"))
        self.image(self.pack / "wrong.gif")
        self.assertEqual(self.scan(), {})

    def test_file_names_only_and_no_link_traversal(self):
        names = ["../other.png", r"..\other.png", str(self.root / "other.png"),
                 "file:///other.png", r"\\host\other.png", "C:other.png", "extra.png:alt.png"]
        self.write(self.pack, *(self.item(str(i), file=file) for i, file in enumerate(names)))
        self.image(self.root / "other.png")
        self.image(self.public / "other.png")
        self.assertEqual(self.scan(), {})
        self.write(self.pack, self.item())
        for link in (self.public, self.pack, self.pack / "config.json", self.pack / "立绘.png"):
            for method in ("is_symlink", "is_junction"):
                with self.subTest(path=link, method=method), \
                     patch.object(type(link), method, lambda p: p == link):
                    self.assertEqual(self.scan(), {})
