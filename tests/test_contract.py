import contextlib
import io
import json
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from pydacc.cli import main
from pydacc.config import load_roles_config
from pydacc.docs import loaded_docs, render_json, render_md
from pydacc.query import QueryError, render_text, render_xml, run_query
from pydacc.roles import RoleCache, load_role_model, roles_check
from pydacc.roles_snapshot import compute
from pydacc.snapshot import DocsSnapshot, run_check
from pydacc.spec import (
    RFC_SECTIONS, Doc, Grant, NoAccess, Section, Sees, Status, data_class, grant, no_access, plan, rfc, sees,
)

from tests.roles_fixture import CORE_MODELS, SNAPSHOTS, TOML, mini_project, module, write

SECTIONS = ", ".join(f'Section("{t}", "x")' for t in RFC_SECTIONS)
CORE = Path("addons/base/mini_core")

# the fixture, as the code computes it:
#   worker  core.item r (company)            core.note r (own)
#   boss    core.item crud (company)         core.note cru (all)      hr.person cru (all)     (+ worker's, boss includes worker)
GOOD = """
    grant("worker", "core.item", "r", scope="company"),
    grant("worker", "core.note", "r", scope="own"),
    grant("boss", "core.item", "crud", scope="company"),
    grant("boss", "core.note", "cru", scope="all"),
    grant("boss", "hr.person", "cru", scope="all"),
"""

TEST_FILE = '''class MiniCase:
    def test_approve(self):
        pass

    def test_return(self):
        pass


class OtherCase:
    pass
'''

NOTE_WITH_FIELDS = CORE_MODELS.replace(
    'class Note(models.Model):\n    _name = "core.note"\n',
    'class Note(models.Model):\n    _name = "core.note"\n    owner = fields.Char()\n    passport = fields.Char()\n',
).replace("from odoo import models", "from odoo import fields, models")


def doc_source(module_name, access="", status="draft", impl="", supersedes="", kind="rfc"):
    parts = [f"sections=({SECTIONS},)", f"access=({access}\n)"]
    if impl:
        parts.append(f'implementation="{impl}"')
    if supersedes:
        parts.append(f"supersedes=({supersedes},)")
    return (
        "from pydacc.spec import Section, grant, no_access, plan, ref, rfc, sees\n"
        f'doc = {kind}("{module_name}", "T", "{status}", {", ".join(parts)})\n'
    )


def put_doc(root, module_name, ident, access="", layer="base", **kw):
    kind = kw.get("kind", "rfc")
    write(root / "addons" / layer / module_name / ("rfc" if kind == "rfc" else "plan") / f"{ident}.py",
          doc_source(module_name, access, **kw))


def ready(root):
    """Write the snapshots of the project as it is, so that only the contract speaks."""
    for name, text in compute(load_role_model(root)).items():
        write(root / SNAPSHOTS / name, text)
    return root


def project(access=GOOD, **kw):
    root = mini_project()
    write(root / CORE / "tests" / "test_mini.py", TEST_FILE)
    ready(root)
    if access is not None:
        put_doc(root, "mini_core", "0001", access, **kw)
    return root


def check(root):
    hard, soft = roles_check(root)
    return hard, [w for w in soft if "core.secret" not in w]      # the fixture's own warning


def only(lines, needle):
    found = [x for x in lines if needle in x]
    return found


def _cli(root: Path, *argv: str):
    out, err = io.StringIO(), io.StringIO()
    cwd = os.getcwd()
    os.chdir(root)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = main(list(argv))
            except SystemExit as exc:
                code = exc.code
    finally:
        os.chdir(cwd)
    return code, out.getvalue(), err.getvalue()


# --------------------------------------------------------------------------
# The constructs


class SpecTest(unittest.TestCase):
    def test_ops_are_crud_letters_in_order_and_named_actions(self):
        self.assertEqual(grant("a", "m.x", "ucr", scope="own").ops, "cru")
        g = grant("a", "m.x", ["r", "action:approve", "action:return", "action:approve"], scope="all")
        self.assertEqual((g.ops, g.actions), ("r", ("approve", "return")))
        g = grant("a", "m.x", "r, action:approve action:a2", scope="own")
        self.assertEqual((g.ops, g.actions), ("r", ("approve", "a2")))
        g = grant("a", "m.x", "action:approve")
        self.assertEqual((g.ops, g.actions, g.scope), ("", ("approve",), ""))

    def test_a_scope_is_required_with_crud_and_never_defaulted(self):
        with self.assertRaises(ValueError) as ctx:
            grant("a", "m.x", "r")
        self.assertIn("scope is required", str(ctx.exception))
        with self.assertRaises(ValueError):
            grant("a", "m.x", ["r", "action:approve"])
        self.assertEqual(grant("a", "m.x", "action:approve", scope="own").scope, "own")      # kept, not compared

    def test_wrong_shapes_are_refused_when_written(self):
        for kw in (
            dict(ops="x", scope="own"),                        # not a crud letter
            dict(ops="", scope="own"),                         # nothing
            dict(ops="action:", scope="own"),
            dict(ops="action:Bad-Name", scope="own"),
            dict(ops="r", scope="everyone"),                   # outside the vocabulary
            dict(ops="r", scope=""),
        ):
            with self.assertRaises(ValueError, msg=kw):
                grant("a", "m.x", **kw)
        for kw in (dict(ops=5, scope="own"), dict(ops=("r", 5), scope="own"), dict(ops="r", scope="own", test=5),
                   dict(ops="r", scope="own", when=3), dict(ops="r", scope="own", test=(5,))):
            with self.assertRaises((TypeError, ValueError), msg=kw):
                grant("a", "m.x", **kw)
        with self.assertRaises(ValueError):
            grant("", "m.x", "r", scope="own")
        with self.assertRaises(TypeError):
            grant(None, "m.x", "r", scope="own")

    def test_a_test_is_one_id_or_several(self):
        self.assertEqual(grant("a", "m.x", "r", scope="own", test="m.tests.t.C.m").test, ("m.tests.t.C.m",))
        self.assertEqual(grant("a", "m.x", "r", scope="own", test=["a.tests.t", "b.tests.t"]).test, ("a.tests.t", "b.tests.t"))

    def test_sees(self):
        s = sees("a", "m.x", ("general", "pdn"), note="n")
        self.assertEqual((s.data, s.note), (("general", "pdn"), "n"))
        self.assertEqual(sees("a", "m.x", data=["pdn"]).data, ("pdn",))
        for bad in ("pdn", (), ("pdn", "pdn"), ("",)):
            with self.assertRaises((TypeError, ValueError), msg=bad):
                sees("a", "m.x", bad)

    def test_data_class(self):
        dc = data_class("hrm.employee", "pdn", fields=("birthday", "inn"), note="n")
        self.assertEqual((dc.model, dc.cls, dc.fields), ("hrm.employee", "pdn", ("birthday", "inn")))
        for kw in (dict(cls="general", fields=("a",)), dict(cls="pdn", fields=()), dict(cls="pdn", fields=("a", "a")),
                   dict(cls="pdn", fields=("",)), dict(cls="", fields=("a",))):
            with self.assertRaises(ValueError, msg=kw):
                data_class("m.x", **kw)
        with self.assertRaises(TypeError):
            data_class("m.x", "pdn", fields="birthday")

    def test_access_of_a_document(self):
        self.assertEqual(rfc("m", "t", "draft").access, ())
        doc = rfc("m", "t", "draft", access=[grant("a", "m.x", "r", scope="own"), sees("a", "m.x", ("general",))])
        self.assertEqual([type(e) for e in doc.access], [Grant, Sees])
        self.assertEqual(plan("m", "t", "draft", access=(no_access("only a label"),)).access, (NoAccess("only a label"),))
        with self.assertRaises(ValueError):
            rfc("m", "t", "draft", access=(no_access("x"), grant("a", "m.x", "r", scope="own")))
        with self.assertRaises(TypeError):
            rfc("m", "t", "draft", access=("a",))
        with self.assertRaises(TypeError):
            rfc("m", "t", "draft", access=grant("a", "m.x", "r", scope="own"))
        with self.assertRaises(ValueError):
            no_access(" ")


