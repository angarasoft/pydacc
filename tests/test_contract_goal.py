"""The «Доступ» of a PLANNED decision is the goal, not the contract.

Every transition of ``implementation`` (PLANNED → IN_PROGRESS → IMPLEMENTED, and unset)
against the two things the code is held to: the tests a grant names, and the access
the files compute. PLANNED: a warning for a test not written yet, the differences from
the code are the *target* (information); IN_PROGRESS / IMPLEMENTED: errors, as for
any contract.
"""

import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from pydacc.config import load_roles_config
from pydacc.contract import contract_report, is_goal, tests_may_wait
from pydacc.query import QueryError, render_text, render_xml, run_query
from pydacc.roles import RoleCache, load_role_model
from pydacc.snapshot import DocsSnapshot
from pydacc.spec import Implementation, rfc

from tests.roles_fixture import mini_project, module, write
from tests.test_contract import CORE, GOOD, NOTE_WITH_FIELDS, TEST_FILE, _cli, check, project, put_doc, ready

MISSING = "mini_core.tests.test_mini.MiniCase.test_not_written"
WITH_MISSING_TEST = GOOD + f'grant("boss", "core.note", "action:approve", test="{MISSING}"),'
NARROW = GOOD.replace('"hr.person", "cru"', '"hr.person", "cr"')           # the code gives boss «u» on hr.person too
LACKS = GOOD + 'grant("worker", "core.item", "d", scope="company"),'        # the code gives the role no «d»

NOT_IMPLEMENTED_D = "not implemented: grant(worker, core.item, d): d: the code gives the role no such access"
WIDER_PERSON = "code is wider than the goal: role boss, model hr.person: u: no grant of a PLANNED decision gives it"


def report(root):
    return contract_report(root, load_roles_config(root), load_role_model(root))


def target_of(root, ident="0001", mod="mini_core"):
    found = [t for t in report(root).target if t.key == (mod, "rfc", ident)]
    return list(found[0].lines) if found else None


# --------------------------------------------------------------------------
# What a decision is


class DefinitionTest(unittest.TestCase):
    def doc(self, status, impl):
        return rfc("m", "T", status, implementation=impl)

    def test_only_an_explicit_planned_is_a_goal(self):
        self.assertTrue(is_goal(self.doc("draft", "planned")))
        self.assertTrue(is_goal(self.doc("accepted", Implementation.PLANNED)))
        for impl in ("in_progress", "implemented", "obsolete", None):
            self.assertFalse(is_goal(self.doc("draft", impl)), impl)       # unset: checked strictly, as before

    def test_a_test_may_wait_for_a_planned_decision_or_a_draft_whose_code_is_not_under_way(self):
        waits = {
            ("draft", "planned"): True, ("accepted", "planned"): True, ("draft", None): True,
            ("draft", "obsolete"): True,
            ("draft", "in_progress"): False, ("draft", "implemented"): False,
            ("accepted", "in_progress"): False, ("accepted", "implemented"): False,
            ("accepted", None): False, ("accepted", "obsolete"): False,
        }
        for (status, impl), expected in waits.items():
            self.assertIs(tests_may_wait(self.doc(status, impl)), expected, (status, impl))


# --------------------------------------------------------------------------
# The tests a grant names


