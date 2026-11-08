import contextlib
import io
import json
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from pydacc.cli import main
from pydacc.mcp_server import role_access_answer
from pydacc.query import QueryError, render_text, render_xml, run_query
from pydacc.roles import RoleCache, role_access
from pydacc.snapshot import tree_fingerprint

from tests.roles_fixture import SNAPSHOTS, mini_project, write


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


class QueryTest(unittest.TestCase):
    def setUp(self):
        self.root = mini_project()

    def test_card(self):
        (card,) = run_query(self.root, kind="role", ident="boss")
        self.assertEqual(card["key"], "mini_core::role/boss")
        self.assertEqual(card["groups"], ["mini_core.group_boss", "mini_hr.group_hr"])
        self.assertEqual(card["includes"], ["worker"])
        self.assertEqual(card["zones"], [{"code": "head", "level": "company"}])
        self.assertEqual((card["kind"], card["companies"], card["extended_by"]), ("profile", "many", ["mini_hr"]))
        self.assertEqual(card["path"], "addons/base/mini_core/security/roles.py")

    def test_the_default_part_is_the_card_of_every_role(self):
        cards = run_query(self.root, kind="role")
        self.assertEqual([c["ident"] for c in cards], ["boss", "worker"])

    def test_module_filter_takes_the_declaring_module(self):
        self.assertEqual(len(run_query(self.root, kind="role", module="mini_core")), 2)
        with self.assertRaises(QueryError):
            run_query(self.root, kind="role", module="mini_hr")      # mini_hr only supplements

    def test_groups_matrix_and_menus(self):
        (g,) = run_query(self.root, kind="role", ident="worker", part="groups")
        self.assertEqual(g["groups"], [{"group": "mini_core.group_worker",
                                        "implied": ["base.group_everyone", "base.group_no_one", "base.group_user"]}])
        (m,) = run_query(self.root, kind="role", ident="worker", part="matrix")
        self.assertEqual(m["models"], [
            {"model": "core.item", "ops": "r", "domains": {}},
            {"model": "core.note", "ops": "r", "domains": {"r": ["[('owner', '=', user.id)]"]}},
        ])
        (menus,) = run_query(self.root, kind="role", ident="worker", part="menus")
        self.assertEqual(menus["menus"], ["mini_core.menu_items", "mini_core.menu_root"])

    def test_role_only_parts_imply_the_kind(self):
        self.assertEqual(run_query(self.root, ident="worker", part="menus")[0]["ident"], "worker")

    def test_model_answers_who_can_do_what(self):
        payload = run_query(self.root, model="core.note")
        self.assertEqual([(b["ident"], b["ops"]) for b in payload], [("boss", "cru"), ("worker", "r")])
        self.assertEqual(payload[1]["domains"], {"r": ["[('owner', '=', user.id)]"]})
        payload = run_query(self.root, model="core.item", ident="worker")
        self.assertEqual(payload[-1]["type"], "restrictions")
        self.assertEqual(payload[-1]["restrictions"], [{"domain": "[('company_id', 'in', company_ids)]", "ops": "crud"}])
        with self.assertRaises(QueryError) as ctx:
            run_query(self.root, model="no.such")
        self.assertIn("no role has access to no.such", str(ctx.exception))

    def test_text(self):
        text = render_text(run_query(self.root, kind="role", ident="boss"), "card")
        self.assertEqual(text.splitlines()[0], "mini_core::role/boss «Boss» [profile, many company] · extended by mini_hr")
        self.assertIn("  includes: worker", text)
        self.assertIn("  zones: head(company)", text)
        text = render_text(run_query(self.root, kind="role", ident="worker", part="matrix"), "matrix")
        self.assertIn("  core.note\tr  r=[('owner', '=', user.id)]", text)
        text = render_text(run_query(self.root, model="core.note"), "card")
        self.assertIn("worker\tr  r=[('owner', '=', user.id)]", text)

    def test_xml_is_well_formed_for_every_part(self):
        for kwargs in ({"part": "card"}, {"part": "groups"}, {"part": "matrix"}, {"part": "menus"}, {"model": "core.item"}):
            payload = run_query(self.root, kind="role", **kwargs)
            xml = render_xml(payload, kwargs.get("part", "model"))
            ET.fromstring(xml)    # restrictions and domains must not leak into element names
        self.assertIn("<role>", render_xml(run_query(self.root, kind="role", part="card"), "card"))

    def test_refusals(self):
        with self.assertRaises(QueryError) as ctx:
            run_query(self.root, kind="role", part="requirements")
        self.assertIn("not for roles", str(ctx.exception))
        with self.assertRaises(QueryError) as ctx:
            run_query(self.root, kind="rfc", part="matrix")
        self.assertIn("is for roles", str(ctx.exception))
        with self.assertRaises(QueryError) as ctx:
            run_query(self.root, kind="story", model="core.item")
        self.assertIn("--model", str(ctx.exception))
        with self.assertRaises(QueryError) as ctx:
            run_query(self.root, kind="role", ident="nobody")
        self.assertIn("no roles match the query; roles: boss, worker", str(ctx.exception))
        with self.assertRaises(QueryError) as ctx:
            run_query(Path(tempfile.mkdtemp()), kind="role")
        self.assertIn("no roles declared", str(ctx.exception))

    def test_wrong_data_gives_no_answer_but_the_card(self):
        csv = self.root / "addons" / "base" / "mini_core" / "security" / "ir.access.csv"
        write(csv, csv.read_text() + "bad,bad,core.item,group_nope,r,\n")
        self.assertEqual(run_query(self.root, kind="role", ident="boss")[0]["ident"], "boss")
        for kwargs in ({"part": "matrix"}, {"part": "menus"}, {"part": "groups"}, {"model": "core.item"}):
            with self.assertRaises(QueryError) as ctx:
                run_query(self.root, kind="role", **kwargs)
            self.assertIn("1 problem(s), the answer would be wrong", str(ctx.exception))

    def test_other_kinds_are_untouched(self):
        # no docs at all in the fixture: the old message still comes from the docs registry
        with self.assertRaises(QueryError) as ctx:
            run_query(self.root, kind="rfc")
        self.assertIn("no docs match the query", str(ctx.exception))

    def test_cli(self):
        code, out, _ = _cli(self.root, "docs", "query", "--kind", "role", "--ident", "boss")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("mini_core::role/boss «Boss»"))
        code, out, _ = _cli(self.root, "docs", "query", "--model", "core.note", "--format", "json")
        self.assertEqual(code, 0)
        self.assertEqual([b["ident"] for b in json.loads(out) if b["type"] == "role"], ["boss", "worker"])
        code, out, _ = _cli(self.root, "docs", "query", "--kind", "role", "--part", "menus", "--ident", "worker", "--format", "xml")
        self.assertEqual(code, 0)
        ET.fromstring(out)
        code, _, err = _cli(self.root, "docs", "query", "--kind", "role", "--ident", "nobody")
        self.assertEqual(code, 2)
        self.assertIn("docs query: no roles match the query", err)