class ConfigTest(unittest.TestCase):
    def _cfg(self, text):
        root = Path(tempfile.mkdtemp())
        write(root / "pydacc.toml", text)
        return load_roles_config(root)

    def test_defaults(self):
        cfg = load_roles_config(Path(tempfile.mkdtemp()))
        self.assertEqual(cfg.require_access, "off")
        self.assertEqual(cfg.data_classes, ("general", "pdn", "pay", "medical"))
        self.assertEqual(cfg.domains, {"subordinates_today": ("is_subordinate_today",)})
        self.assertEqual(self._cfg("[roles]\nsnapshots = 'a'\n"), self._cfg("[roles]\nsnapshots = 'a'\n"))

    def test_values(self):
        cfg = self._cfg('[roles]\nrequire_access = "warn"\ndata_classes = ["general", "bank"]\n'
                        '[roles.domains]\nparticipant = ["current_approver_ids", "log_ids.*"]\nown = ["owner_id"]\n')
        self.assertEqual(cfg.require_access, "warn")
        self.assertEqual(cfg.data_classes, ("general", "bank"))
        self.assertEqual(cfg.domains, {"subordinates_today": ("is_subordinate_today",),
                                       "participant": ("current_approver_ids", "log_ids.*"), "own": ("owner_id",)})
        cfg = self._cfg('[roles.domains]\nsubordinates_today = ["team_ok"]\n')
        self.assertEqual(cfg.domains["subordinates_today"], ("team_ok",))         # a named class replaces its default

    def test_bad_values_are_refused(self):
        for text in ('[roles]\nrequire_access = "loud"\n', '[roles]\ndata_classes = "pdn"\n', '[roles]\ndata_classes = []\n',
                     '[roles]\ndata_classes = ["pdn"]\n', '[roles]\ndata_classes = ["general", "general"]\n',
                     '[roles]\ndata_classes = ["general", ""]\n',
                     '[roles]\ndomains = 1\n', '[roles.domains]\nall = ["x"]\n', '[roles.domains]\nown = "x"\n',
                     '[roles.domains]\nown = [1]\n'):
            with self.assertRaises(ValueError, msg=text):
                self._cfg(text)


class RenderTest(unittest.TestCase):
    def _doc(self, **kw):
        return rfc("m", "T", "draft", **kw)

    def test_a_document_without_access_renders_as_before(self):
        from pydacc.docs import Located

        loc = Located(Path("x.py"), "rfc", "base", "m", "0001", "x.py")
        doc = self._doc()
        self.assertNotIn("Доступ", render_md(loc, doc, Status.DRAFT))
        self.assertNotIn("access", json.loads(render_json(loc, doc, Status.DRAFT)))

    def test_md_and_json(self):
        from pydacc.docs import Located

        loc = Located(Path("x.py"), "rfc", "base", "m", "0001", "x.py")
        doc = self._doc(access=(
            grant("hr_head", "hrm.leave", ["cru", "action:approve"], scope="company", when="только черновик",
                  test="m.tests.t.C.m", note="n"),
            sees("hr_head", "hrm.employee", ("general", "pdn")),
        ))
        md = render_md(loc, doc, Status.DRAFT)
        self.assertIn("## Доступ", md)
        self.assertIn("- `hr_head` · `hrm.leave` · cru action:approve · область: company · если: только черновик "
                      "· тест: `m.tests.t.C.m` — n", md)
        self.assertIn("- `hr_head` видит `hrm.employee`: general, pdn", md)
        data = json.loads(render_json(loc, doc, Status.DRAFT))
        self.assertEqual(data["access"][0]["actions"], ["approve"])
        self.assertEqual(data["access"][1]["data"], ["general", "pdn"])
        self.assertIn("Доступ не меняется: нет", render_md(loc, self._doc(access=(no_access("нет"),)), Status.DRAFT))


# --------------------------------------------------------------------------
# docs check