class TestLinkTest(unittest.TestCase):
    def one(self, status, impl, access=WITH_MISSING_TEST):
        hard, soft = check(project(access, status=status, impl=impl))
        return hard, [w for w in soft if "test not written yet" in w], soft

    def test_a_test_not_written_is_a_warning_for_a_planned_decision_and_for_a_draft(self):
        for status, impl in (("draft", "planned"), ("accepted", "planned"), ("draft", ""), ("draft", "obsolete")):
            hard, waiting, soft = self.one(status, impl)
            self.assertEqual(hard, [], (status, impl))
            self.assertEqual(len(waiting), 1, (status, impl, soft))
            self.assertIn(f"grant(boss, core.note, action:approve): test not written yet: {MISSING!r}: "
                          "no method 'MiniCase.test_not_written' in addons/base/mini_core/tests/test_mini.py",
                          waiting[0])

    def test_a_test_not_written_is_an_error_once_the_code_is_under_way_or_the_decision_is_accepted(self):
        for status, impl in (("draft", "in_progress"), ("draft", "implemented"), ("accepted", "in_progress"),
                             ("accepted", "implemented"), ("accepted", "")):
            hard, waiting, _ = self.one(status, impl)
            self.assertEqual(waiting, [], (status, impl))
            self.assertEqual(len(hard), 1, (status, impl, hard))
            self.assertIn(f"test {MISSING!r}: no method 'MiniCase.test_not_written'", hard[0])

    def test_every_way_a_test_can_be_missing_waits(self):
        for test, why in (
            ("mini_core.tests.test_nope.MiniCase.test_x", "no file addons/base/mini_core/tests/test_nope.py"),
            ("mini_core.tests.test_mini.Nope.test_x", "no class 'Nope'"),
            ("no_module.tests.test_mini.MiniCase.test_x", "no module 'no_module'"),
        ):
            hard, waiting, _ = self.one("draft", "planned", GOOD + f'grant("boss", "core.note", "action:approve", test="{test}"),')
            self.assertEqual(hard, [], test)
            self.assertIn(f"test not written yet: {test!r}: {why}", waiting[0])

    def test_a_test_that_exists_is_silent_for_a_planned_decision(self):
        test = "mini_core.tests.test_mini.MiniCase.test_approve"
        hard, soft = check(project(GOOD + f'grant("boss", "core.note", "action:approve", test="{test}"),', impl="planned"))
        self.assertEqual((hard, soft), ([], []))

    def test_a_malformed_id_and_a_broken_file_are_errors_whatever_the_decision(self):
        hard, waiting, _ = self.one("draft", "planned", GOOD + 'grant("boss", "core.note", "action:approve", test="mini_core.test_mini"),')
        self.assertEqual(waiting, [])
        self.assertEqual(len(hard), 1, hard)
        self.assertIn("malformed test id", hard[0])
        root = project(GOOD + 'grant("boss", "core.note", "action:approve", test="mini_core.tests.test_bad.BadCase.test_x"),',
                       impl="planned")
        write(root / CORE / "tests" / "test_bad.py", "def (:\n")
        hard, soft = check(root)
        self.assertEqual(len(hard), 1, hard)
        self.assertIn("cannot parse", hard[0])
        self.assertFalse(any("test not written yet" in w for w in soft), soft)

    def test_a_grant_with_an_action_or_when_must_still_name_its_test(self):
        for impl in ("planned", ""):
            hard, _ = check(project(GOOD + 'grant("worker", "core.note", "action:approve"),', impl=impl))
            self.assertEqual(len(hard), 1, (impl, hard))
            self.assertIn("needs a test — a grant with an action", hard[0])


# --------------------------------------------------------------------------
# The access the code computes


