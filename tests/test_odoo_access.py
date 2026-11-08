import tempfile
import unittest
from pathlib import Path

from pydacc.odoo.access import (
    BASE_GROUPS_IMPLIED, XmlError, _Unsupported, build, normalize_domain, parse_commands, parse_xml,
)

from tests.roles_fixture import mini_project, module, write


def _project(security_xml: str = "", access_csv: str = "", menus_xml: str = "", models_py: str = "",
             **kwargs):
    """One module ``m`` with the given data files; returns (root, built access model)."""
    root = Path(tempfile.mkdtemp())
    data = []
    mod = module(root, "base", "m", ["base"], data)
    for name, text in (("security/security.xml", security_xml), ("security/ir.access.csv", access_csv),
                       ("views/menus.xml", menus_xml)):
        if text:
            write(mod / name, text)
            data.append(name)
    write(mod / "__manifest__.py", f"{{'name': 'm', 'depends': ['base'], 'data': {data!r}}}\n")
    if models_py:
        write(mod / "models" / "m.py", models_py)
    return root, build(root, **kwargs)


def _wrap(body: str) -> str:
    return f"<odoo>{body}</odoo>"


def _group(rid: str, implied: str = "", extra: str = "") -> str:
    field = f'<field name="implied_ids" eval="{implied}"/>' if implied else ""
    return f'<record id="{rid}" model="res.groups"><field name="name">{rid}</field>{field}{extra}</record>'


class XmlTest(unittest.TestCase):
    def test_nodes_know_their_line(self):
        tree = parse_xml("<odoo>\n  <record id='a'/>\n\n  <record id='b'/>\n</odoo>")
        self.assertEqual([(c.get("id"), c.line) for c in tree.children], [("a", 2), ("b", 4)])

    def test_text_is_joined_and_stripped(self):
        tree = parse_xml("<odoo><field>  a &amp; b </field></odoo>")
        self.assertEqual(tree.children[0].text, "a & b")

    def test_malformed_xml_raises(self):
        with self.assertRaises(XmlError):
            parse_xml("<odoo><record></odoo>")


class CommandsTest(unittest.TestCase):
    def test_tuple_and_command_forms(self):
        self.assertEqual(parse_commands("[(4, ref('a')), (3, ref('b')), (5, 0, 0)]"),
                         [("link", ["a"]), ("unlink", ["b"]), ("clear", [])])
        self.assertEqual(parse_commands("[(6, 0, [ref('a'), ref('b.c')])]"), [("set", ["a", "b.c"])])
        self.assertEqual(
            parse_commands("[Command.link(ref('a')), Command.unlink(ref('b')), Command.set([ref('c')]), Command.clear()]"),
            [("link", ["a"]), ("unlink", ["b"]), ("set", ["c"]), ("clear", [])],
        )

    def test_unknown_forms_are_refused(self):
        for expr in ("[(0, 0, {'name': 'x'})]", "[(4, 5)]", "[Command.create({})]", "ref('a')",
                     "[(4, ref('a' + 'b'))]", "not python ["):
            with self.assertRaises(_Unsupported, msg=expr):
                parse_commands(expr)


