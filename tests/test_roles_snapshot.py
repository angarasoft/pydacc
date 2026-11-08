import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path

from pydacc.cli import main
from pydacc.roles import load_role_model, roles_check
from pydacc.roles_snapshot import (
    Change, compute, diff_text, parse_sections, read_existing, render_changes, restrictions_text, role_text,
    snapshot_dir,
)
from pydacc.snapshot import CheckSnapshot, run_check

from tests.roles_fixture import SNAPSHOTS, mini_project, write

WORKER = """role worker

[groups]
mini_core.group_worker\tbase.group_everyone base.group_no_one base.group_user

[models]
core.item\tr
core.note\tr\tr=[('owner', '=', user.id)]

[menus]
mini_core.menu_items
mini_core.menu_root
"""

BOSS = """role boss

[groups]
mini_core.group_boss\tbase.group_everyone base.group_no_one base.group_user mini_core.group_worker mini_hr.group_hr
mini_core.group_worker\tbase.group_everyone base.group_no_one base.group_user
mini_hr.group_hr\tbase.group_everyone base.group_no_one base.group_user mini_core.group_worker

[models]
core.item\tcrud
core.note\tcru
hr.person\tcru

[menus]
mini_core.menu_items
mini_core.menu_notes
mini_core.menu_root
"""

RESTRICTIONS = """restrictions (rows without a group: they apply to everyone and AND)

[restrictions]
core.item\tcrud\t[('company_id', 'in', company_ids)]
"""


def _cli(root: Path, *argv: str):
    out, err = io.StringIO(), io.StringIO()
    cwd = os.getcwd()
    os.chdir(root)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = main(list(argv))
            except SystemExit as exc:     # argparse refusals
                code = exc.code
    finally:
        os.chdir(cwd)
    return code, out.getvalue(), err.getvalue()


def _written(root: Path) -> Path:
    code, _, _ = _cli(root, "docs", "access", "--write")
    assert code == 0
    return root / SNAPSHOTS


class TextTest(unittest.TestCase):
    def test_golden_snapshots(self):
        model = load_role_model(mini_project())
        self.assertEqual(role_text(model, "worker"), WORKER)
        self.assertEqual(role_text(model, "boss"), BOSS)
        self.assertEqual(restrictions_text(model), RESTRICTIONS)

    def test_one_file_per_role_and_the_restrictions(self):
        self.assertEqual(sorted(compute(load_role_model(mini_project()))), ["_restrictions.txt", "boss.txt", "worker.txt"])

    def test_a_group_added_by_a_supplement_changes_the_snapshot(self):
        # mini_hr supplements boss with group_hr; without the supplement the snapshot has no hr.person
        root = mini_project()
        (root / "addons" / "base" / "mini_hr" / "security" / "roles.py").write_text("ROLES = ()\n")
        without = role_text(load_role_model(root), "boss")
        self.assertNotIn("\nmini_hr.group_hr\t", without)       # no line of its own (still implied by the boss group)
        self.assertIn("\nmini_hr.group_hr\t", role_text(load_role_model(mini_project()), "boss"))

    def test_the_order_of_declarations_does_not_change_the_text(self):
        root = mini_project()
        before = compute(load_role_model(root))
        sec = root / "addons" / "base" / "mini_core" / "security" / "ir.access.csv"
        lines = sec.read_text().splitlines()
        sec.write_text("\n".join([lines[0], *reversed(lines[1:])]) + "\n")
        self.assertEqual(compute(load_role_model(root)), before)

    def test_operations_sharing_a_domain_are_written_together(self):
        root = mini_project()
        csv = root / "addons" / "base" / "mini_core" / "security" / "ir.access.csv"
        write(csv, csv.read_text() + "a_x,x,core.note,group_worker,cu,\"[('own', '=', 1)]\"\n"
                                     "a_y,y,core.note,group_worker,d,\"[('own', '=', 1)]\"\n")
        text = role_text(load_role_model(root), "worker")
        self.assertIn("core.note\tcrud\tcud=[('own', '=', 1)]\tr=[('owner', '=', user.id)]", text)
        # the change is read back with every operation of the group
        old = "[models]\ncore.note\tcrud\tr=[x]\tcud=[y]\n"
        self.assertTrue(any(c.widen for c in diff_text(old, "[models]\ncore.note\tcrud\tr=[x]\tcud=[y] OR [z]\n")))
        same = "[models]\ncore.note\tcrud\tc=[y]\tu=[y]\td=[y]\tr=[x]\n"      # written op by op: the same rights
        self.assertFalse(any(c.widen for c in diff_text(old, same)))

    def test_sections_parse(self):
        self.assertEqual(parse_sections(WORKER)["models"]["core.note"], "core.note\tr\tr=[('owner', '=', user.id)]")
        self.assertEqual(sorted(parse_sections(WORKER)), ["groups", "menus", "models"])