class ContractAgainstGoalTest(unittest.TestCase):
    def test_a_code_wider_than_a_planned_decision_is_not_an_error_but_target(self):
        root = project(NARROW, impl="planned")
        self.assertEqual(check(root), ([], []))
        self.assertEqual(target_of(root), [WIDER_PERSON])

    def test_the_same_document_is_an_error_once_it_is_in_progress_implemented_or_does_not_say(self):
        for impl in ("in_progress", "implemented", ""):
            hard, _ = check(project(NARROW, impl=impl))
            self.assertEqual(len(hard), 1, (impl, hard))
            self.assertIn("WIDEN role boss, model hr.person: u: no live grant gives it", hard[0])
            self.assertEqual(target_of(project(NARROW, impl=impl)), None)       # no goal: no target

    def test_what_the_code_does_not_give_yet_is_target_not_a_warning(self):
        root = project(LACKS, impl="planned")
        self.assertEqual(check(root), ([], []))
        self.assertEqual(target_of(root), [NOT_IMPLEMENTED_D])
        for impl in ("in_progress", "implemented", ""):
            hard, soft = check(project(LACKS, impl=impl))
            self.assertEqual(hard, [], impl)
            self.assertEqual(len(soft), 1, (impl, soft))
            self.assertIn("addons/base/mini_core/rfc/0001.py: " + NOT_IMPLEMENTED_D, soft[0])

    def test_a_planned_decision_does_not_put_a_model_under_contract(self):
        access = 'grant("worker", "core.item", "r", scope="company"),'
        self.assertEqual(check(project(access, impl="planned")), ([], []))
        hard, _ = check(project(access, impl="in_progress"))
        self.assertIn("WIDEN role boss, model core.item: cud: no live grant gives it", hard[0])
        # the target names what is still wider: boss reads and writes the item where the goal gives it nothing
        self.assertEqual(target_of(project(access, impl="planned")),
                         ["code is wider than the goal: role boss, model core.item: cud: no grant of a PLANNED "
                          "decision gives it"])

    def test_a_model_of_a_contract_and_of_a_planned_decision_is_compared_with_the_contract(self):
        root = project(GOOD, impl="in_progress")
        # the goal narrows core.note for boss to own and asks for «d» on core.item for worker
        put_doc(root, "mini_core", "0002", 'grant("boss", "core.note", "r", scope="own"),\n'
                                           'grant("worker", "core.item", "d", scope="company"),', impl="planned")
        self.assertEqual(check(root), ([], []))                    # the code matches 0001; 0002 is a goal
        self.assertEqual(target_of(root, "0002"), [NOT_IMPLEMENTED_D])      # the narrowing of a contracted model: not said
        self.assertIsNone(target_of(root, "0001"))
        put_doc(root, "mini_core", "0001", NARROW, impl="in_progress")
        hard, _ = check(root)
        self.assertEqual(len(hard), 1, hard)                       # the contract alone decides the error
        self.assertIn("WIDEN role boss, model hr.person: u", hard[0])

    def test_a_model_only_the_planned_decision_names_is_compared_with_the_goal(self):
        root = project(GOOD.replace('grant("boss", "hr.person", "cru", scope="all"),', ""), impl="in_progress")
        put_doc(root, "mini_hr", "0001", 'grant("boss", "hr.person", "r", scope="all"),', impl="planned")
        self.assertEqual(check(root), ([], []))
        self.assertEqual(target_of(root, "0001", "mini_hr"),
                         ["code is wider than the goal: role boss, model hr.person: cu: no grant of a PLANNED decision "
                          "gives it"])

    def test_the_planned_scope_narrower_than_the_code_is_target(self):
        # the goal wants boss to see core.note's records of one owner only; the code gives all
        root = project(GOOD.replace('"core.note", "cru", scope="all"', '"core.note", "cru", scope="own"'), impl="planned")
        self.assertEqual(check(root), ([], []))
        self.assertEqual(target_of(root), ["code is wider than the goal: role boss, model core.note: cru: "
                                           "reaches all where the contract gives own"])

    def test_an_included_roles_difference_is_said_once_for_that_role(self):
        root = project(GOOD.replace('grant("worker", "core.note", "r", scope="own"),', ""), impl="planned")
        self.assertEqual(target_of(root), ["code is wider than the goal: role worker, model core.note: r: "
                                           "no grant of a PLANNED decision gives it"])

    def test_every_planned_decision_with_entries_has_a_target_that_may_be_empty(self):
        root = project(LACKS, impl="planned")
        put_doc(root, "mini_hr", "0001", 'grant("boss", "hr.person", "cru", scope="all"),', impl="planned")
        put_doc(root, "mini_hr", "0002", 'no_access("только подпись"),', impl="planned")
        put_doc(root, "mini_hr", "0003", "", impl="planned")
        self.assertEqual([(t.key, bool(t.lines)) for t in report(root).target],
                         [(("mini_core", "rfc", "0001"), True), (("mini_hr", "rfc", "0001"), False)])
        self.assertEqual(report(root).target[0].rel, "addons/base/mini_core/rfc/0001.py")

    def test_a_superseded_or_cancelled_planned_decision_has_no_target(self):
        root = project(LACKS, impl="planned")
        put_doc(root, "mini_core", "0002", GOOD, impl="planned", supersedes='ref("mini_core", "rfc", "0001")')
        self.assertEqual([t.key for t in report(root).target], [("mini_core", "rfc", "0002")])
        self.assertEqual(target_of(project(LACKS, impl="planned", status="cancelled")), None)

    def test_an_unknown_role_is_still_an_error_and_a_model_not_there_yet_is_target(self):
        root = project(GOOD + 'grant("boss", "hr.new", "r", scope="all"),\ngrant("bos", "core.note", "r", scope="all"),'
                              '\nsees("worker", "hr.new", ("general",)),', impl="planned")
        hard, soft = check(root)
        self.assertEqual(len(hard), 1, hard)
        self.assertIn("unknown role 'bos' (did you mean boss?)", hard[0])
        self.assertEqual(soft, [])
        self.assertEqual(target_of(root), ["model 'hr.new' is not in the project's code or access rows yet"])   # once

    def test_a_model_not_there_yet_is_a_warning_for_a_decision_that_is_not_planned_and_an_error_when_implemented(self):
        access = GOOD + 'grant("boss", "hr.new", "r", scope="all"),'
        for impl in ("in_progress", ""):
            hard, soft = check(project(access, impl=impl))
            self.assertEqual(hard, [], impl)
            self.assertEqual(len(soft), 1, (impl, soft))
            self.assertIn("model 'hr.new' is not in the project's code or access rows (not implemented yet?)", soft[0])
            self.assertIsNone(target_of(project(access, impl=impl)))
        hard, _ = check(project(access, impl="implemented"))
        self.assertTrue(any("although the document is IMPLEMENTED" in h for h in hard), hard)

    def test_the_target_of_a_missing_model_comes_before_the_rest(self):
        root = project(LACKS + 'grant("boss", "hr.new", "r", scope="all"),', impl="planned")
        self.assertEqual(target_of(root), ["model 'hr.new' is not in the project's code or access rows yet",
                                           NOT_IMPLEMENTED_D])

    def test_a_domain_the_builder_cannot_read_is_target_not_an_error_for_a_planned_decision(self):
        root = mini_project()
        write(root / CORE / "tests" / "test_mini.py", TEST_FILE)
        csv = root / CORE / "security" / "ir.access.csv"
        write(csv, csv.read_text() + "a_odd,odd,core.note,group_worker,r,\"[('record_id', 'weird', 'read')]\"\n")
        ready(root)
        put_doc(root, "mini_core", "0001", GOOD, impl="planned")
        self.assertEqual(check(root), ([], []))
        (line,) = target_of(root)
        self.assertIn("cannot compare with the goal: role worker, model core.note: r: the access domain cannot be "
                      "classified (('record_id', 'weird', 'read'))", line)
        put_doc(root, "mini_core", "0001", GOOD, impl="in_progress")
        self.assertTrue(any("cannot be classified" in h for h in check(root)[0]))

    def test_a_broken_access_data_says_nothing_of_the_target(self):
        root = project(NARROW, impl="planned")
        csv = root / CORE / "security" / "ir.access.csv"
        write(csv, csv.read_text() + "bad,bad,core.item,group_nope,r,\n")
        self.assertEqual(report(root).target, [])


