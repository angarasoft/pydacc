import tempfile
import unittest
from pathlib import Path

from pydacc.modelinfo import (
    model_fields,
    module_tests,
    render_model_fields_text,
    render_tests_text,
    render_xmlid_text,
    xmlid,
)


def _tree() -> Path:
    root = Path(tempfile.mkdtemp())
    hrm = root / "addons" / "base" / "hrm_core"
    (hrm / "models").mkdir(parents=True)
    (hrm / "models" / "employee.py").write_text(
        'from odoo import fields, models\n\n'
        'class Employee(models.Model):\n'
        '    _name = "hrm.employee"\n'
        '    name = fields.Char(string="Имя")\n'
        '    manager_id = fields.Many2one("hrm.employee", string="Руководитель")\n',
        encoding="utf-8",
    )
    country = root / "addons" / "country" / "hrm_country"
    (country / "models").mkdir(parents=True)
    (country / "models" / "employee.py").write_text(
        'from odoo import fields\n\n'
        'class EmployeeCountry:\n'
        '    _inherit = "hrm.employee"\n'
        '    snils = fields.Char(string="СНИЛС")\n',
        encoding="utf-8",
    )
    (hrm / "views").mkdir(parents=True)
    (hrm / "views" / "menus.xml").write_text(
        '<odoo>\n  <menuitem id="menu_employees" name="Сотрудники"/>\n</odoo>\n',
        encoding="utf-8",
    )
    (country / "views").mkdir(parents=True)
    (country / "views" / "menus.xml").write_text(
        '<odoo>\n  <template id="menu_employees_ext" inherit_id="hrm_core.menu_employees">'
        '\n    <xpath expr="//menuitem" position="attributes"/>\n  </template>\n</odoo>\n',
        encoding="utf-8",
    )
    (hrm / "tests").mkdir(parents=True)
    (hrm / "tests" / "test_hire.py").write_text(
        'class TestHire:\n'
        '    def setUp(self):\n        pass\n'
        '    def test_hire(self):\n        pass\n'
        '\n'
        'class TestHireDate:\n'
        '    def test_hire_future(self):\n        pass\n',
        encoding="utf-8",
    )
    return root


class ModelFieldsTest(unittest.TestCase):
    def test_aggregates_fields_and_inheritance(self):
        d = model_fields(_tree(), "hrm.employee")
        self.assertEqual(d["model"], "hrm.employee")
        self.assertEqual([b["module"] for b in d["base"]], ["hrm_core"])
        self.assertEqual([b["module"] for b in d["inherited_by"]], ["hrm_country"])
        fields = {f["name"]: f for f in d["fields"]}
        self.assertEqual(fields["name"]["type"], "Char")
        self.assertEqual(fields["name"]["module"], "hrm_core")
        self.assertEqual(fields["manager_id"]["type"], "Many2one")
        self.assertEqual(fields["snils"]["type"], "Char")
        self.assertEqual(fields["snils"]["module"], "hrm_country")

    def test_unknown_model_is_empty(self):
        d = model_fields(_tree(), "no.such.model")
        self.assertEqual(d["base"], [])
        self.assertEqual(d["fields"], [])
        self.assertEqual(d["inherited_by"], [])

    def test_text_render(self):
        out = render_model_fields_text(model_fields(_tree(), "hrm.employee"))
        self.assertIn("model hrm.employee", out)
        self.assertIn("hrm_country", out)
        self.assertIn("snils", out)


class XmlidTest(unittest.TestCase):
    def test_full_id_finds_definition_and_inheritance(self):
        d = xmlid(_tree(), "hrm_core.menu_employees")
        self.assertEqual(len(d["definitions"]), 1)
        self.assertEqual(d["definitions"][0]["element"], "menuitem")
        self.assertEqual(d["definitions"][0]["module"], "hrm_core")
        self.assertEqual(len(d["inherited_by"]), 1)
        self.assertEqual(d["inherited_by"][0]["inherit_id"], "hrm_core.menu_employees")

    def test_bare_id_searches_every_module(self):
        d = xmlid(_tree(), "menu_employees")
        self.assertEqual([x["module"] for x in d["definitions"]], ["hrm_core"])

    def test_unknown_xmlid(self):
        d = xmlid(_tree(), "no.such.id")
        self.assertEqual(d["definitions"], [])
        self.assertEqual(d["inherited_by"], [])

    def test_text_render(self):
        out = render_xmlid_text(xmlid(_tree(), "hrm_core.menu_employees"))
        self.assertIn("defined: <menuitem>", out)
        self.assertIn("inherited by:", out)


class ModuleTestsTest(unittest.TestCase):
    def test_lists_classes_and_methods(self):
        d = module_tests(_tree(), "hrm_core")
        self.assertEqual(len(d["files"]), 1)
        self.assertTrue(d["files"][0]["path"].endswith("test_hire.py"))
        classes = {c["name"]: c["methods"] for c in d["files"][0]["classes"]}
        self.assertIn("test_hire", classes["TestHire"])
        self.assertIn("setUp", classes["TestHire"])
        self.assertIn("test_hire_future", classes["TestHireDate"])

    def test_unknown_module(self):
        d = module_tests(_tree(), "nope")
        self.assertEqual(d["files"], [])

    def test_text_render(self):
        out = render_tests_text(module_tests(_tree(), "hrm_core"))
        self.assertIn("test_hire.py", out)
        self.assertIn("TestHire: setUp, test_hire", out)


class ModelinfoCliTest(unittest.TestCase):
    def _cli(self, root: Path, *argv: str) -> tuple[int, str, str]:
        import contextlib
        import io
        import os

        from pydacc.cli import main

        out, err = io.StringIO(), io.StringIO()
        cwd = os.getcwd()
        os.chdir(root)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = main(list(argv))
        finally:
            os.chdir(cwd)
        return code, out.getvalue(), err.getvalue()

    def test_model_fields_cli(self):
        code, out, _ = self._cli(_tree(), "model_fields", "hrm.employee")
        self.assertEqual(code, 0)
        self.assertIn("model hrm.employee", out)
        self.assertIn("snils", out)

    def test_xmlid_cli_json(self):
        import json

        code, out, _ = self._cli(_tree(), "xmlid", "hrm_core.menu_employees", "--format", "json")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["definitions"][0]["element"], "menuitem")

    def test_tests_cli(self):
        code, out, _ = self._cli(_tree(), "tests", "hrm_core")
        self.assertEqual(code, 0)
        self.assertIn("TestHireDate", out)


if __name__ == "__main__":
    unittest.main()
