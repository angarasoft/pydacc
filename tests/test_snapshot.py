import tempfile
import unittest
from pathlib import Path

from pydacc.query import run_query
from pydacc.snapshot import CheckSnapshot, DocsSnapshot, run_check


def _tree() -> Path:
    root = Path(tempfile.mkdtemp())
    mod = root / "addons" / "base" / "m"
    (mod / "rfc").mkdir(parents=True)
    (mod / "rfc" / "0001.py").write_text(
        "from pydacc.spec import rfc, Status\n"
        'RFC = rfc(module="m", title="one", status=Status.DRAFT)\n',
        encoding="utf-8",
    )
    return root


class DocsSnapshotTest(unittest.TestCase):
    def test_reuses_registry_while_unchanged(self):
        snap = DocsSnapshot(_tree())
        first = snap.load()
        self.assertIs(snap.load(), first)  # тот же объект — кэш работает

    def test_reloads_on_content_change(self):
        root = _tree()
        snap = DocsSnapshot(root)
        before = snap.registry()
        self.assertEqual(run_query(root, module="m", kind="rfc", snapshot=snap)[0]["title"], "one")
        # правка дока меняет хэш → реестр пересобирается
        (root / "addons" / "base" / "m" / "rfc" / "0001.py").write_text(
            "from pydacc.spec import rfc, Status\n"
            'RFC = rfc(module="m", title="two", status=Status.DRAFT)\n',
            encoding="utf-8",
        )
        after = snap.registry()
        self.assertEqual(run_query(root, module="m", kind="rfc", snapshot=snap)[0]["title"], "two")
        self.assertIsNot(after[0], before[0])

    def test_registry_shape(self):
        docs, sb, stories, problems = DocsSnapshot(_tree()).registry()
        self.assertIn(("m", "rfc", "0001"), docs)
        self.assertEqual(sb, {})
        self.assertEqual(stories, {})
        self.assertEqual(problems, [])

    def test_empty_tree(self):
        docs, sb, stories, problems = DocsSnapshot(Path(tempfile.mkdtemp())).registry()
        self.assertEqual((docs, sb, stories, problems), ({}, {}, {}, []))


class CheckSnapshotTest(unittest.TestCase):
    def test_run_check_reports_missing_sections(self):
        problems, _ = run_check(_tree())
        self.assertTrue(any("missing required section" in p for p in problems))

    def test_empty_tree_is_fresh(self):
        self.assertEqual(run_check(Path(tempfile.mkdtemp())), ([], []))

    def test_caches_unchanged_and_reloads_on_change(self):
        root = _tree()
        snap = CheckSnapshot(root)
        first = snap.check()
        self.assertIs(snap.check(), first)  # кэш: тот же объект
        # убрать доки из поля зрения реестра → проверка становится пустой
        (root / "addons" / "base" / "m" / "rfc").rename(root / "addons" / "base" / "m" / "rfc_old")
        second = snap.check()
        self.assertIsNot(second, first)
        self.assertEqual(second, ([], []))


if __name__ == "__main__":
    unittest.main()