def _model(line: str) -> str:
    return f"[models]\n{line}\n"


class DiffTest(unittest.TestCase):
    def widens(self, old: str, new: str, **kw) -> bool:
        return any(c.widen for c in diff_text(old, new, **kw))

    def test_models(self):
        self.assertTrue(self.widens(_model("a\tr"), _model("a\tr\nb\tr")))                       # a new model
        self.assertTrue(self.widens(_model("a\tr"), _model("a\tcr")))                             # an operation
        self.assertTrue(self.widens(_model("a\tr\tr=[x]"), _model("a\tr")))                       # a domain dropped
        self.assertTrue(self.widens(_model("a\tr\tr=[x]"), _model("a\tr\tr=[x] OR [y]")))         # an alternative added
        self.assertTrue(self.widens(_model("a\tr\tr=[x]"), _model("a\tr\tr=[y]")))                # a different one
        self.assertTrue(self.widens(_model("a\tcr"), _model("a\tru")))                            # one gained, one lost
        self.assertFalse(self.widens(_model("a\tr\nb\tr"), _model("a\tr")))                       # a model lost
        self.assertFalse(self.widens(_model("a\tcr"), _model("a\tr")))                            # an operation lost
        self.assertFalse(self.widens(_model("a\tr"), _model("a\tr\tr=[x]")))                      # a domain added
        self.assertFalse(self.widens(_model("a\tr\tr=[x] OR [y]"), _model("a\tr\tr=[x]")))        # an alternative lost
        self.assertFalse(self.widens(_model("a\tr"), _model("a\tr")))

    def test_groups_and_menus(self):
        self.assertTrue(self.widens("[groups]\ng\tx\n", "[groups]\ng\tx y\n"))                    # implies more
        self.assertTrue(self.widens("[groups]\ng\n", "[groups]\ng\nh\n"))                         # a new group
        self.assertFalse(self.widens("[groups]\ng\tx y\n", "[groups]\ng\tx\n"))
        self.assertFalse(self.widens("[groups]\ng\nh\n", "[groups]\ng\n"))
        self.assertTrue(self.widens("[menus]\nm\n", "[menus]\nm\nn\n"))
        self.assertFalse(self.widens("[menus]\nm\nn\n", "[menus]\nm\n"))

    def test_restrictions_widen_when_a_line_goes(self):
        old = "[restrictions]\na\tcrud\t[x]\nb\tr\n"
        self.assertTrue(self.widens(old, "[restrictions]\nb\tr\n", restrictions=True))            # a rule removed
        self.assertTrue(self.widens(old, "[restrictions]\na\tcrud\t[y]\nb\tr\n", restrictions=True))   # a rule changed
        self.assertFalse(self.widens(old, old + "c\tr\t[z]\n", restrictions=True))                # a rule added narrows

    def test_changes_are_keyed_and_typed(self):
        changes = diff_text(_model("a\tr\nb\tr"), _model("a\tcr\nc\tr"))
        self.assertEqual([(c.kind, c.key) for c in changes], [("~", "a"), ("-", "b"), ("+", "c")])
        self.assertEqual(changes[0].old, "a\tr")
        self.assertEqual(changes[0].new, "a\tcr")

    def test_header_only_difference_is_still_a_difference(self):
        changes = diff_text("role a\n\n[menus]\nm\n", "role b\n\n[menus]\nm\n")
        self.assertEqual(len(changes), 1)
        self.assertFalse(changes[0].widen)
        self.assertEqual(diff_text(WORKER, WORKER), [])

    def test_render_puts_widen_first(self):
        changes = [Change("models", "a", "a\tcr", "a\tr", False), Change("models", "b", None, "b\tr", True),
                   Change("menus", "m", "m", None, False)]
        text = render_changes("worker.txt", changes)
        self.assertEqual(text.splitlines(), [
            "worker.txt: 3 change(s), 1 WIDEN",
            "  WIDEN + [models] b  r",
            "        ~ [models] a  r",
            "        was: a  cr",
            "        - [menus] m",
        ])


