import tempfile
import unittest
from pathlib import Path

from pydacc.query import run_query
from pydacc.snapshot import DocsSnapshot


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


if __name__ == "__main__":
    unittest.main()