class RenderTest(unittest.TestCase):
    def test_who_can_md(self):
        root = mini_project()
        code, out, _ = _cli(root, "docs", "render", "--kind", "role")
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertEqual(lines[0], "# Кто что может")
        self.assertIn("| `boss` | Boss | profile | Leads the workers | `mini_core.group_boss`, `mini_hr.group_hr` | worker | head (company) | many |", lines)
        self.assertIn("| `worker` | Worker | profile | Works with items | `mini_core.group_worker` |  |  | one |", lines)
        self.assertIn("| `core.item` | boss | boss, worker | boss | boss |", lines)
        self.assertIn("| `core.note` | boss | boss, worker* | boss |  |", lines)     # worker reads only its own notes
        self.assertIn("- `core.item` [crud]: `[('company_id', 'in', company_ids)]`", lines)

    def test_selection_and_json_and_errors(self):
        root = mini_project()
        code, out, _ = _cli(root, "docs", "render", "--kind", "role", "--ident", "worker")
        self.assertNotIn("| `boss` |", out)
        self.assertIn("| `core.note` |  | worker* |  |  |", out)
        code, out, _ = _cli(root, "docs", "render", "--kind", "role", "--ident", "worker", "--format", "json")
        self.assertEqual([b["part"] for b in json.loads(out)], ["card", "groups", "matrix", "menus"])
        code, _, err = _cli(root, "docs", "render", "--kind", "role", "--ident", "nobody")
        self.assertEqual(code, 2)
        self.assertIn("no roles match; roles: boss, worker", err)
        code, _, err = _cli(Path(tempfile.mkdtemp()), "docs", "render", "--kind", "role")
        self.assertEqual(code, 2)
        self.assertIn("no roles declared", err)
        csv = root / "addons" / "base" / "mini_core" / "security" / "ir.access.csv"
        write(csv, csv.read_text() + "bad,bad,core.item,group_nope,r,\n")
        code, _, err = _cli(root, "docs", "render", "--kind", "role")
        self.assertEqual(code, 2)
        self.assertIn("fix them first", err)

    def test_other_kinds_still_need_a_module(self):
        code, _, err = _cli(mini_project(), "docs", "render", "--kind", "rfc")
        self.assertEqual(code, 2)
        self.assertIn("--kind/--ident need --module", err)


