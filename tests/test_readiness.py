import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pydacc.readiness import (
    coverage,
    history,
    render_coverage_text,
    render_stale_impl_text,
    stale_impl,
    stats,
)

TREE = "0123456789abcdef0123456789abcdef01234567"
COMMIT = "792a883f589e41a3aa1051ca1528bdc0b58d05c0"


def _tree() -> Path:
    root = Path(tempfile.mkdtemp())
    mod = root / "addons" / "base" / "hrm_core"
    (mod / "models").mkdir(parents=True)
    (mod / "models" / "employee.py").write_text('class Employee:\n    _name = "hrm.employee"\n', encoding="utf-8")
    (mod / "rfc").mkdir()
    (mod / "rfc" / "0001.py").write_text(
        "from pydacc.spec import rfc, Status, req, Implementation\n"
        'RFC = rfc(module="hrm_core", title="T", status=Status.DRAFT, requirements=(\n'
        '  req("R1", "Модель hrm.employee для приёма", why="зачем", affects="данные",\n'
        '      used_in=("меню",), priority="P1", target="hrm_core",\n'
        '      implementation=Implementation.PLANNED),\n'
        '  req("R2", "Отчёт по отпускам", why="зачем", affects="данные",\n'
        '      used_in=("меню",), priority="P1", target="hrm_core",\n'
        '      implementation=Implementation.IMPLEMENTED),\n'
        "))\n",
        encoding="utf-8",
    )
    (mod / "tests").mkdir()
    (mod / "tests" / "test_hire.py").write_text(
        "class TestHire:\n    def test_hire(self):\n        pass\n", encoding="utf-8"
    )
    return root


class StaleImplTest(unittest.TestCase):
    def test_flags_planned_requirement_with_existing_model(self):
        d = stale_impl(_tree())
        self.assertEqual(len(d["drift"]), 1)
        x = d["drift"][0]
        self.assertEqual(x["doc"], "hrm_core::rfc/0001")
        self.assertEqual(x["requirement"], "R1")
        self.assertEqual(x["model"], "hrm.employee")

    def test_implemented_requirement_not_flagged(self):
        d = stale_impl(_tree())
        self.assertTrue(all(x["requirement"] != "R2" for x in d["drift"]))

    def test_text(self):
        self.assertIn("hrm.employee", render_stale_impl_text(stale_impl(_tree())))

    def test_empty_tree_no_drift(self):
        self.assertEqual(stale_impl(Path(tempfile.mkdtemp()))["drift"], [])


class CoverageTest(unittest.TestCase):
    def test_matrix(self):
        d = coverage(_tree())
        row = d["modules"][0]
        self.assertEqual(row["module"], "hrm_core")
        self.assertTrue(row["rfc"])
        self.assertFalse(row["contract"])
        self.assertFalse(row["plan"])
        self.assertTrue(row["tests"])

    def test_text(self):
        self.assertIn("hrm_core", render_coverage_text(coverage(_tree())))


class StatsTest(unittest.TestCase):
    def test_loc_and_test_counts(self):
        d = stats(_tree())
        row = d["modules"][0]
        self.assertEqual(row["product_loc"], 2)   # models/employee.py — 2 строки
        self.assertEqual(row["test_loc"], 3)      # tests/test_hire.py — 3 строки
        self.assertEqual(row["test_files"], 1)
        self.assertEqual(row["test_classes"], 1)
        self.assertEqual(row["test_methods"], 1)
        self.assertEqual(d["totals"]["product_loc"], 2)


class HistoryTest(unittest.TestCase):
    def _journal(self, root: Path) -> Path:
        recent = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        old = "2020-01-01T00:00:00Z"
        (root / "journal.toml").write_text(
            "[[events]]\n"
            f'event = "landed"\nwork = "w-recent"\nat = "{recent}"\n'
            f'commit = "{COMMIT}"\ntree = "{TREE}"\n'
            "[[events]]\n"
            f'event = "landed"\nwork = "w-old"\nat = "{old}"\n'
            f'commit = "{COMMIT}"\ntree = "{TREE}"\n',
            encoding="utf-8",
        )
        return root / "journal.toml"

    def test_period_and_tempo(self):
        root = Path(tempfile.mkdtemp())
        self._journal(root)
        d = history(root, days=30)
        self.assertEqual(d["works"], 1)          # w-old за пределами окна
        self.assertEqual(list(d["per_day"].values()), [1])
        self.assertEqual(d["recent"][0]["work"], "w-recent")
        self.assertEqual(d["recent"][0]["commit"], COMMIT[:12])

    def test_no_journal(self):
        d = history(Path(tempfile.mkdtemp()), days=30)
        self.assertEqual(d["works"], 0)


if __name__ == "__main__":
    unittest.main()
