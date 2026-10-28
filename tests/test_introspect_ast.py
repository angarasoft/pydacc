import tempfile
import unittest
from pathlib import Path

from pydacc.introspect_ast import scan


class IntrospectTest(unittest.TestCase):
    def test_finds_odoo_models(self):
        root = Path(tempfile.mkdtemp())
        (root / "hrm_core").mkdir()
        (root / "hrm_core" / "models.py").write_text(
            '"""Module docstring."""\n'
            "\n"
            "class Employee:\n"
            '    """Class docstring — an ast.Expr, must not crash."""\n'
            '    _name = "hrm.employee"\n'
            '    _inherit = "res.partner"\n'
            '    _fields = {"name": 1, "age": 2}\n'
            "\n"
            "def helper():\n"
            "    pass\n"
        )
        models = scan(root)
        self.assertEqual(len(models), 1)
        model = models[0]
        self.assertEqual(model.name, "hrm.employee")
        self.assertEqual(model.klass, "Employee")
        self.assertEqual(model.module, "hrm_core")
        self.assertEqual(model.inherit, ("res.partner",))
        self.assertEqual(model.fields, ("name", "age"))

    def test_scan_skips_venv(self):
        root = Path(tempfile.mkdtemp())
        (root / "addons" / "m").mkdir(parents=True)
        (root / "addons" / "m" / "models.py").write_text('class A:\n    _name = "m.a"\n')
        # venv на произвольном пути (run/env, не .venv) — определяется по pyvenv.cfg
        (root / "run" / "env").mkdir(parents=True)
        (root / "run" / "env" / "pyvenv.cfg").write_text("home = /usr/bin\n")
        (root / "run" / "env" / "pkg.py").write_text('class Vendored:\n    _name = "vendored.thing"\n')
        self.assertEqual([m.name for m in scan(root)], ["m.a"])

    def test_scan_addons_only_skips_vendored(self):
        root = Path(tempfile.mkdtemp())
        (root / "addons" / "m").mkdir(parents=True)
        (root / "addons" / "m" / "models.py").write_text('class A:\n    _name = "m.a"\n')
        (root / "build" / "odoo" / "mail").mkdir(parents=True)
        (root / "build" / "odoo" / "mail" / "models.py").write_text('class Message:\n    _name = "mail.message"\n')
        self.assertEqual([m.name for m in scan(root, addons_only=True)], ["m.a"])
        self.assertEqual({m.name for m in scan(root)}, {"m.a", "mail.message"})

    def test_scan_addons_only_without_addons_dir(self):
        root = Path(tempfile.mkdtemp())
        (root / "m").mkdir()
        (root / "m" / "models.py").write_text('class A:\n    _name = "m.a"\n')
        self.assertEqual(scan(root, addons_only=True), [])
        self.assertEqual(len(scan(root)), 1)


if __name__ == "__main__":
    unittest.main()