class CheckTest(unittest.TestCase):
    def test_a_contract_that_matches_the_code_is_silent(self):
        hard, soft = check(project())
        self.assertEqual((hard, soft), ([], []))

    def test_without_a_contract_nothing_is_said(self):
        self.assertEqual(check(project(access=None)), ([], []))

    def test_an_operation_no_grant_gives_is_widen(self):
        root = project(GOOD.replace('"hr.person", "cru"', '"hr.person", "cr"'))
        hard, soft = check(root)
        self.assertEqual(len(hard), 1, hard)
        self.assertIn("addons/base/mini_core/security/roles.py: WIDEN role boss, model hr.person: u: no live grant gives it", hard[0])
        self.assertEqual(soft, [])

    def test_every_role_with_access_to_a_contracted_model_must_be_covered(self):
        root = project("""grant("worker", "core.item", "r", scope="company"),""")
        hard, _ = check(root)
        self.assertEqual(len(hard), 1, hard)
        self.assertIn("WIDEN role boss, model core.item: cud: no live grant gives it", hard[0])

    def test_a_scope_wider_than_the_grants_is_widen(self):
        root = project(GOOD.replace('"core.note", "cru", scope="all"', '"core.note", "cru", scope="own"'))
        hard, _ = check(root)
        self.assertEqual(len(hard), 1, hard)
        self.assertIn("WIDEN role boss, model core.note: cru: reaches all where the contract gives own", hard[0])

    def test_scopes_of_the_same_operation_add_up_and_a_narrower_code_is_not_widen(self):
        root = project(GOOD + 'grant("boss", "core.note", "c", scope="own"),')
        self.assertEqual(check(root), ([], []))
        # a contract that gives a company where the code gives own: the code is narrower, not wider
        root = project(GOOD.replace('"core.note", "r", scope="own"', '"core.note", "r", scope="company"'))
        hard, soft = check(root)
        self.assertEqual(hard, [])
        self.assertEqual(len(soft), 1, soft)
        self.assertIn("not implemented: grant(worker, core.note, r): r: the contract gives company, the code gives own", soft[0])

    def test_a_grant_the_code_does_not_honour_is_a_warning(self):
        root = project(GOOD + 'grant("worker", "core.item", "d", scope="company"),')
        hard, soft = check(root)
        self.assertEqual(hard, [])
        self.assertEqual(len(soft), 1, soft)
        self.assertIn("not implemented: grant(worker, core.item, d): d: the code gives the role no such access", soft[0])

    def test_the_restrictions_that_bind_everyone_count(self):
        # core.item has a company rule for everyone: a contract of «all» is more than the code gives; «own» is less
        root = project(GOOD.replace('"core.item", "r", scope="company"', '"core.item", "r", scope="all"'))
        hard, soft = check(root)
        self.assertEqual(hard, [])
        self.assertIn("the contract gives all, the code gives company", soft[0])
        root = project(GOOD.replace('"core.item", "r", scope="company"', '"core.item", "r", scope="own"'))
        hard, _ = check(root)
        self.assertTrue(any("WIDEN role worker, model core.item: r: reaches company where the contract gives own" in h
                            for h in hard), hard)

    def test_an_included_roles_contract_is_the_roles_own_and_its_violation_is_reported_once(self):
        root = project(GOOD.replace('grant("worker", "core.note", "r", scope="own"),', ""))
        hard, _ = check(root)
        # worker reads core.note with no grant; boss includes worker and says nothing new about r
        self.assertEqual(len(hard), 1, hard)
        self.assertIn("WIDEN role worker, model core.note: r: no live grant gives it", hard[0])

    def test_a_violation_that_comes_through_an_included_role_is_reported_for_that_role_only(self):
        # only worker is given core.item: boss includes it and reads company records where the contract gives own,
        # exactly as worker does — the line is worker's; boss's own extra rights are boss's
        root = project('grant("worker", "core.item", "r", scope="own"),')
        hard, _ = check(root)
        self.assertEqual(len(hard), 2, hard)
        self.assertIn("WIDEN role boss, model core.item: cud: no live grant gives it", hard[0])
        self.assertIn("WIDEN role worker, model core.item: r: reaches company where the contract gives own", hard[1])

    def test_an_included_role_gives_its_grants_to_the_including_role(self):
        # boss has no grant for r on core.item of its own: worker's grant (included) covers it
        root = project(GOOD.replace('grant("boss", "core.item", "crud", scope="company"),',
                                    'grant("boss", "core.item", "cud", scope="company"),'))
        self.assertEqual(check(root), ([], []))

    def test_unknown_role_with_a_hint(self):
        root = project(GOOD + 'grant("bos", "core.note", "r", scope="all"),')
        hard, _ = check(root)
        self.assertEqual(len(hard), 1, hard)
        self.assertIn("grant(bos, core.note, r): unknown role 'bos' (did you mean boss?)", hard[0])
        root = project(GOOD + 'grant("zzz", "core.note", "r", scope="all"),')
        self.assertIn("(roles are the keys of security/roles.py)", check(root)[0][0])

    def test_unknown_model_is_a_warning_until_the_document_is_implemented(self):
        access = GOOD + 'grant("boss", "hr.new", "r", scope="all"),'
        hard, soft = check(project(access))
        self.assertEqual(hard, [])
        self.assertTrue(any("model 'hr.new' is not in the project's code or access rows (not implemented yet?)" in w
                            for w in soft), soft)
        self.assertFalse(any("not implemented: grant(boss, hr.new" in w for w in soft), soft)      # said once
        hard, _ = check(project(access, impl="implemented"))
        self.assertTrue(any("model 'hr.new'" in h and "although the document is IMPLEMENTED" in h for h in hard), hard)

    def test_known_models_are_the_projects_declared_extended_and_those_with_rows(self):
        root = project(GOOD)
        write(root / CORE / "models" / "ext.py",
              "from odoo import models\n\n\nclass Partner(models.Model):\n    _inherit = 'res.partner'\n")
        csv = root / CORE / "security" / "ir.access.csv"
        write(csv, csv.read_text() + "a_rows_only,x,platform.thing,group_worker,r,\n")
        ready(root)
        put_doc(root, "mini_core", "0001", GOOD + """
            grant("worker", "res.partner", "r", scope="all", note="extended by the project"),
            grant("worker", "platform.thing", "r", scope="all"),
        """, impl="implemented")
        hard, soft = check(root)
        self.assertFalse(any("is not in the project's code" in x for x in hard + soft), (hard, soft))

    def test_when_and_actions_need_a_test_that_exists(self):
        root = project(GOOD + """
            grant("worker", "core.note", "action:approve"),
            grant("boss", "core.note", "r", scope="all", when="только черновик"),
            grant("boss", "core.note", "action:return", test="mini_core.tests.test_mini.MiniCase.test_return"),
            grant("boss", "core.note", "r", scope="all", when="проверено", test="mini_core.tests.test_mini.MiniCase"),
            grant("boss", "core.note", "r", scope="all", when="проверено", test="mini_core.tests.test_mini"),
        """)
        hard, soft = check(root)
        self.assertEqual(len(hard), 2, hard)
        self.assertIn("grant(worker, core.note, action:approve): needs a test — a grant with an action", hard[0])
        self.assertIn("grant(boss, core.note, r): needs a test — a grant with when", hard[1])

    def test_a_test_id_must_resolve_like_the_one_of_a_scenario(self):
        for test, why in (
            ("mini_core.tests.test_nope.MiniCase.test_x", "no file addons/base/mini_core/tests/test_nope.py"),
            ("mini_core.tests.test_mini.Nope.test_x", "no class 'Nope'"),
            ("mini_core.tests.test_mini.MiniCase.test_nope", "no method 'MiniCase.test_nope'"),
            ("no_module.tests.test_mini.MiniCase.test_x", "no module 'no_module'"),
            ("mini_core.test_mini", "malformed test id"),
        ):
            # an accepted decision (a draft or planned one only warns: test_contract_goal.py)
            hard, _ = check(project(GOOD + f'grant("boss", "core.note", "action:approve", test="{test}"),',
                                    status="accepted"))
            self.assertEqual(len(hard), 1, (test, hard))
            self.assertIn(f"test {test!r}: {why}", hard[0])

    def test_sees_classes_are_the_projects(self):
        root = project(GOOD + 'sees("worker", "core.note", ("general", "bank")),')
        hard, _ = check(root)
        self.assertEqual(len(hard), 1, hard)
        self.assertIn("sees(worker, core.note): unknown class of data 'bank'", hard[0])

    def test_a_contract_does_not_move_with_a_superseded_or_cancelled_document(self):
        # 0001 gives everything; 0002 supersedes it and forgets «d» on core.item
        root = project(GOOD)
        put_doc(root, "mini_core", "0002", GOOD.replace('"core.item", "crud"', '"core.item", "cru"'),
                supersedes='ref("mini_core", "rfc", "0001")')
        hard, _ = check(root)
        self.assertEqual(len(hard), 1, hard)
        self.assertIn("WIDEN role boss, model core.item: d: no live grant gives it", hard[0])
        # cancelled: the document says nothing any more — nothing is under contract
        root = project(GOOD, status="cancelled")
        self.assertEqual(check(root), ([], []))
        # accepted counts like draft
        root = project(GOOD.replace('"hr.person", "cru"', '"hr.person", "cr"'), status="accepted")
        self.assertEqual(len(check(root)[0]), 1)

    def test_contracts_of_several_documents_add_up(self):
        root = project(GOOD.replace('grant("boss", "hr.person", "cru", scope="all"),', ""))
        put_doc(root, "mini_hr", "0001", 'grant("boss", "hr.person", "cru", scope="all"),')
        self.assertEqual(check(root), ([], []))
        # and once only the second one names hr.person, it alone must be complete
        put_doc(root, "mini_hr", "0001", 'grant("boss", "hr.person", "r", scope="all"),')
        hard, _ = check(root)
        self.assertEqual(len(hard), 1, hard)
        self.assertIn("model hr.person: cu: no live grant gives it", hard[0])

    def test_an_unreadable_domain_is_a_loud_error_and_not_a_guess(self):
        root = mini_project()
        write(root / CORE / "tests" / "test_mini.py", TEST_FILE)
        csv = root / CORE / "security" / "ir.access.csv"
        write(csv, csv.read_text() + "a_odd,odd,core.note,group_worker,r,\"[('record_id', 'weird', 'read')]\"\n")
        ready(root)
        put_doc(root, "mini_core", "0001", GOOD)
        hard, soft = check(root)
        self.assertEqual(soft, [])          # an unreadable domain is not also «not implemented»
        text = "\n".join(hard)
        self.assertIn("role worker, model core.note: r: the access domain cannot be classified "
                      "(('record_id', 'weird', 'read'))", text)
        self.assertIn("[roles.domains]", text)
        self.assertEqual(len([h for h in hard if "role boss, model core.note" in h]), 0, hard)   # boss's row frees it
        put_doc(root, "mini_core", "0001", GOOD.replace('"core.note", "r", scope="own"', '"core.note", "r", scope="company"'))
        hard, soft = check(root)
        self.assertEqual(soft, [])          # nor «the code gives less» when the code cannot be read
        self.assertTrue(any("cannot be classified" in h for h in hard), hard)
        put_doc(root, "mini_core", "0001", GOOD)
        # a project that knows what the field means says so
        write(root / "pydacc.toml", TOML + '\n[roles.domains]\nparticipant = ["record_id"]\n')
        ready(root)
        hard, soft = check(root)
        self.assertTrue(any("worker, model core.note: r: reaches participant" in h for h in hard), hard)
        put_doc(root, "mini_core", "0001", GOOD + 'grant("worker", "core.note", "r", scope="participant"),')
        self.assertEqual(check(root), ([], []))

    def test_a_participant_pattern_separates_the_approver_from_the_owner(self):
        root = mini_project()
        write(root / CORE / "tests" / "test_mini.py", TEST_FILE)
        csv = root / CORE / "security" / "ir.access.csv"
        write(csv, csv.read_text() + "a_appr,appr,core.note,group_worker,u,\"['|', ('owner', '=', user.id), "
                                     "('approver_ids', 'in', user.ids)]\"\n")
        write(root / "pydacc.toml", TOML + '\n[roles.domains]\nparticipant = ["approver_ids"]\n')
        ready(root)
        put_doc(root, "mini_core", "0001", GOOD + 'grant("worker", "core.note", "u", scope="own"),')
        hard, _ = check(root)
        self.assertEqual(len(hard), 1, hard)
        self.assertIn("WIDEN role worker, model core.note: u: reaches participant where the contract gives own", hard[0])
        put_doc(root, "mini_core", "0001", GOOD + 'grant("worker", "core.note", "u", scope="own"),\n'
                                                 'grant("worker", "core.note", "u", scope="participant"),')
        self.assertEqual(check(root), ([], []))

    def test_a_broken_access_data_is_the_only_thing_said(self):
        root = project(GOOD.replace('"hr.person", "cru"', '"hr.person", "cr"'))
        csv = root / CORE / "security" / "ir.access.csv"
        write(csv, csv.read_text() + "bad,bad,core.item,group_nope,r,\n")
        hard, _ = check(root)
        self.assertTrue(any("unknown group mini_core.group_nope" in h for h in hard), hard)
        self.assertFalse(any("WIDEN" in h for h in hard), hard)      # the comparison would be of a wrong matrix

    def test_no_roles_registry_and_an_access_section_is_an_error(self):
        root = Path(tempfile.mkdtemp())
        module(root, "base", "m", ["base"], [])
        put_doc(root, "m", "0001", 'grant("a", "m.x", "r", scope="own"),')
        hard, soft = roles_check(root)
        self.assertEqual(soft, [])
        self.assertEqual(len(hard), 1, hard)
        self.assertIn("addons/base/m/rfc/0001.py: has an «Доступ» section but the project declares no roles", hard[0])
        put_doc(root, "m", "0001", "")
        self.assertEqual(roles_check(root), ([], []))

    def test_docs_check_carries_the_contract(self):
        root = project(GOOD.replace('"hr.person", "cru"', '"hr.person", "cr"'))
        hard, soft = run_check(root)
        self.assertTrue(any("WIDEN role boss, model hr.person: u" in h for h in hard), hard)
        hard, soft = run_check(project())
        self.assertEqual(hard, [])


