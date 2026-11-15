import tempfile
import unittest
from pathlib import Path

from pydacc.evidence import effective_implementation, evidence_check, model_registry, xmlid_registry
from pydacc.snapshot import run_check
from pydacc.spec import Implementation, Evidence, model, req, xmlid


class _StubIndex:
    def __init__(self, problems: dict):
        self._p = problems

    def problem(self, test_id: str) -> str | None:
        return self._p.get(test_id)


def _tree() -> Path:
    root = Path(tempfile.mkdtemp())
    mod = root / "addons" / "base" / "hrm_core"
    (mod / "models").mkdir(parents=True)
    (mod / "models" / "employee.py").write_text('class Employee:\n    _name = "hrm.employee"\n', encoding="utf-8")
    (mod / "views").mkdir()
    (mod / "views" / "menus.xml").write_text(
        '<odoo>\n  <menuitem id="menu_employees" name="Сотрудники"/>\n</odoo>\n', encoding="utf-8"
    )
    (mod / "tests").mkdir()
    (mod / "tests" / "test_hire.py").write_text(
        "class TestHire:\n    def test_hire(self):\n        pass\n", encoding="utf-8"
    )
    (mod / "rfc").mkdir()
    (mod / "rfc" / "0001.py").write_text(
        "from pydacc.spec import rfc, Status, req, Implementation, model\n"
        "RFC = rfc(module='hrm_core', title='T', status=Status.DRAFT, requirements=(\n"
        "  req('R1', 'Приём работника', why='w', affects='a', used_in=('m',),\n"
        "      implementation=Implementation.PLANNED, evidence=(model('hrm.employee'),)),\n"
        "  req('R2', 'Оформление', why='w', affects='a', used_in=('m',),\n"
        "      implementation=Implementation.IMPLEMENTED, evidence=(model('hrm.employee'),)),\n"
        "  req('R3', 'Модель hrm.employee в тексте без evidence', why='w', affects='a',\n"
        "      used_in=('m',), implementation=Implementation.PLANNED),\n"
        "))\n",
        encoding="utf-8",
    )
    return root


class SpecEvidenceTest(unittest.TestCase):
    def test_constructors(self):
        self.assertEqual(model("hrm.employee"), Evidence("model", "hrm.employee"))
        self.assertEqual(xmlid("hrm_core.menu_x"), Evidence("xmlid", "hrm_core.menu_x"))

    def test_req_accepts_evidence_and_tests(self):
        r = req("R", "what", why="w", affects="a", used_in=("m",),
                evidence=(model("hrm.employee"),), tests=("hrm_core.tests.t.T.m",))
        self.assertEqual(r.evidence, (Evidence("model", "hrm.employee"),))
        self.assertEqual(r.tests, ("hrm_core.tests.t.T.m",))

    def test_req_defaults_empty_evidence(self):
        r = req("R", "what", why="w", affects="a", used_in=("m",))
        self.assertEqual(r.evidence, ())
        self.assertEqual(r.tests, ())


class EffectiveImplementationTest(unittest.TestCase):
    def _mk(self, **kw):
        return req("R", "what", why="w", affects="a", used_in=("m",), **kw)

    def test_no_evidence_returns_handwritten(self):
        planned = self._mk()
        self.assertIs(effective_implementation(planned, {"hrm.employee"}, set(), _StubIndex({})),
                      Implementation.PLANNED)
        implemented = self._mk(implementation=Implementation.IMPLEMENTED)
        self.assertIs(effective_implementation(implemented, {"hrm.employee"}, set(), _StubIndex({})),
                      Implementation.IMPLEMENTED)

    def test_model_exists_is_implemented(self):
        r = self._mk(evidence=(model("hrm.employee"),))
        self.assertIs(effective_implementation(r, {"hrm.employee"}, set(), _StubIndex({})),
                      Implementation.IMPLEMENTED)

    def test_model_missing_is_in_progress(self):
        r = self._mk(evidence=(model("hrm.employee"),))
        self.assertIs(effective_implementation(r, set(), set(), _StubIndex({})),
                      Implementation.IN_PROGRESS)

    def test_xmlid_missing_is_in_progress(self):
        r = self._mk(evidence=(xmlid("hrm_core.menu_x"),))
        self.assertIs(effective_implementation(r, set(), set(), _StubIndex({})),
                      Implementation.IN_PROGRESS)

    def test_unresolved_test_is_in_progress(self):
        r = self._mk(tests=("hrm_core.tests.test_hire.TestHire.test_hire",))
        self.assertIs(effective_implementation(r, set(), set(), _StubIndex({"hrm_core.tests.test_hire.TestHire.test_hire": "no method"})),
                      Implementation.IN_PROGRESS)