class GroupsTest(unittest.TestCase):
    def test_every_implied_form_builds_the_same_graph(self):
        root, m = _project(security_xml="<odoo>" + _group("g_a") + _group("g_b", "[(4, ref('g_a'))]")
                           + _group("g_c", "[(6, 0, [ref('g_a'), ref('base.group_user')])]")
                           + _group("g_d", "[Command.link(ref('g_b')), Command.link(ref('m.g_c'))]")
                           + "</odoo>")
        self.assertEqual(m.problems, [])
        self.assertEqual(m.closure(["m.g_d"]), {"m.g_d", "m.g_b", "m.g_c", "m.g_a", *m.closure(["base.group_user"])})

    def test_implied_by_ids_is_the_inverse_side(self):
        root, m = _project(security_xml="<odoo>" + _group("g_a") + _group("g_b")
                           + '<record id="g_c" model="res.groups"><field name="name">c</field>'
                             '<field name="implied_by_ids" eval="[Command.link(ref(\'g_a\')), (4, ref(\'g_b\'))]"/></record>'
                           + "</odoo>")
        self.assertEqual(m.problems, [])
        self.assertIn("m.g_c", m.closure(["m.g_a"]))
        self.assertIn("m.g_c", m.closure(["m.g_b"]))

    def test_override_adds_to_a_group_of_another_module(self):
        root = mini_project(config=False)
        m = build(root, skip_layers=("test",))
        self.assertEqual(m.problems, [])
        # mini_hr makes boss imply group_hr; mini_core.group_boss is defined by mini_core
        self.assertIn("mini_hr.group_hr", m.closure(["mini_core.group_boss"]))
        self.assertEqual(m.groups["mini_core.group_boss"].module, "mini_core")
        self.assertEqual(m.groups["mini_hr.group_hr"].module, "mini_hr")

    def test_implied_by_ids_can_unlink_and_set(self):
        root, m = _project(security_xml=_wrap(
            _group("g_c") + _group("g_a", "[(4, ref('g_c'))]") + _group("g_b", "[(4, ref('g_c'))]")
            + '<record id="g_c" model="res.groups"><field name="implied_by_ids" eval="[(3, ref(\'g_a\'))]"/></record>'))
        self.assertEqual(m.problems, [])
        self.assertEqual(m.implied["m.g_a"], set())            # a no longer implies c
        self.assertEqual(m.implied["m.g_b"], {"m.g_c"})        # b still does
        root, m = _project(security_xml=_wrap(
            _group("g_c") + _group("g_a", "[(4, ref('g_c'))]") + _group("g_b")
            + '<record id="g_c" model="res.groups"><field name="implied_by_ids" eval="[(6, 0, [ref(\'g_b\')])]"/></record>'))
        self.assertEqual(m.implied["m.g_a"], set())            # replaced: only b implies c now
        self.assertEqual(m.implied["m.g_b"], {"m.g_c"})

    def test_set_replaces_what_was_there(self):
        root, m = _project(security_xml="<odoo>" + _group("g_a") + _group("g_b")
                           + _group("g_c", "[(4, ref('g_a'))]")
                           + '<record id="g_c" model="res.groups"><field name="implied_ids" eval="[(6, 0, [ref(\'g_b\')])]"/></record>'
                           + "</odoo>")
        self.assertEqual(m.implied["m.g_c"], {"m.g_b"})

    def test_platform_groups_are_known(self):
        root, m = _project()
        self.assertEqual(m.closure(["base.group_system"]) & {"base.group_erp_manager", "base.group_user"},
                         {"base.group_erp_manager", "base.group_user"})
        self.assertEqual(set(BASE_GROUPS_IMPLIED["base.group_user"]), {"base.group_no_one", "base.group_everyone"})

    def test_problems_name_file_and_line(self):
        xml = "<odoo>\n" + _group("g_a", "[(4, ref('nowhere.g_x'))]") + "\n" \
              + '<record id="g_b" model="res.groups"><field name="implied_ids" eval="[(0, 0, {})]"/></record>\n' \
              + '<function model="res.groups" name="write"/>\n' \
              + '<record id="other.g_c" model="res.groups"><field name="name">c</field></record>\n</odoo>'
        root, m = _project(security_xml=xml)
        text = "\n".join(m.problems)
        self.assertIn("m/security/security.xml:2: group m.g_a implies unknown group nowhere.g_x", text.replace("addons/base/", ""))
        self.assertIn("security.xml:3: unsupported form: command", text)
        self.assertIn("security.xml:4: unsupported form: <function model='res.groups'>", text)
        self.assertIn("security.xml:5: res.groups record overrides unknown group other.g_c", text)

    def test_external_groups_come_from_the_configuration(self):
        xml = "<odoo>" + _group("g_a", "[(4, ref('mail.group_x'))]") + "</odoo>"
        root, m = _project(security_xml=xml)
        self.assertTrue(any("unknown group mail.group_x" in p for p in m.problems))
        root, m = _project(security_xml=xml, external_groups={"mail.group_x": ["base.group_user"]})
        self.assertEqual(m.problems, [])
        self.assertIn("base.group_user", m.closure(["m.g_a"]))

    def test_only_manifest_data_is_read(self):
        root, m = _project(security_xml="<odoo>" + _group("g_a") + "</odoo>")
        write(root / "addons" / "base" / "m" / "security" / "stray.xml", "<odoo>" + _group("g_stray") + "</odoo>")
        m = build(root)
        self.assertIn("m.g_a", m.groups)
        self.assertNotIn("m.g_stray", m.groups)

    def test_listed_but_missing_file_is_a_problem(self):
        root, m = _project(security_xml="<odoo/>")
        (root / "addons" / "base" / "m" / "security" / "security.xml").unlink()
        self.assertTrue(any("listed in the manifest of m but missing" in p for p in build(root).problems))

    def test_skipped_layers_are_not_read(self):
        root = mini_project(config=False)
        self.assertIn("mini_test.group_t", build(root).groups)
        self.assertNotIn("mini_test.group_t", build(root, skip_layers=("test",)).groups)

    def test_xml_records_of_ir_access_and_group_csv_files_are_refused(self):
        root, m = _project(security_xml='<odoo><record id="x" model="ir.access"><field name="name">n</field></record></odoo>')
        self.assertTrue(any("security.xml:1: unsupported form: <record model='ir.access'>" in p for p in m.problems))
        root = Path(tempfile.mkdtemp())
        mod = module(root, "base", "m", ["base"], ["security/res.groups.csv", "security/ir.ui.menu.csv"])
        write(mod / "security" / "res.groups.csv", "id,name\ng,G\n")
        write(mod / "security" / "ir.ui.menu.csv", "id,name\nm,M\n")
        text = "\n".join(build(root).problems)
        self.assertIn("res.groups.csv:1: unsupported form: res.groups.csv", text)
        self.assertIn("ir.ui.menu.csv:1: unsupported form: ir.ui.menu.csv", text)

    def test_zone_codes_are_collected_from_the_zone_model(self):
        root = mini_project()
        self.assertEqual(build(root, skip_layers=("test",), zone_model="mini.zone").zone_codes, {"head"})
        self.assertEqual(build(root, skip_layers=("test",)).zone_codes, set())