LOG_MODEL = NOTE_WITH_FIELDS + '''

class Log(models.Model):
    _name = "core.log"
    record_id = fields.Many2one("core.note")
'''
LOG_ROW = "a_log_worker,log worker,core.log,group_worker,ru,\"[('record_id', 'access', 'read')]\"\n"
LOG_GOOD = GOOD + '''
    grant("worker", "core.log", "r", scope="own"),
    grant("boss", "core.log", "ru", scope="all"),
'''


class ParentAccessTest(unittest.TestCase):
    """A row ('record_id', 'access', 'read') is as readable as the parent record, for the same operation."""

    def _root(self, access=LOG_GOOD, models=LOG_MODEL):
        root = mini_project()
        write(root / CORE / "tests" / "test_mini.py", TEST_FILE)
        write(root / CORE / "models" / "item.py", models)
        csv = root / CORE / "security" / "ir.access.csv"
        write(csv, csv.read_text() + LOG_ROW)
        ready(root)
        put_doc(root, "mini_core", "0001", access)
        return root

    def test_the_log_is_as_readable_as_its_note(self):
        # worker reads own notes, so own logs; u: the worker cannot update notes, so the row gives it nothing
        self.assertEqual(check(self._root()), ([], []))

    def test_boss_reads_all_logs_because_it_reads_all_notes(self):
        root = self._root(LOG_GOOD.replace('"core.log", "ru", scope="all"', '"core.log", "ru", scope="own"'))
        hard, _ = check(root)
        self.assertEqual(len(hard), 1, hard)
        self.assertIn("WIDEN role boss, model core.log: ru: reaches all where the contract gives own", hard[0])

    def test_a_grant_the_parent_does_not_allow_is_not_implemented(self):
        root = self._root(LOG_GOOD + 'grant("worker", "core.log", "u", scope="own"),')
        hard, soft = check(root)
        self.assertEqual(hard, [])
        self.assertEqual(len(soft), 1, soft)
        self.assertIn("not implemented: grant(worker, core.log, u): u: the contract gives own, the code gives none", soft[0])

    def test_the_parent_is_followed_through_the_notes_company_rule_too(self):
        root = self._root()
        csv = root / CORE / "security" / "ir.access.csv"
        write(csv, csv.read_text() + "r_note_company,note company,core.note,,r,\"[('company_id', 'in', company_ids)]\"\n")
        ready(root)
        hard, soft = check(root)
        # reading a log now takes reading its note, which takes the company: the boss's logs are company, no longer all;
        # the update binds no company rule, so ru is only half honoured
        self.assertEqual(hard, [])
        self.assertTrue(any("grant(boss, core.log, ru): r: the contract gives all, the code gives company" in w
                            for w in soft), soft)

    def test_a_field_the_code_does_not_declare_is_unknown_and_loud(self):
        root = self._root(models=NOTE_WITH_FIELDS + '''

class Log(models.Model):
    _name = "core.log"
''')
        hard, soft = check(root)
        text = "\n".join(hard)
        self.assertIn("role worker, model core.log: ru: the access domain cannot be classified "
                      "(('record_id', 'access', …): the comodel of core.log.record_id is not found in the project's code)", text)
        self.assertEqual(soft, [])