class CacheTest(unittest.TestCase):
    def test_the_cache_rebuilds_when_a_file_changes(self):
        root = mini_project()
        cache = RoleCache(root)
        first = cache.get()
        self.assertIs(cache.get(), first)
        self.assertEqual(run_query(root, kind="role", ident="worker", part="matrix", role_cache=cache)[0]["models"][0]["ops"], "r")
        csv = root / "addons" / "base" / "mini_core" / "security" / "ir.access.csv"
        write(csv, csv.read_text().replace("group_worker,r,", "group_worker,u,", 1))   # same size
        self.assertIsNot(cache.get(), first)
        self.assertEqual(run_query(root, kind="role", ident="worker", part="matrix", role_cache=cache)[0]["models"][0]["ops"], "u")

    def test_no_roles(self):
        self.assertIsNone(RoleCache(Path(tempfile.mkdtemp())).get())

    def test_fingerprint_covers_access_data_config_and_snapshots_outside_addons(self):
        root = mini_project()
        base = tree_fingerprint(root)
        self.assertEqual(tree_fingerprint(root), base)
        write(root / "pydacc.toml", '[roles]\nsnapshots = "snaps"\n')
        with_config = tree_fingerprint(root)
        self.assertNotEqual(with_config, base)
        write(root / "snaps" / "a.txt", "one")
        with_snap = tree_fingerprint(root)
        self.assertNotEqual(with_snap, with_config)
        write(root / "snaps" / "a.txt", "two")
        self.assertNotEqual(tree_fingerprint(root), with_snap)


class AccessAnswerTest(unittest.TestCase):
    def setUp(self):
        self.cache = RoleCache(mini_project())

    def test_role(self):
        text = role_access_answer(self.cache, "worker", "", "text")
        self.assertIn("mini_core::role/worker «Worker»", text)
        self.assertIn("mini_core::role/worker · 1 groups", text)
        self.assertIn("  core.note\tr  r=[('owner', '=', user.id)]", text)
        self.assertIn("mini_core::role/worker · 2 menus", text)

    def test_model_and_both(self):
        text = role_access_answer(self.cache, "", "core.note", "text")
        self.assertIn("boss\tcru", text)
        self.assertIn("worker\tr  r=", text)
        text = role_access_answer(self.cache, "worker", "core.note", "text")
        self.assertIn("worker\tr", text)
        self.assertNotIn("boss", text)

    def test_formats(self):
        payload = json.loads(role_access_answer(self.cache, "worker", "", "json"))
        self.assertEqual([b["part"] for b in payload], ["card", "groups", "matrix", "menus"])
        ET.fromstring(role_access_answer(self.cache, "", "core.item", "xml"))

    def test_errors_are_answers(self):
        self.assertIn("error: give role=KEY, model=MODEL or both", role_access_answer(self.cache, "", "", "text"))
        self.assertIn("error: unknown role 'x'; roles: boss, worker", role_access_answer(self.cache, "x", "", "text"))
        self.assertIn("error: no role has access to no.such", role_access_answer(self.cache, "", "no.such", "text"))
        self.assertIn("error: format must be one of", role_access_answer(self.cache, "worker", "", "yaml"))
        self.assertIn("error: no roles declared", role_access_answer(RoleCache(Path(tempfile.mkdtemp())), "worker", "", "text"))

    def test_wrong_data_is_an_error_not_a_guess(self):
        csv = Path(self.cache._root) / "addons" / "base" / "mini_core" / "security" / "ir.access.csv"
        write(csv, csv.read_text() + "bad,bad,core.item,group_nope,r,\n")
        text = role_access_answer(self.cache, "worker", "", "text")
        self.assertIn("error: the roles or access data have 1 problem(s), the answer would be wrong", text)
        self.assertIn("unknown group mini_core.group_nope", text)

    def test_role_access_needs_a_question(self):
        model = self.cache.get()
        with self.assertRaises(ValueError):
            role_access(model, None, None)


if __name__ == "__main__":
    unittest.main()