class CheckTest(unittest.TestCase):
    def test_missing_snapshots_are_errors_until_written(self):
        root = mini_project()
        hard, _ = roles_check(root)
        self.assertEqual(len(hard), 3)
        self.assertTrue(all("snapshot missing — run `pydacc docs access --write`" in p for p in hard))
        _written(root)
        self.assertEqual(roles_check(root)[0], [])

    def test_a_widening_change_shows_widen_first_in_docs_check(self):
        root = mini_project()
        _written(root)
        csv = root / "addons" / "base" / "mini_core" / "security" / "ir.access.csv"
        write(csv, csv.read_text().replace("a_item_worker,item worker,core.item,group_worker,r,",
                                           "a_item_worker,item worker,core.item,group_worker,rud,"))
        write(csv, csv.read_text() + "a_new,new,core.note,group_worker,c,\n")
        problems, _ = run_check(root)
        self.assertTrue(problems)
        text = "\n".join(problems)
        self.assertIn("worker.txt: snapshot differs from the computed access", text)
        self.assertNotIn("boss.txt", text)   # boss already had these rights
        worker = text[text.index("worker.txt: snapshot differs"):]
        self.assertIn("worker.txt: 2 change(s), 2 WIDEN", worker)
        self.assertIn("WIDEN ~ [models] core.item  rud", worker)
        self.assertIn("was: core.item  r", worker)

    def test_a_narrowing_change_is_a_difference_without_widen(self):
        root = mini_project()
        _written(root)
        csv = root / "addons" / "base" / "mini_core" / "security" / "ir.access.csv"
        write(csv, csv.read_text().replace("a_item_boss,item boss,core.item,group_boss,crud,", "a_item_boss,item boss,core.item,group_boss,cr,"))
        problems, _ = run_check(root)
        text = "\n".join(problems)
        self.assertIn("boss.txt: 1 change(s), 0 WIDEN", text)
        self.assertNotIn("worker.txt", text)

    def test_a_changed_implication_shows_in_the_groups_section(self):
        root = mini_project()
        _written(root)
        sec = root / "addons" / "base" / "mini_hr" / "security" / "security.xml"
        write(sec, sec.read_text().replace("[(6, 0, [ref('mini_core.group_worker')])]", "[(6, 0, [])]"))
        text = "\n".join(run_check(root)[0])
        self.assertIn("[groups] mini_hr.group_hr", text)

    def test_orphans_and_hand_edits(self):
        root = mini_project()
        snaps = _written(root)
        write(snaps / "ghost.txt", "role ghost\n")
        write(snaps / "worker.txt", (snaps / "worker.txt").read_text() + "\n")
        text = "\n".join(run_check(root)[0])
        self.assertIn("ghost.txt: orphan snapshot (no such role)", text)
        self.assertIn("worker.txt: snapshot differs", text)

    def test_no_snapshot_setting_means_no_comparison(self):
        root = mini_project()
        write(root / "pydacc.toml", '[roles]\nskip_layers = ["test"]\n')
        self.assertEqual(roles_check(root)[0], [])

    def test_the_result_follows_the_files_in_the_mcp_cache(self):
        root = mini_project()
        snap = CheckSnapshot(root)
        self.assertEqual(len(snap.check()[0]), 3)
        _written(root)
        self.assertEqual(snap.check()[0], [])
        # a same-size edit of a csv must be seen: .csv and .txt are hashed by content
        csv = root / "addons" / "base" / "mini_core" / "security" / "ir.access.csv"
        write(csv, csv.read_text().replace("group_worker,r,", "group_worker,u,", 1))
        self.assertTrue(snap.check()[0])