ACCESS_HEAD = "id,name,model_id,group_id/id,operation,domain\n"


class RowsTest(unittest.TestCase):
    def _matrix(self, rows: str, *groups: str, **kwargs):
        root, m = _project(
            security_xml="<odoo>" + _group("g_a", "[(4, ref('base.group_user'))]") + _group("g_b", "[(4, ref('g_a'))]") + "</odoo>",
            access_csv=ACCESS_HEAD + rows, **kwargs)
        self.assertEqual(m.problems, [])
        return m, m.matrix(m.closure(groups))

    def test_a_permission_row_grants_its_operations(self):
        _, mx = self._matrix("r1,r1,x.y,g_a,cr,\n", "m.g_a")
        self.assertEqual(mx, {"x.y": {"c": None, "r": None}})

    def test_permissions_or_and_a_row_without_domain_frees_the_operation(self):
        rows = "r1,r1,x.y,g_a,r,\"[('a', '=', 1)]\"\nr2,r2,x.y,g_b,r,\"[('b', '=', 2)]\"\nr3,r3,x.y,g_b,u,\"[('c', '=', 3)]\"\n"
        _, mx = self._matrix(rows, "m.g_b")
        self.assertEqual(mx["x.y"]["r"], frozenset({"[('a', '=', 1)]", "[('b', '=', 2)]"}))
        self.assertEqual(mx["x.y"]["u"], frozenset({"[('c', '=', 3)]"}))
        _, mx = self._matrix(rows + "r4,r4,x.y,g_a,r,\n", "m.g_b")
        self.assertIsNone(mx["x.y"]["r"])

    def test_a_group_the_role_lacks_grants_nothing(self):
        _, mx = self._matrix("r1,r1,x.y,g_b,crud,\n", "m.g_a")
        self.assertEqual(mx, {})

    def test_rows_without_a_group_are_restrictions_for_everyone(self):
        rows = "r1,r1,x.y,g_a,r,\nr2,r2,x.y,,crud,\"[('company_id', 'in', company_ids)]\"\nr3,r3,x.y,,r,\"[('a', '=', 1)]\"\n"
        m, mx = self._matrix(rows, "m.g_a")
        self.assertEqual(mx, {"x.y": {"r": None}})   # restrictions are not part of the role's matrix
        self.assertEqual(m.restrictions(), {"x.y": {"[('a', '=', 1)]": ["r"], "[('company_id', 'in', company_ids)]": ["c", "r", "u", "d"]}})

    def test_empty_list_domain_means_no_domain(self):
        self.assertEqual(normalize_domain(" [ ] "), "")
        self.assertEqual(normalize_domain("[]"), "")
        self.assertEqual(normalize_domain(""), "")
        self.assertEqual(normalize_domain("[('a',\n   '=', 1)]"), "[('a', '=', 1)]")

    def test_bad_rows_are_problems(self):
        rows = ("r1,r1,x.y,g_a,rc,\n"            # not in crud order
                "r2,r2,x.y,nowhere,r,\n"         # unknown group
                "r3,r3,,g_a,r,\n")               # no model
        root, m = _project(security_xml="<odoo>" + _group("g_a") + "</odoo>", access_csv=ACCESS_HEAD + rows)
        text = "\n".join(m.problems)
        self.assertIn("ir.access.csv:2: ir.access 'r1': operation 'rc'", text)
        self.assertIn("ir.access.csv:4: ir.access 'r3': empty model_id", text)
        self.assertIn("unknown group m.nowhere", text)
        self.assertEqual(len(m.rows), 1)   # only the row with an unknown group survives to be reported

    def test_unknown_columns_and_old_format_are_refused(self):
        root, m = _project(access_csv="id,name,model_id:id,group_id:id,perm_read\nr,r,model_x_y,,1\n")
        self.assertTrue(any("unsupported form: column(s) perm_read" in p for p in m.problems))
        root, m = _project(access_csv="id,name,model_id,perm_read\nr,r,x.y,1\n")
        self.assertTrue(any("column(s) perm_read" in p for p in m.problems))

    def test_a_csv_without_the_needed_columns_is_refused(self):
        root, m = _project(access_csv="id,name,model_id,group_id/id\nr,r,x.y,\n")
        self.assertTrue(any("need columns model_id (or model_id:id) and operation" in p for p in m.problems))
        root, m = _project(access_csv="id,name,operation\nr,r,r\n")
        self.assertTrue(any("need columns model_id" in p for p in m.problems))

    def test_model_id_xml_id_form_resolves_through_project_models(self):
        models = "from odoo import models\nclass A(models.Model):\n    _name = 'x.y'\n"
        root, m = _project(
            security_xml="<odoo>" + _group("g_a") + "</odoo>",
            access_csv="id,name,model_id:id,group_id/id,operation\nr,r,m.model_x_y,g_a,r\nq,q,m.model_nope,g_a,r\n",
            models_py=models)
        self.assertEqual([r.model for r in m.rows], ["x.y"])
        self.assertTrue(any("cannot resolve model xml id 'm.model_nope'" in p for p in m.problems))

    def test_inactive_rows_and_other_csv_columns(self):
        root, m = _project(security_xml="<odoo>" + _group("g_a") + "</odoo>",
                           access_csv="id,name,model_id,group_id/id,operation,active\nr,r,x.y,g_a,r,0\nq,q,x.z,g_a,r,1\n")
        self.assertEqual([r.model for r in m.rows], ["x.z"])