class DataClassGoalTest(unittest.TestCase):
    PDN = 'data_class("core.note", "pdn", fields=("owner", "passport")),'

    def root(self, access, impl):
        root = mini_project()
        write(root / CORE / "tests" / "test_mini.py", TEST_FILE)
        write(root / CORE / "models" / "item.py", NOTE_WITH_FIELDS)
        write(root / CORE / "security" / "data.py", "from pydacc.spec import data_class\n\nDATA = (" + self.PDN + ")\n")
        ready(root)
        put_doc(root, "mini_core", "0001", access, impl=impl)
        return root

    def test_a_class_of_data_no_sees_gives_is_target_for_a_planned_decision_and_an_error_otherwise(self):
        root = self.root(GOOD, "planned")
        self.assertEqual(check(root), ([], []))
        self.assertEqual(target_of(root), ["code is wider than the goal: role worker, model core.note: reads core.note, "
                                           "which has pdn data (owner, passport), but no sees() gives the role that class"])
        hard, _ = check(self.root(GOOD, "in_progress"))
        self.assertEqual(len(hard), 1, hard)
        self.assertIn("WIDEN role worker, model core.note: reads core.note", hard[0])

    def test_a_sees_the_code_does_not_honour_is_target_for_a_planned_decision(self):
        access = GOOD + 'sees("worker", "core.note", ("general", "pdn")), sees("worker", "core.item", ("pay",)),'
        root = self.root(access, "planned")
        self.assertEqual(check(root), ([], []))
        self.assertEqual(target_of(root), ["sees(worker, core.item): no field of core.item is declared 'pay' (security/data.py)"])
        _, soft = check(self.root(access, "in_progress"))
        self.assertEqual(len(soft), 1, soft)