class EvidenceCheckTest(unittest.TestCase):
    def test_registries(self):
        root = _tree()
        self.assertIn("hrm.employee", model_registry(root))
        self.assertIn("hrm_core.menu_employees", xmlid_registry(root))

    def test_hard_discrepancy_and_soft_reverse(self):
        hard, soft = evidence_check(_tree())
        self.assertTrue(any("R1" in h and "planned" in h and "implemented" in h for h in hard), hard)
        self.assertFalse(any("R2" in h for h in hard))          # совпадает — не проблема
        self.assertTrue(any("R3" in s and "hrm.employee" in s for s in soft), soft)

    def test_run_check_includes_evidence_hard(self):
        problems, soft = run_check(_tree())
        self.assertTrue(any("R1" in p and "evidence computes" in p for p in problems))
        self.assertTrue(any("R3" in s and "add to evidence" in s for s in soft))

    def test_unknown_evidence_name_is_problem(self):
        root = _tree()
        # добавить требование с пустым именем evidence
        (root / "addons" / "base" / "hrm_core" / "rfc" / "0002.py").write_text(
            "from pydacc.spec import rfc, Status, req, model\n"
            "RFC = rfc(module='hrm_core', title='U', status=Status.DRAFT, requirements=(\n"
            "  req('R9', 'x', why='w', affects='a', used_in=('m',), evidence=(model(''),)),\n"
            "))\n",
            encoding="utf-8",
        )
        problems, _ = run_check(root)
        self.assertTrue(any("R9" in p and "empty name" in p for p in problems))


class PlannedWarningTargetTest(unittest.TestCase):
    """«PLANNED but model exists» — только для моделей, которые target определяет или расширяет."""

    def _root(self, targets: dict[str, str]) -> Path:
        root = Path(tempfile.mkdtemp())
        base = root / "addons" / "base"
        for mod, code in {
            "hrm_core": 'class E:\n    _name = "hrm.employee"\n',
            "hrm_ext": 'class X:\n    _inherit = "hrm.employee"\n',
            "hrm_ext2": 'class Y:\n    _inherit = ["mail.thread", "hrm.employee"]\n',
            "hrm_empty": "",
        }.items():
            (base / mod / "models").mkdir(parents=True)
            (base / mod / "models" / "m.py").write_text(code, encoding="utf-8")
        (root / "deploy").mkdir()
        reqs = "".join(
            f"  req('{ident}', 'Работа с hrm.employee', why='w', affects='a', used_in=('m',),\n"
            f"      implementation=Implementation.PLANNED, target={target!r}),\n"
            for ident, target in targets.items()
        )
        (base / "hrm_core" / "rfc").mkdir()
        (base / "hrm_core" / "rfc" / "0001.py").write_text(
            "from pydacc.spec import rfc, Status, req, Implementation\n"
            "RFC = rfc(module='hrm_core', title='T', status=Status.DRAFT, requirements=(\n"
            + reqs + "))\n",
            encoding="utf-8",
        )
        return root

    def _warned(self, targets: dict[str, str]) -> set[str]:
        _, soft = evidence_check(self._root(targets))
        return {i for i in targets if any(f"requirement {i}:" in s and "hrm.employee" in s for s in soft)}

    def test_model_of_other_module_not_warned(self):
        self.assertEqual(self._warned({"A": "hrm_empty"}), set())

    def test_model_defined_in_target_warned(self):
        self.assertEqual(self._warned({"A": "hrm_core"}), {"A"})

    def test_model_extended_in_target_warned(self):
        self.assertEqual(self._warned({"A": "hrm_ext", "B": "hrm_ext2"}), {"A", "B"})

    def test_missing_target_module_not_warned(self):
        self.assertEqual(self._warned({"A": "hrm_future"}), set())

    def test_target_not_a_module_keeps_any_model(self):
        targets = {"A": "deploy", "B": "scripts/lint.py", "C": "requirements.in", "D": ""}
        self.assertEqual(self._warned(targets), set(targets))


if __name__ == "__main__":
    unittest.main()