class ModelIndexTest(unittest.TestCase):
    def test_comodels_are_followed_by_path_and_through_parents(self):
        from pydacc.modelinfo import model_index
        from pydacc.stories import modules

        root = mini_project()
        write(root / CORE / "models" / "item.py", """from odoo import fields, models


class Base(models.AbstractModel):
    _name = "core.base"
    record_id = fields.Many2one(comodel_name="core.note", string="x")
    plain = fields.Char()


class Note(models.Model):
    _name = "core.note"
    owner_id = fields.Many2one("core.item")
    many = fields.Many2many("core.item")


class Log(models.Model):
    _name = "core.log"
    _inherit = ["core.base"]
    dyn_id = fields.Many2one(SOME_NAME)


class Ext(models.Model):
    _inherit = "core.note"
    extra_id = fields.Many2one("core.log")
""")
        index = model_index(root, modules(root)[0], ("test",))
        self.assertEqual(index.comodel("core.note", "owner_id"), "core.item")
        self.assertEqual(index.comodel("core.log", "record_id"), "core.note")          # from the parent
        self.assertEqual(index.comodel("core.log", "record_id.extra_id"), "core.log")   # a path, through an extension
        self.assertEqual(index.comodel("core.log", "record_id.owner_id"), "core.item")
        for model, path in (("core.note", "many"), ("core.log", "dyn_id"), ("core.log", "plain"), ("core.log", "nope"),
                            ("core.log", "record_id.nope"), ("no.model", "record_id")):
            self.assertIsNone(index.comodel(model, path), (model, path))