# --------------------------------------------------------------------------
# Queries


class GoalQueryTest(unittest.TestCase):
    def setUp(self):
        self.root = project(LACKS + 'grant("boss", "core.note", "action:approve", test="mini_core.tests.test_mini.MiniCase.test_approve"),',
                            impl="planned")

    def one(self, root=None, **kw):
        (b,) = run_query(root or self.root, module="mini_core", kind="rfc", ident="0001", part="access", **kw)
        return b

    def test_a_planned_decision_carries_its_target(self):
        b = self.one()
        self.assertEqual((b["implementation"], b["goal"]), ("planned", True))
        self.assertEqual(b["target"], [NOT_IMPLEMENTED_D])

    def test_a_decision_under_way_carries_none(self):
        b = self.one(project(LACKS, impl="in_progress"))
        self.assertEqual((b["implementation"], b["goal"]), ("in_progress", False))
        self.assertNotIn("target", b)
        b = self.one(project(LACKS))
        self.assertEqual((b["implementation"], b["goal"]), (None, False))
        self.assertNotIn("target", b)

    def test_a_planned_decision_the_code_already_matches_has_an_empty_target(self):
        b = self.one(project(GOOD, impl="planned"))
        self.assertEqual(b["target"], [])
        self.assertIn("the code already gives what the document designs", render_text([b], "access"))

    def test_a_superseded_or_access_less_planned_decision_is_no_goal(self):
        root = project(LACKS, impl="planned")
        put_doc(root, "mini_core", "0002", GOOD, impl="planned", supersedes='ref("mini_core", "rfc", "0001")')
        self.assertFalse(self.one(root)["goal"])
        put_doc(root, "mini_hr", "0001", 'no_access("только подпись"),', impl="planned")
        (b,) = run_query(root, module="mini_hr", ident="0001", part="access")
        self.assertFalse(b["goal"])
        self.assertNotIn("target", b)

    def test_text(self):
        text = render_text([self.one()], "access")
        self.assertEqual(text.splitlines()[-2:], ["  target — what will change (PLANNED: the goal, not a check):",
                                                    "    " + NOT_IMPLEMENTED_D])

    def test_json_and_xml(self):
        payload = run_query(self.root, module="mini_core", kind="rfc", ident="0001", part="access")
        self.assertEqual(json.loads(json.dumps(payload))[0]["target"], [NOT_IMPLEMENTED_D])
        self.assertEqual(ET.fromstring(render_xml(payload, "access")).findtext("./doc/target/item"), NOT_IMPLEMENTED_D)

    def test_across_documents_only_the_planned_ones_carry_a_target(self):
        put_doc(self.root, "mini_hr", "0001", 'grant("boss", "hr.person", "cru", scope="all"),', impl="in_progress")
        blocks = {b["key"]: b for b in run_query(self.root, part="access")}
        self.assertEqual(sorted(blocks), ["mini_core::rfc/0001", "mini_hr::rfc/0001"])
        self.assertEqual(blocks["mini_core::rfc/0001"]["target"], [NOT_IMPLEMENTED_D])
        self.assertNotIn("target", blocks["mini_hr::rfc/0001"])

    def test_the_target_is_null_when_it_cannot_be_computed(self):
        # no roles registry
        root = Path(tempfile.mkdtemp())
        module(root, "base", "m", ["base"], [])
        put_doc(root, "m", "0001", 'grant("a", "m.x", "r", scope="own"),', impl="planned")
        (b,) = run_query(root, module="m", ident="0001", part="access")
        self.assertTrue(b["goal"])
        self.assertIsNone(b["target"])
        self.assertNotIn("target", render_text([b], "access"))
        # access data broken
        csv = self.root / CORE / "security" / "ir.access.csv"
        write(csv, csv.read_text() + "bad,bad,core.item,group_nope,r,\n")
        self.assertIsNone(self.one()["target"])

    def test_snapshot_and_cache_paths(self):
        snap, cache = DocsSnapshot(self.root), RoleCache(self.root)
        self.assertEqual(self.one(snapshot=snap, role_cache=cache)["target"], [NOT_IMPLEMENTED_D])
        put_doc(self.root, "mini_core", "0001", GOOD, impl="planned")
        self.assertEqual(self.one(snapshot=snap, role_cache=cache)["target"], [])       # the snapshot saw the change

    def test_the_contract_of_a_role_marks_what_comes_from_a_goal(self):
        put_doc(self.root, "mini_hr", "0001", 'grant("boss", "hr.person", "cru", scope="all"),', impl="in_progress")
        (b,) = run_query(self.root, kind="role", ident="boss", part="contract", model="hr.person")
        self.assertEqual([(g["doc"], g["goal"]) for g in b["grants"]],
                         [("mini_core::rfc/0001", True), ("mini_hr::rfc/0001", False)])
        (b,) = run_query(self.root, kind="role", ident="worker", part="contract", model="core.item")
        self.assertEqual([g["goal"] for g in b["grants"]], [True, True])
        self.assertIn("[mini_core::rfc/0001 goal]", render_text([b], "contract"))
        put_doc(self.root, "mini_core", "0001", LACKS, impl="in_progress")
        (b,) = run_query(self.root, kind="role", ident="worker", part="contract", model="core.item")
        self.assertNotIn("goal]", render_text([b], "contract"))

    def test_a_bad_query_is_still_an_error(self):
        with self.assertRaises(QueryError):
            run_query(self.root, kind="role", part="access")


