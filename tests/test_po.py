import shutil
import tempfile
import unittest
from pathlib import Path

from pydacc.odoo.po import po_gaps, untranslated

HAVE_GETTEXT = all(shutil.which(b) for b in ("msgmerge", "msgfmt", "msgattrib"))

HEADER = (
    'msgid ""\n'
    'msgstr ""\n'
    '"Content-Type: text/plain; charset=UTF-8\\n"\n\n'
)
POT = HEADER + (
    '#: models/foo.py:10\n'
    'msgid "Hello"\n'
    'msgstr ""\n\n'
    '#: models/foo.py:20 views/bar.xml:5\n'
    'msgid "World"\n'
    'msgstr ""\n'
)
PO = HEADER + (
    '#: models/foo.py:10\n'
    'msgid "Hello"\n'
    'msgstr "Привет"\n'
)


def _file(text: str) -> Path:
    root = Path(tempfile.mkdtemp())
    p = root / "x.po"
    p.write_text(text, encoding="utf-8")
    return p


class PoTest(unittest.TestCase):
    @unittest.skipUnless(HAVE_GETTEXT, "gettext tools not installed")
    def test_po_gaps_counts_untranslated(self):
        self.assertEqual(po_gaps(_file(PO), _file(POT)), 1)  # "World" без перевода

    @unittest.skipUnless(HAVE_GETTEXT, "gettext tools not installed")
    def test_po_gaps_without_po_is_everything(self):
        self.assertEqual(po_gaps(Path(tempfile.mkdtemp()) / "nope.po", _file(POT)), 2)

    @unittest.skipUnless(HAVE_GETTEXT, "gettext tools not installed")
    def test_untranslated_with_locations(self):
        res = untranslated(_file(PO), _file(POT))
        self.assertIsInstance(res, list)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["msgid"], "World")
        self.assertIn("models/foo.py:20", res[0]["locations"])
        self.assertIn("views/bar.xml:5", res[0]["locations"])

    @unittest.skipUnless(HAVE_GETTEXT, "gettext tools not installed")
    def test_untranslated_without_po(self):
        res = untranslated(Path(tempfile.mkdtemp()) / "nope.po", _file(POT))
        self.assertEqual({r["msgid"] for r in res}, {"Hello", "World"})

    @unittest.skipUnless(HAVE_GETTEXT, "gettext tools not installed")
    def test_untranslated_all_translated_multi_line(self):
        # многострочный msgstr — перевод, а не пробел; без непереведённых — пусто
        po = HEADER + (
            '#: models/foo.py:10\n'
            'msgid "An archived position is kept as it was used; it is not edited."\n'
            'msgstr ""\n'
            '"Архивное назначение хранится в том виде, в каком его использовали; оно не "\n'
            '"редактируется."\n'
        )
        pot = HEADER + (
            '#: models/foo.py:10\n'
            'msgid "An archived position is kept as it was used; it is not edited."\n'
            'msgstr ""\n'
        )
        self.assertEqual(untranslated(_file(po), _file(pot)), [])

    @unittest.skipUnless(HAVE_GETTEXT, "gettext tools not installed")
    def test_untranslated_multi_line_plus_empty(self):
        po = HEADER + (
            '#: models/foo.py:10\n'
            'msgid "An archived position is kept as it was used; it is not edited."\n'
            'msgstr ""\n'
            '"Архивное назначение хранится в том виде, в каком его использовали; оно не "\n'
            '"редактируется."\n\n'
            '#: models/foo.py:20\n'
            'msgid "World"\n'
            'msgstr ""\n'
        )
        pot = HEADER + (
            '#: models/foo.py:10\n'
            'msgid "An archived position is kept as it was used; it is not edited."\n'
            'msgstr ""\n\n'
            '#: models/foo.py:20\n'
            'msgid "World"\n'
            'msgstr ""\n'
        )
        self.assertEqual([r["msgid"] for r in untranslated(_file(po), _file(pot))], ["World"])

    def test_no_pot(self):
        self.assertEqual(po_gaps(_file(PO), Path(tempfile.mkdtemp()) / "nope.pot"), "error: no pot file")


if __name__ == "__main__":
    unittest.main()