class MenusTest(unittest.TestCase):
    def test_visibility_follows_groups_actions_and_model_access(self):
        root = mini_project(config=False)
        m = build(root, skip_layers=("test",))
        worker = m.closure(["mini_core.group_worker"])
        boss = m.closure(["mini_core.group_boss"])
        audit = m.closure(["mini_core.group_audit"])
        self.assertEqual(m.visible_menus(worker), ["mini_core.menu_items", "mini_core.menu_root"])
        # the notes menu needs its group, the secret one a readable model, the tech one debug mode
        self.assertEqual(m.visible_menus(boss), ["mini_core.menu_items", "mini_core.menu_notes", "mini_core.menu_root"])
        # a visible leaf brings its ancestors: settings has no action of its own
        self.assertEqual(m.visible_menus(audit), ["mini_core.menu_items", "mini_core.menu_nested",
                                                  "mini_core.menu_root", "mini_core.menu_settings"])

    def test_debug_mode_shows_technical_menus(self):
        m = build(mini_project(config=False), skip_layers=("test",))
        worker = m.closure(["mini_core.group_worker"])
        self.assertIn("mini_core.menu_tech", m.visible_menus(worker, debug=True))
        self.assertNotIn("mini_core.menu_tech", m.visible_menus(worker))

    def test_menu_forms(self):
        menus = """<odoo>
            <record id="act" model="ir.actions.act_window"><field name="res_model">x.y</field></record>
            <record id="act_s" model="ir.actions.server"><field name="model_id" ref="model_x_y"/></record>
            <menuitem id="root" name="Root"><menuitem id="child" name="Child" action="act"/></menuitem>
            <record id="rec" model="ir.ui.menu">
                <field name="name">Rec</field>
                <field name="parent_id" ref="root"/>
                <field name="action" eval="'ir.actions.server,%d' % ref('act_s')"/>
                <field name="group_ids" eval="[(4, ref('g_a'))]"/>
            </record>
            <menuitem id="child" groups="g_a"/>
            <menuitem id="root" groups="g_a,-g_a"/>
            <menuitem id="off" name="Off" parent="root" action="act" active="False"/>
        </odoo>"""
        root, m = _project(security_xml="<odoo>" + _group("g_a") + "</odoo>", menus_xml=menus,
                           access_csv=ACCESS_HEAD + "r,r,x.y,g_a,r,\n",
                           models_py="from odoo import models\nclass A(models.Model):\n    _name = 'x.y'\n")
        self.assertEqual(m.problems, [])
        self.assertEqual(m.menus["m.child"].parent, "m.root")      # nested
        self.assertEqual(m.menus["m.child"].groups, {"m.g_a"})     # a later record adds groups
        self.assertEqual(m.menus["m.root"].groups, set())          # `-g` removes
        self.assertEqual(m.menus["m.rec"].action, "m.act_s")
        self.assertEqual(m.actions["m.act_s"].model, "x.y")
        self.assertFalse(m.menus["m.off"].active)
        seen = m.visible_menus(m.closure(["m.g_a"]))
        self.assertEqual(seen, ["m.child", "m.rec", "m.root"])
        self.assertEqual(m.visible_menus(m.closure(["base.group_user"])), [])   # nothing without the group

    def test_menu_record_groups_may_use_the_older_field_name(self):
        menus = """<odoo>
            <record id="act" model="ir.actions.client"><field name="tag">t</field></record>
            <record id="m1" model="ir.ui.menu"><field name="name">M</field><field name="action" ref="act"/>
                <field name="groups_id" eval="[(6, 0, [ref('g_a')])]"/></record>
        </odoo>"""
        root, m = _project(security_xml=_wrap(_group("g_a")), menus_xml=menus)
        self.assertEqual(m.problems, [])
        self.assertEqual(m.menus["m.m1"].groups, {"m.g_a"})

    def test_a_group_hidden_ancestor_cuts_the_branch(self):
        menus = """<odoo>
            <record id="act" model="ir.actions.client"><field name="tag">t</field></record>
            <menuitem id="root" name="Root"/>
            <menuitem id="mid" name="Mid" parent="root" groups="g_a"/>
            <menuitem id="leaf" name="Leaf" parent="mid" action="act"/>
        </odoo>"""
        root, m = _project(security_xml="<odoo>" + _group("g_a") + "</odoo>", menus_xml=menus)
        self.assertEqual(m.visible_menus(m.closure(["base.group_user"])), [])
        self.assertEqual(m.visible_menus(m.closure(["m.g_a"])), ["m.leaf", "m.mid", "m.root"])

    def test_foreign_actions_and_parents_are_assumed_to_exist(self):
        menus = """<odoo>
            <menuitem id="leaf" name="Leaf" parent="base.menu_x" action="base.action_y"/>
            <menuitem id="bad" name="Bad" parent="m.nope" action="m.nope_action"/>
        </odoo>"""
        root, m = _project(menus_xml=menus)
        self.assertEqual(m.visible_menus(m.closure(["base.group_user"])), ["m.leaf"])
        self.assertTrue(any("menu m.bad: unknown parent m.nope" in p for p in m.problems))
        self.assertTrue(any("menu m.bad: unknown action m.nope_action" in p for p in m.problems))

    def test_unknown_menu_forms_are_problems(self):
        menus = """<odoo>
            <record id="r" model="ir.ui.menu"><field name="action" eval="ref('a')"/></record>
            <delete model="ir.ui.menu" search="[]"/>
        </odoo>"""
        root, m = _project(menus_xml=menus)
        text = "\n".join(m.problems)
        self.assertIn("unsupported form: menu action eval", text)
        self.assertIn("unsupported form: <delete model='ir.ui.menu'>", text)


class ModelsTest(unittest.TestCase):
    def test_project_models_with_their_kind(self):
        m = build(mini_project(config=False), skip_layers=("test",))
        self.assertEqual(sorted(m.models), ["core.item", "core.mixin", "core.note", "core.secret", "core.wizard", "hr.person"])
        self.assertTrue(m.models["core.mixin"].abstract)
        self.assertTrue(m.models["core.wizard"].transient)
        self.assertFalse(m.models["core.item"].abstract or m.models["core.item"].transient)

    def test_an_extension_of_an_existing_model_is_not_a_new_model(self):
        models = ("from odoo import models\n"
                  "class A(models.Model):\n    _inherit = 'res.partner'\n"
                  "class B(models.Model):\n    _name = 'res.partner'\n    _inherit = ['res.partner', 'mail.thread']\n")
        root, m = _project(models_py=models)
        self.assertEqual(m.models, {})


if __name__ == "__main__":
    unittest.main()