class CommandTest(unittest.TestCase):
    def test_write_then_diff_is_clean(self):
        root = mini_project()
        code, out, _ = _cli(root, "docs", "access", "--write")
        self.assertEqual(code, 0)
        self.assertIn("3 written, 0 unchanged, 0 removed", out)
        self.assertEqual((root / SNAPSHOTS / "worker.txt").read_text(), WORKER)
        code, out, _ = _cli(root, "docs", "access", "--write")
        self.assertIn("0 written, 3 unchanged", out)
        code, out, _ = _cli(root, "docs", "access", "--diff")
        self.assertEqual(code, 0)
        self.assertIn("no differences", out)

    def test_write_drops_orphans(self):
        root = mini_project()
        snaps = _written(root)
        write(snaps / "ghost.txt", "role ghost\n")
        code, out, _ = _cli(root, "docs", "access", "--write")
        self.assertIn("1 removed", out)
        self.assertFalse((snaps / "ghost.txt").exists())

    def test_diff_reports_and_exits_1(self):
        root = mini_project()
        _written(root)
        csv = root / "addons" / "base" / "mini_core" / "security" / "ir.access.csv"
        write(csv, csv.read_text() + "a_new,new,core.note,group_worker,c,\n")
        code, out, _ = _cli(root, "docs", "access", "--diff")
        self.assertEqual(code, 1)
        self.assertIn("worker.txt: 1 change(s), 1 WIDEN", out)
        self.assertIn("WIDEN ~ [models] core.note  cr  r=[('owner', '=', user.id)]", out)
        self.assertIn("1 snapshot(s) differ", out)   # boss already had `c`

    def test_diff_before_the_first_write(self):
        code, out, _ = _cli(mini_project(), "docs", "access", "--diff")
        self.assertEqual(code, 1)
        self.assertIn("worker.txt: new snapshot (not written yet)", out)

    def test_show_and_model(self):
        root = mini_project()
        code, out, _ = _cli(root, "docs", "access", "--show", "worker")
        self.assertEqual((code, out), (0, WORKER))
        code, out, err = _cli(root, "docs", "access", "--show", "nobody")
        self.assertEqual(code, 2)
        self.assertIn("unknown role 'nobody'; roles: boss, worker", err)
        code, out, _ = _cli(root, "docs", "access", "--model", "core.note")
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines()[0], "model core.note: 2 of 2 roles")
        self.assertIn("boss\tcru", out)
        self.assertIn("worker\tr  r=[('owner', '=', user.id)]", out)
        code, out, _ = _cli(root, "docs", "access", "--model", "core.item")
        self.assertIn("restrictions on core.item (everyone, AND):", out)
        self.assertIn("[('company_id', 'in', company_ids)]  [crud]", out)
        code, out, _ = _cli(root, "docs", "access", "--model", "no.such")
        self.assertIn("no role has access to no.such", out)

    def test_refusals(self):
        root = mini_project()
        code, _, err = _cli(root, "docs", "access")                 # a mode is required
        self.assertEqual(code, 2)
        write(root / "pydacc.toml", '[roles]\nskip_layers = ["test"]\n')
        code, _, err = _cli(root, "docs", "access", "--write")
        self.assertEqual(code, 2)
        self.assertIn('set [roles] snapshots = "<dir>"', err)
        write(root / "pydacc.toml", '[roles]\nsnapshots = "../x"\n')
        code, _, err = _cli(root, "docs", "access", "--write")
        self.assertEqual(code, 2)
        self.assertIn("snapshots must be a path inside the project", err)
        empty = Path(tempfile.mkdtemp())
        code, _, err = _cli(empty, "docs", "access", "--write")
        self.assertEqual(code, 2)
        self.assertIn("no roles declared", err)

    def test_nothing_is_written_while_the_data_has_problems(self):
        root = mini_project()
        csv = root / "addons" / "base" / "mini_core" / "security" / "ir.access.csv"
        write(csv, csv.read_text() + "bad,bad,core.item,group_nope,r,\n")
        code, _, err = _cli(root, "docs", "access", "--write")
        self.assertEqual(code, 2)
        self.assertIn("unknown group mini_core.group_nope", err)
        self.assertIn("fix them first", err)
        self.assertFalse((root / SNAPSHOTS).exists())

    def test_docs_check_cli_and_docs_list(self):
        root = mini_project()
        code, _, err = _cli(root, "docs", "check")
        self.assertEqual(code, 1)
        self.assertIn("snapshot missing", err)
        self.assertIn("warning: addons/base/mini_core/models/item.py:12: model core.secret has no access rows", err)
        _written(root)
        code, _, err = _cli(root, "docs", "check")
        self.assertEqual(code, 0)
        code, out, _ = _cli(root, "docs", "list")
        self.assertIn("addons/base/mini_core/security/roles.py\troles\tbase\tmini_core", out)
        self.assertNotIn("mini_test", out)


if __name__ == "__main__":
    unittest.main()
