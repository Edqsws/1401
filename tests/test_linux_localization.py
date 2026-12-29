"""Russian/English localization for the Linux front end and the shared install guide."""
import ast
import os
import unittest
from pathlib import Path

from p1401 import guide, loc
from p1401.loc_ru import RU

ROOT = Path(__file__).resolve().parent.parent


def _tr_literal_keys(path):
    """Every literal English key passed to tr/trf in linux_app.py or loc.t/loc.f in a source file."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    keys = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        func = node.func
        name = None
        if isinstance(func, ast.Name) and func.id in ("tr", "trf"):
            name = func.id
        elif isinstance(func, ast.Attribute) and getattr(func.value, "id", "") == "loc" and func.attr in ("t", "f"):
            name = func.attr
        if name and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
            keys.add(node.args[0].value)
    return keys


class RussianLocalization(unittest.TestCase):
    def tearDown(self):
        loc.set_language("en")

    def test_runtime_switch_and_english_fallback(self):
        loc.set_language("ru")
        self.assertEqual(loc.language(), "ru")
        self.assertEqual(loc.t("Check this PC"), "Проверить этот ПК")
        self.assertEqual(loc.t("not translated anywhere"), "not translated anywhere")
        self.assertEqual(loc.f("Step {} of {}", 1, 5), "Шаг 1 из 5")
        loc.set_language("en")
        self.assertEqual(loc.t("Check this PC"), "Check this PC")

    def test_a1401_lang_selects_russian_and_locale_alone_does_not(self):
        old_forced, old_lang, old_state = loc._FORCED, os.environ.get("LANG"), loc._LANGUAGE
        try:
            loc._LANGUAGE = None
            loc._FORCED = ""
            os.environ["LANG"] = "ru_RU.UTF-8"
            self.assertEqual(loc.language(), "en")
            os.environ["A1401_LANG"] = "ru"
            self.assertEqual(loc.language(), "ru")
            self.assertEqual(loc.t("Board"), "Плата")
        finally:
            loc._FORCED, loc._LANGUAGE = old_forced, old_state
            if old_lang is None:
                os.environ.pop("LANG", None)
            else:
                os.environ["LANG"] = old_lang
            os.environ.pop("A1401_LANG", None)

    def test_every_guide_key_has_russian(self):
        keys = _tr_literal_keys(ROOT / "p1401" / "guide.py")
        self.assertGreater(len(keys), 100)
        missing = sorted(k for k in keys if k not in RU)
        self.assertEqual(missing, [], "missing Russian guide strings: %r" % missing[:5])

    def test_every_gui_key_has_russian(self):
        keys = _tr_literal_keys(ROOT / "p1401" / "linux_app.py")
        self.assertGreater(len(keys), 80)
        missing = sorted(k for k in keys if k not in RU)
        self.assertEqual(missing, [], "missing Russian GUI strings: %r" % missing[:5])

    def test_every_gtk_gui_key_has_russian(self):
        keys = _tr_literal_keys(ROOT / "p1401" / "linux_gtk.py")
        self.assertGreater(len(keys), 80)
        missing = sorted(k for k in keys if k not in RU)
        self.assertEqual(missing, [], "missing Russian GTK4 GUI strings: %r" % missing[:5])

    def test_boot_keys_keep_the_key_letters(self):
        loc.set_language("ru")
        for key in ("Del", "F2", "F10", "F11", "F12", "Esc"):
            self.assertEqual(guide.boot_key_text(key), key)
        text = guide.boot_key_text("F2 or Del")
        self.assertIn("F2", text)
        self.assertIn("Del", text)
        self.assertIn("или", text)


if __name__ == "__main__":
    unittest.main()