# --------------------------------------------------------------------------
# The command line


class CliGoalTest(unittest.TestCase):
    def test_docs_check_passes_on_a_planned_decision_and_fails_on_the_same_one_in_progress(self):
        code, out, err = _cli(project(NARROW + 'grant("worker", "core.item", "d", scope="company"),', impl="planned"),
                              "docs", "check")
        self.assertEqual(code, 0, err)
        self.assertNotIn("WIDEN", err)
        self.assertNotIn("not implemented", err)
        code, out, err = _cli(project(NARROW, impl="in_progress"), "docs", "check")
        self.assertEqual(code, 1)
        self.assertIn("WIDEN role boss, model hr.person: u", err)

    def test_docs_access_diff_prints_the_target_after_the_diff_and_does_not_fail_on_it(self):
        root = project(NARROW + 'grant("worker", "core.item", "d", scope="company"),', impl="planned")
        code, out, err = _cli(root, "docs", "access", "--diff")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out.splitlines(), [
            "docs access --diff: no differences",
            "",
            "target (decisions PLANNED: what will change; information, not a check):",
            "addons/base/mini_core/rfc/0001.py:",
            "  " + NOT_IMPLEMENTED_D,
            "  " + WIDER_PERSON,
        ])

    def test_the_exit_code_is_the_snapshots_alone(self):
        root = project(LACKS, impl="planned")
        snap = root / "addons/solution/mini_sol/tests/access/worker.txt"
        write(snap, snap.read_text() + "\n[menus]\nmini_core.menu_extra\n")
        code, out, _ = _cli(root, "docs", "access", "--diff")
        self.assertEqual(code, 1)
        self.assertIn("1 snapshot(s) differ", out)
        self.assertIn("target (decisions PLANNED", out)

    def test_nothing_is_printed_when_the_code_matches_the_goal(self):
        for root in (project(GOOD, impl="planned"), project(LACKS, impl="in_progress"), project(access=None)):
            code, out, _ = _cli(root, "docs", "access", "--diff")
            self.assertEqual(out, "docs access --diff: no differences\n")

    def test_docs_query_cli_shows_the_target(self):
        root = project(LACKS, impl="planned")
        code, out, err = _cli(root, "docs", "query", "--module", "mini_core", "--ident", "0001", "--part", "access")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("    " + NOT_IMPLEMENTED_D, out)
        code, out, _ = _cli(root, "docs", "query", "--module", "mini_core", "--ident", "0001", "--part", "access",
                            "--format", "json")
        self.assertEqual(json.loads(out)[0]["target"], [NOT_IMPLEMENTED_D])


if __name__ == "__main__":
    unittest.main()