class RequireAccessTest(unittest.TestCase):
    def _root(self, mode, **kw):
        root = project(None)
        write(root / "pydacc.toml", TOML + f'require_access = "{mode}"\n')
        put_doc(root, "mini_core", "0001", **kw)
        return root

    def _lines(self, root):
        hard, soft = check(root)
        return [x for x in hard + soft if "no «Доступ» section" in x], hard, soft

    def test_off_says_nothing(self):
        found, hard, soft = self._lines(self._root("off"))
        self.assertEqual((found, hard, soft), ([], [], []))

    def test_warn_and_error(self):
        found, hard, soft = self._lines(self._root("warn"))
        self.assertEqual((len(found), hard), (1, []))
        self.assertIn("addons/base/mini_core/rfc/0001.py: no «Доступ» section ([roles] require_access = 'warn')", soft[0])
        found, hard, soft = self._lines(self._root("error"))
        self.assertEqual((len(found), soft), (1, []))
        self.assertIn("no_access('why this changes no access')", hard[0])

    def test_a_decision_that_says_it_changes_no_access_satisfies_it(self):
        root = self._root("error", access='no_access("только подпись"),')
        self.assertEqual(self._lines(root)[0], [])
        root = self._root("error", access='grant("worker", "core.item", "r", scope="company"),')
        self.assertEqual(self._lines(root)[0], [])

    def test_what_is_done_cancelled_superseded_or_not_a_decision_is_exempt(self):
        for kw in (dict(impl="implemented"), dict(impl="obsolete"), dict(status="cancelled")):
            self.assertEqual(self._lines(self._root("error", **kw))[0], [], kw)
        for impl in ("planned", "in_progress", ""):
            self.assertEqual(len(self._lines(self._root("error", impl=impl))[0]), 1, impl)
        root = self._root("error")
        put_doc(root, "mini_core", "0002", access='no_access("x"),', supersedes='ref("mini_core", "rfc", "0001")')
        self.assertEqual(self._lines(root)[0], [])                     # 0001 is superseded
        root = self._root("error", access='no_access("x"),', impl="implemented")
        write(root / CORE / "__rfc__.py", doc_source("mini_core"))        # the module contract is not a decision
        self.assertEqual(self._lines(root)[0], [])
        root = self._root("error")
        write(root / CORE / "plan" / "0003.py", doc_source("mini_core", kind="plan"))
        self.assertEqual(len(self._lines(root)[0]), 2)                 # plans too


class DataClassTest(unittest.TestCase):
    def _root(self, data, access=GOOD, models=NOTE_WITH_FIELDS):
        root = mini_project()
        write(root / CORE / "tests" / "test_mini.py", TEST_FILE)
        write(root / CORE / "models" / "item.py", models)
        write(root / CORE / "security" / "data.py", "from pydacc.spec import data_class\n\nDATA = (" + data + ")\n")
        ready(root)
        put_doc(root, "mini_core", "0001", access)
        return root

    PDN = 'data_class("core.note", "pdn", fields=("owner", "passport")),'

    def test_a_role_that_reads_a_model_with_a_class_of_data_needs_a_sees(self):
        hard, soft = check(self._root(self.PDN))
        self.assertEqual(len(hard), 1, hard)       # boss includes worker: reported once, for worker
        self.assertIn("addons/base/mini_core/security/roles.py: WIDEN role worker, model core.note: reads core.note, "
                      "which has pdn data (owner, passport), but no live sees() gives the role that class", hard[0])
        self.assertEqual(soft, [])

    def test_a_sees_of_the_class_closes_it_for_the_role_and_for_those_that_include_it(self):
        root = self._root(self.PDN, GOOD + 'sees("worker", "core.note", ("general", "pdn")),')
        self.assertEqual(check(root), ([], []))
        root = self._root(self.PDN, GOOD + 'sees("worker", "core.note", ("general",)), sees("boss", "core.note", ("pdn",)),')
        hard, _ = check(root)
        self.assertEqual(len(hard), 1, hard)
        self.assertIn("WIDEN role worker", hard[0])      # boss has the class, worker does not

    def test_a_role_that_cannot_read_the_model_reads_none_of_its_classes(self):
        root = self._root(self.PDN, GOOD + 'sees("worker", "core.note", ("general", "pdn")),')
        write(root / "addons/base/mini_hr/models/person.py",
              "from odoo import fields, models\n\n\nclass Person(models.Model):\n    _name = 'hr.person'\n    salary = fields.Float()\n")
        write(root / CORE / "security" / "data.py", "from pydacc.spec import data_class\n\nDATA = (" + self.PDN
              + 'data_class("hr.person", "pay", fields=("salary",)),)\n')
        hard, _ = check(root)
        self.assertEqual(len(hard), 1, hard)          # boss reads hr.person; worker has no access to it at all
        self.assertIn("WIDEN role boss, model hr.person: reads hr.person, which has pay data (salary)", hard[0])

    def test_a_model_without_a_contract_is_not_checked(self):
        root = self._root(self.PDN, 'grant("boss", "hr.person", "cru", scope="all"),')
        self.assertEqual(check(root), ([], []))

    def test_sees_without_read_or_without_fields_of_the_class(self):
        root = self._root(self.PDN, GOOD + 'sees("worker", "core.note", ("general", "pdn")), sees("worker", "core.item", ("pay",)),')
        hard, soft = check(root)
        self.assertEqual(hard, [])
        self.assertEqual(len(soft), 1, soft)
        self.assertIn("sees(worker, core.item): no field of core.item is declared 'pay' (security/data.py)", soft[0])
        root = self._root(self.PDN, GOOD.replace('grant("worker", "core.note", "r", scope="own"),', "")
                          + 'sees("boss", "hr.person", ("general",)), sees("worker", "hr.person", ("general",)),'
                            'sees("worker", "core.note", ("general", "pdn")),')
        _, soft = check(root)
        self.assertTrue(any("not implemented: sees(worker, hr.person): the code gives the role no read access" in w
                            for w in soft), soft)

    def test_declaration_problems(self):
        cases = (
            ('data_class("core.note", "bank", fields=("owner",)),', "unknown class"),
            ('data_class("no.model", "pdn", fields=("owner",)),', "unknown model 'no.model'"),
            ('data_class("core.note", "pdn", fields=("nope",)),', "field 'nope' is not declared on core.note"),
            (self.PDN + 'data_class("core.note", "pay", fields=("passport",)),', "field 'passport' is already of class 'pdn'"),
        )
        for data, why in cases:
            hard, _ = check(self._root(data))
            self.assertTrue(any(why in h and "mini_core/security/data.py" in h for h in hard), (data, hard))

    def test_the_same_field_twice_in_one_class_across_modules_is_fine(self):
        root = self._root(self.PDN + 'data_class("core.note", "pdn", fields=("owner",)),')
        self.assertFalse(any("already of class" in h for h in check(root)[0]))

    def test_a_platform_model_the_project_extends_cannot_be_verified(self):
        root = self._root('data_class("res.partner", "pdn", fields=("email", "nope")),')
        write(root / CORE / "models" / "ext.py",
              "from odoo import models\n\n\nclass Partner(models.Model):\n    _inherit = 'res.partner'\n")
        hard, soft = check(root)
        self.assertFalse(any("security/data.py" in h for h in hard), hard)
        self.assertTrue(any("field 'nope' is not declared on res.partner" in w for w in soft), soft)

    def test_a_parent_from_outside_the_project_makes_a_missing_field_a_warning(self):
        models = NOTE_WITH_FIELDS.replace('_name = "core.note"\n', '_name = "core.note"\n    _inherit = ["mail.thread"]\n')
        root = self._root('data_class("core.note", "pdn", fields=("message_ids",)),', models=models,
                          access=GOOD + 'sees("worker", "core.note", ("general", "pdn")),')
        hard, soft = check(root)
        self.assertFalse(any("message_ids" in h for h in hard), hard)
        self.assertTrue(any("field 'message_ids' is not declared on core.note in the project's code" in w for w in soft), soft)

    def test_fields_of_a_project_parent_and_of_an_extension_are_the_models(self):
        models = NOTE_WITH_FIELDS + '''

class Base(models.AbstractModel):
    _name = "core.base"
    created_by = fields.Char()


class Child(models.Model):
    _name = "core.child"
    _inherit = ["core.base"]
'''
        root = self._root('data_class("core.child", "pay", fields=("created_by",)),', models=models)
        write(root / CORE / "models" / "ext.py",
              "from odoo import fields, models\n\n\nclass Note(models.Model):\n    _inherit = 'core.note'\n    extra = fields.Char()\n")
        write(root / CORE / "security" / "data.py", "from pydacc.spec import data_class\n\nDATA = ("
              'data_class("core.child", "pay", fields=("created_by", "id")), data_class("core.note", "pdn", fields=("extra",)),)\n')
        self.assertFalse([h for h in check(root)[0] if "security/data.py" in h])

    def test_a_broken_or_foreign_file_is_reported(self):
        root = self._root(self.PDN)
        write(root / CORE / "security" / "data.py", "X = 1\n")
        self.assertTrue(any("security/data.py: defines no DATA" in h for h in check(root)[0]))
        write(root / CORE / "security" / "data.py", "DATA = ('core.note',)\n")
        self.assertTrue(any("DATA must contain data_class(" in h for h in check(root)[0]))
        write(root / CORE / "security" / "data.py", "DATA = (data_class(),)\n")
        self.assertTrue(any("security/data.py: name 'data_class' is not defined" in h for h in check(root)[0]))

    def test_data_classes_of_the_project_vocabulary(self):
        root = self._root('data_class("core.note", "bank", fields=("owner",)),',
                          GOOD + 'sees("worker", "core.note", ("general", "bank")),')
        self.assertTrue(any("unknown class" in h for h in check(root)[0]))          # «bank» is not in the default vocabulary
        write(root / "pydacc.toml", TOML + 'data_classes = ["general", "bank"]\n')
        ready(root)
        self.assertEqual(check(root), ([], []))


# --------------------------------------------------------------------------
# Queries


class QueryTest(unittest.TestCase):
    def setUp(self):
        self.root = project(GOOD + 'sees("worker", "core.note", ("general",), note="no pdn here"),'
                            + 'grant("boss", "core.note", "action:approve", test="mini_core.tests.test_mini.MiniCase.test_approve"),')
        put_doc(self.root, "mini_hr", "0001", 'grant("boss", "hr.person", "d", scope="all", when="архив", '
                                              'test="mini_core.tests.test_mini.MiniCase.test_return"),', status="accepted")
        put_doc(self.root, "mini_hr", "0002", "", status="draft")      # no access: not listed across documents

    def test_access_of_one_decision(self):
        (b,) = run_query(self.root, module="mini_core", kind="rfc", ident="0001", part="access")
        self.assertEqual(b["key"], "mini_core::rfc/0001")
        self.assertEqual((b["path"], b["status"], b["effective_status"]), ("addons/base/mini_core/rfc/0001.py", "draft", "draft"))
        self.assertEqual(len(b["grants"]), 6)
        self.assertEqual(b["grants"][-1]["actions"], ["approve"])
        self.assertEqual(b["sees"], [{"role": "worker", "model": "core.note", "data": ["general"], "note": "no pdn here"}])
        self.assertIsNone(b["no_access"])

    def test_across_documents_only_those_with_an_access_section_are_listed(self):
        keys = [b["key"] for b in run_query(self.root, part="access")]
        self.assertEqual(keys, ["mini_core::rfc/0001", "mini_hr::rfc/0001"])
        (b,) = run_query(self.root, module="mini_hr", ident="0002", part="access")      # asked for by name: said empty
        self.assertEqual((b["grants"], b["sees"], b["no_access"]), ([], [], None))

    def test_nothing_to_list_is_an_error(self):
        with self.assertRaises(QueryError) as ctx:
            run_query(project(""), part="access")                      # a document, but without a «Доступ»
        self.assertIn("no docs with an «Доступ» section", str(ctx.exception))
        with self.assertRaises(QueryError):
            run_query(project(access=None), part="access")
        with self.assertRaises(QueryError):
            run_query(self.root, kind="story", part="access")

    def test_no_access_statement(self):
        put_doc(self.root, "mini_hr", "0002", 'no_access("только подпись"),')
        (b,) = run_query(self.root, module="mini_hr", ident="0002", part="access")
        self.assertEqual(b["no_access"], "только подпись")
        self.assertIn("mini_hr::rfc/0002 [draft] · no access change: только подпись", render_text([b], "access"))

    def test_text_and_xml(self):
        payload = run_query(self.root, module="mini_core", kind="rfc", ident="0001", part="access")
        text = render_text(payload, "access")
        self.assertIn("mini_core::rfc/0001 [draft] · 6 grants · 1 sees · addons/base/mini_core/rfc/0001.py", text)
        self.assertIn("  boss\tcore.note\taction:approve\ttest: mini_core.tests.test_mini.MiniCase.test_approve", text)
        self.assertIn("  worker\tcore.item\tr\tscope=company", text)
        self.assertIn("  worker\tcore.note\tsees general\t— no pdn here", text)
        root = ET.fromstring(render_xml(payload, "access"))
        self.assertEqual(root.get("part"), "access")
        self.assertEqual(root.findtext("./doc/key"), "mini_core::rfc/0001")
        self.assertEqual(len(root.findall("./doc/grants/grant")), 6)

    def test_notes_are_shown(self):
        put_doc(self.root, "mini_hr", "0002", 'grant("boss", "hr.person", "r", scope="all", note="для отчёта"),')
        (b,) = run_query(self.root, module="mini_hr", ident="0002", part="access")
        self.assertIn("boss\thr.person\tr\tscope=all\t— для отчёта", render_text([b], "access"))

    def test_a_superseded_decision_shows_its_status(self):
        put_doc(self.root, "mini_core", "0002", GOOD, supersedes='ref("mini_core", "rfc", "0001")')
        (b,) = run_query(self.root, module="mini_core", ident="0001", part="access")
        self.assertEqual((b["status"], b["effective_status"]), ("draft", "superseded"))
        self.assertIn("[draft→superseded]", render_text([b], "access"))

    def test_contract_of_a_role(self):
        (b,) = run_query(self.root, kind="role", ident="boss", part="contract")
        self.assertEqual((b["type"], b["part"], b["key"], b["includes"]), ("role", "contract", "mini_core::role/boss", ["worker"]))
        models = sorted({(g["role"], g["model"], g["doc"], g["status"]) for g in b["grants"]})
        self.assertIn(("worker", "core.item", "mini_core::rfc/0001", "draft"), models)       # through includes
        self.assertIn(("boss", "hr.person", "mini_hr::rfc/0001", "accepted"), models)
        self.assertEqual([s["role"] for s in b["sees"]], ["worker"])
        (w,) = run_query(self.root, kind="role", ident="worker", part="contract")
        self.assertEqual(w["includes"], [])
        self.assertEqual({g["role"] for g in w["grants"]}, {"worker"})

    def test_the_contract_part_alone_implies_the_kind_and_a_model_narrows_it(self):
        blocks = run_query(self.root, ident="boss", part="contract", model="hr.person")
        (b,) = blocks
        self.assertEqual({(g["model"], g["ops"]) for g in b["grants"]}, {("hr.person", "cru"), ("hr.person", "d")})
        self.assertEqual(b["sees"], [])
        # a role nobody wrote anything for: an empty contract, not an error
        put = run_query(project(access=None), kind="role", part="contract")
        self.assertEqual([(b["ident"], b["grants"], b["sees"]) for b in put], [("boss", [], []), ("worker", [], [])])

    def test_the_contract_text(self):
        text = render_text(run_query(self.root, kind="role", ident="boss", part="contract", model="hr.person"), "contract")
        self.assertEqual(
            text.splitlines(),
            ["mini_core::role/boss · contract: 2 grants · 0 sees · includes worker",
             "  boss\thr.person\tcru\tscope=all\t[mini_core::rfc/0001]",
             "  boss\thr.person\td\tscope=all\twhen: архив\ttest: mini_core.tests.test_mini.MiniCase.test_return\t[mini_hr::rfc/0001]"],
        )
        self.assertIn("worker\tcore.note\tsees general", render_text(run_query(self.root, kind="role", ident="worker", part="contract"), "contract"))

    def test_contract_only_for_roles_and_access_only_for_documents(self):
        with self.assertRaises(QueryError):
            run_query(self.root, kind="rfc", part="contract")
        with self.assertRaises(QueryError):
            run_query(self.root, kind="role", part="access")

    def test_the_contract_does_not_need_sound_access_data_but_a_sound_registry(self):
        csv = self.root / CORE / "security" / "ir.access.csv"
        write(csv, csv.read_text() + "bad,bad,core.item,group_nope,r,\n")                  # access data broken
        self.assertEqual(len(run_query(self.root, kind="role", part="contract")), 2)
        with self.assertRaises(QueryError):
            run_query(self.root, kind="role", part="matrix")
        write(self.root / "addons/base/mini_hr/security/roles.py", "ROLES = (role('x'),)\n")      # registry broken
        with self.assertRaises(QueryError) as ctx:
            run_query(self.root, kind="role", part="contract")
        self.assertIn("roles registry has", str(ctx.exception))

    def test_snapshot_and_cache_paths(self):
        snap, cache = DocsSnapshot(self.root), RoleCache(self.root)
        (b,) = run_query(self.root, kind="role", ident="worker", part="contract", snapshot=snap, role_cache=cache)
        self.assertEqual(b["ident"], "worker")
        put_doc(self.root, "mini_core", "0001", 'grant("worker", "core.item", "r", scope="company"),')
        (b,) = run_query(self.root, kind="role", ident="worker", part="contract", snapshot=snap, role_cache=cache)
        self.assertEqual(len(b["grants"]), 1)           # the snapshot saw the change
        self.assertEqual(len(run_query(self.root, part="access", snapshot=snap)), 2)

    def test_cli(self):
        code, out, err = _cli(self.root, "docs", "query", "--module", "mini_core", "--ident", "0001", "--part", "access")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("worker\tcore.item\tr\tscope=company", out)
        code, out, _ = _cli(self.root, "docs", "query", "--kind", "role", "--ident", "worker", "--part", "contract", "--format", "json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)[0]["ident"], "worker")
        code, _, err = _cli(self.root, "docs", "query", "--module", "mini_hr", "--part", "access", "--kind", "plan")
        self.assertEqual(code, 2)
        self.assertIn("no docs match", err)
        code, out, _ = _cli(self.root, "docs", "render", "--module", "mini_core", "--kind", "rfc", "--ident", "0001")
        self.assertEqual(code, 0)
        self.assertIn("## Доступ", out)
        self.assertIn("- `worker` · `core.item` · r · область: company", out)

    def test_loaded_docs_carry_the_access(self):
        docs, _, problems = loaded_docs(self.root)
        self.assertEqual(problems, [])
        doc = docs[("mini_core", "rfc", "0001")][1]
        self.assertIsInstance(doc, Doc)
        self.assertEqual(len(doc.access), 7)


class CliTest(unittest.TestCase):
    def test_docs_check_fails_on_widen_and_only_warns_on_a_grant_not_honoured(self):
        root = project(GOOD.replace('"hr.person", "cru"', '"hr.person", "cr"') + 'grant("worker", "core.item", "d", scope="company"),')
        code, out, err = _cli(root, "docs", "check")
        self.assertEqual(code, 1)
        self.assertIn("WIDEN role boss, model hr.person: u: no live grant gives it", err)
        self.assertIn("warning: addons/base/mini_core/rfc/0001.py: not implemented: grant(worker, core.item, d)", err)
        code, out, err = _cli(project(GOOD + 'grant("worker", "core.item", "d", scope="company"),'), "docs", "check")
        self.assertEqual(code, 0)
        self.assertIn("not implemented: grant(worker, core.item, d)", err)

    def test_docs_list_names_the_data_files(self):
        root = project()
        write(root / CORE / "security" / "data.py", "from pydacc.spec import data_class\n\nDATA = ()\n")
        code, out, _ = _cli(root, "docs", "list")
        self.assertIn("addons/base/mini_core/security/data.py\tdata\tbase\tmini_core", out)


if __name__ == "__main__":
    unittest.main()
