"""`docs render --all`: one file per document, ids in titles, links, indexes, --stale, cleanup."""

import contextlib
import io
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from pydacc.arch import doc_relpath, parse_relpath
from pydacc.cli import main
from pydacc.spec import RFC_SECTIONS

# Doc files are rewritten within a second: never reuse a stale .pyc.
sys.dont_write_bytecode = True

SECTIONS_PY = "sections=(" + ", ".join(f'Section("{t}", "body")' for t in RFC_SECTIONS) + ")"
HEAD = "from pydacc.spec import rfc, plan, req, story, user_doc, Section, Status, ref\n"


def _w(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _module(root: Path, layer: str, name: str, depends=()) -> Path:
    mod = root / "addons" / layer / name
    _w(mod / "__manifest__.py", f"{{'name': '{name}', 'version': '1.0', 'depends': {list(depends)!r}}}\n")
    return mod


def _rfc(mod: Path, ident: str, title: str, extra: str = "") -> None:
    rel = "__rfc__.py" if not ident else f"rfc/{ident}.py"
    _w(mod / rel, HEAD + f'RFC = rfc(module="{mod.name}", title="{title}", status=Status.ACCEPTED,'
                         f' summary="s", {SECTIONS_PY}{extra})\n')


def _tree() -> Path:
    root = Path(tempfile.mkdtemp())
    core = _module(root, "base", "hrm_core")
    _rfc(core, "", "Core contract", ', references=(ref("hrm_core", "rfc", "0002"), ref("hrm_x", "rfc", "0001"))')
    _rfc(core, "0001", "Old way")
    _rfc(core, "0002", "New way | pipes", ', supersedes=(ref("hrm_core", "rfc", "0001"),)')
    _w(core / "plan" / "0001.py", HEAD + f'PLAN = plan(module="hrm_core", title="Plan one", status=Status.DRAFT,'
       f' summary="s", {SECTIONS_PY}, requirements=(req("R-1", "Need", why="w", affects="a", used_in=("U",),'
       ' refs=(ref("hrm_core", "rfc", "0002"), ref("nowhere", "rfc", "0009"))),),'
       ' references=(ref("hrm_core", "rfc", "0001"),))\n')
    _w(core / "docs" / "user.py", HEAD + 'DOC = user_doc(module="hrm_core", title="How",'
       ' sections=(Section("Step", "do"),))\n')
    _w(core / "stories" / "0001.py", HEAD + 'STORY = story(module="hrm_core", title="Hire", role="r", goal="g",'
       ' benefit="b", implements=(ref("hrm_core", "plan", "0001"),), steps=("Open",))\n')
    x = _module(root, "country", "hrm_x", ("hrm_core",))
    _rfc(x, "0001", "Country rule", ', references=(ref("hrm_core", "rfc", "0002"),)')
    _w(x / "stories" / "0001.py", HEAD + 'STORY = story(module="hrm_x", title="Hire (X)",'
       ' extends=ref("hrm_core", "story", "0001"), steps=("Sign",))\n')
    return root


def _cli(root: Path, *argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    cwd = os.getcwd()
    os.chdir(root)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(argv))
    finally:
        os.chdir(cwd)
    return code, out.getvalue(), err.getvalue()


def _render(root: Path, out: Path, *extra: str) -> tuple[int, str, str]:
    return _cli(root, "docs", "render", "--all", "--out", str(out), *extra)


def _files(out: Path) -> set[str]:
    return {p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()}


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                   check=True, capture_output=True)


class LayoutTest(unittest.TestCase):
    def setUp(self):
        self.root = _tree()
        self.out = Path(tempfile.mkdtemp()) / "arch"
        code, text, _ = _render(self.root, self.out)
        self.assertEqual(code, 0)
        self.text = text

    def test_one_file_per_document(self):
        self.assertEqual(_files(self.out), {
            "index.md",
            "hrm_core/index.md", "hrm_core/rfc.md", "hrm_core/rfc-0001.md", "hrm_core/rfc-0002.md",
            "hrm_core/plan-0001.md", "hrm_core/user.md", "hrm_core/story-0001.md",
            "hrm_x/index.md", "hrm_x/rfc-0001.md", "hrm_x/story-0001.md",
        })
        self.assertIn("rendered 8 documents of 2 modules", self.text)

    def test_path_follows_the_id_and_back(self):
        for key, rel in [(("hrm_core", "rfc", "0020"), "hrm_core/rfc-0020.md"),
                         (("hrm_core", "plan", "0001"), "hrm_core/plan-0001.md"),
                         (("hrm_core", "rfc", ""), "hrm_core/rfc.md"),
                         (("hrm_core", "user", ""), "hrm_core/user.md"),
                         (("m", "story", "0003"), "m/story-0003.md")]:
            self.assertEqual(doc_relpath(key), rel)
            self.assertEqual(parse_relpath(rel), key)
        for rel in ("m/index.md", "m/notes.md", "m.md", "m/rfc-.md", "a/b/rfc-1.md"):
            self.assertIsNone(parse_relpath(rel))

    def test_same_number_other_kind_is_other_file(self):
        rfc = (self.out / "hrm_core/rfc-0001.md").read_text()
        plan = (self.out / "hrm_core/plan-0001.md").read_text()
        self.assertIn("hrm_core::rfc/0001 — Old way", rfc)
        self.assertIn("hrm_core::plan/0001 — Plan one", plan)

    def test_marker_and_title_carry_the_id(self):
        for rel, ident, title in [
            ("hrm_core/rfc-0002.md", "hrm_core::rfc/0002", "New way | pipes"),
            ("hrm_core/rfc.md", "hrm_core::rfc", "Core contract"),
            ("hrm_core/user.md", "hrm_core::user", "How"),
            ("hrm_core/story-0001.md", "hrm_core::story/0001", "Hire"),
            ("hrm_x/story-0001.md", "hrm_x::story/0001", "Hire (X)"),
        ]:
            lines = (self.out / rel).read_text().splitlines()
            self.assertRegex(lines[0], rf"^<!-- pydacc-render doc={re.escape(ident)} hash=\S+ -->$")
            self.assertEqual(lines[2], f"# {ident} — {title}")

    def test_references_are_relative_links_to_existing_files(self):
        plan = (self.out / "hrm_core/plan-0001.md").read_text()
        self.assertIn("[`hrm_core::rfc/0001`](../hrm_core/rfc-0001.md)", plan)
        self.assertIn("**Связано:** [`hrm_core::rfc/0002`](../hrm_core/rfc-0002.md), `nowhere::rfc/0009`", plan)
        core = (self.out / "hrm_core/rfc.md").read_text()
        self.assertIn("- [`hrm_x::rfc/0001`](../hrm_x/rfc-0001.md)", core)
        self.assertIn("- [`hrm_core::rfc/0001`](../hrm_core/rfc-0001.md)", (self.out / "hrm_core/rfc-0002.md").read_text())
        ext = (self.out / "hrm_x/story-0001.md").read_text()
        self.assertIn("**Расширяет:** [`hrm_core::story/0001`](../hrm_core/story-0001.md)", ext)
        impl = (self.out / "hrm_core/story-0001.md").read_text()
        self.assertIn("- [`hrm_core::plan/0001`](../hrm_core/plan-0001.md)", impl)
        checked = 0
        for path in self.out.rglob("*.md"):
            for target in re.findall(r"\]\(([^)#]+\.md)\)", path.read_text()):
                self.assertTrue((path.parent / target).is_file(), f"{path}: {target}")
                checked += 1
        self.assertGreater(checked, 10)

    def test_single_render_has_id_title_and_text_refs(self):
        code, out, _ = _cli(self.root, "docs", "render", "--module", "hrm_core", "--kind", "plan", "--ident", "0001")
        self.assertEqual(code, 0)
        self.assertIn("# hrm_core::plan/0001 — Plan one", out)
        self.assertIn("- `hrm_core::rfc/0001`", out)
        self.assertNotIn("](", out)
        code, out, _ = _cli(self.root, "docs", "render", "--module", "hrm_x", "--kind", "story", "--ident", "0001")
        self.assertIn("# hrm_x::story/0001 — Hire (X)", out)
        self.assertIn("- **Расширяет:** `hrm_core::story/0001`", out)

    def test_module_index(self):
        lines = (self.out / "hrm_core/index.md").read_text().splitlines()
        self.assertRegex(lines[0], r"^<!-- pydacc-render index=hrm_core hash=\S+ -->$")
        text = "\n".join(lines)
        self.assertIn("# hrm_core — документы", text)
        self.assertIn("| [`hrm_core::rfc`](rfc.md) | Core contract | RFC | accepted | — |", text)
        self.assertIn("| [`hrm_core::rfc/0001`](rfc-0001.md) | Old way | RFC | superseded | — |", text)
        self.assertIn("| [`hrm_core::rfc/0002`](rfc-0002.md) | New way \\| pipes | RFC | accepted | — |", text)
        self.assertIn("| [`hrm_core::plan/0001`](plan-0001.md) | Plan one | Plan | draft |", text)
        self.assertIn("| [`hrm_core::story/0001`](story-0001.md) | Hire | История | — | — |", text)
        self.assertEqual(text.count("\n| [`"), 6)

    def test_root_index(self):
        text = (self.out / "index.md").read_text()
        self.assertRegex(text.splitlines()[0], r"^<!-- pydacc-render index hash=\S+ -->$")
        self.assertIn("| [`hrm_core`](hrm_core/index.md) | 6 |", text)
        self.assertIn("| [`hrm_x`](hrm_x/index.md) | 2 |", text)


class StaleTest(unittest.TestCase):
    def setUp(self):
        self.root = _tree()
        self.out = Path(tempfile.mkdtemp()) / "arch"
        _render(self.root, self.out)

    def test_fresh(self):
        code, out, _ = _render(self.root, self.out, "--stale")
        self.assertEqual((code, out), (0, "arch renders fresh\n"))

    def test_missing_dir_is_all_missing(self):
        code, out, _ = _render(self.root, self.out / "nope", "--stale")
        self.assertEqual(code, 1)
        self.assertIn("missing: hrm_core/index.md", out)

    def test_edit_of_one_document_makes_only_it_stale(self):
        _rfc(self.root / "addons/base/hrm_core", "0002", "Newer way", ', supersedes=(ref("hrm_core", "rfc", "0001"),)')
        code, out, _ = _render(self.root, self.out, "--stale")
        self.assertEqual(code, 1)
        # the document, its superseded document (status source) and the indexes; nothing else
        self.assertEqual(out, "stale: hrm_core/index.md, hrm_core/rfc-0001.md, hrm_core/rfc-0002.md, index.md\n")
        # a document no other one depends on: only itself and the indexes
        _render(self.root, self.out)
        _w(self.root / "addons/country/hrm_x/stories/0001.py", HEAD + 'STORY = story(module="hrm_x", title="Other",'
           ' extends=ref("hrm_core", "story", "0001"), steps=("Sign",))\n')
        code, out, _ = _render(self.root, self.out, "--stale")
        self.assertEqual(out, "stale: hrm_x/index.md, hrm_x/story-0001.md, index.md\n")

    def test_removed_document_is_extra(self):
        (self.root / "addons/base/hrm_core/plan/0001.py").unlink()
        code, out, _ = _render(self.root, self.out, "--stale")
        self.assertEqual(code, 1)
        self.assertIn("extra: hrm_core/plan-0001.md", out)
        self.assertEqual(_render(self.root, self.out)[0], 0)
        self.assertFalse((self.out / "hrm_core/plan-0001.md").exists())
        self.assertEqual(_render(self.root, self.out, "--stale")[0], 0)

    def test_deleted_render_file_is_missing(self):
        (self.out / "hrm_x/rfc-0001.md").unlink()
        code, out, _ = _render(self.root, self.out, "--stale")
        self.assertEqual((code, out), (1, "missing: hrm_x/rfc-0001.md\n"))

    def test_stale_writes_nothing(self):
        (self.root / "addons/base/hrm_core/plan/0001.py").unlink()
        before = {p: p.read_text() for p in self.out.rglob("*.md")}
        _render(self.root, self.out, "--stale")
        self.assertEqual(before, {p: p.read_text() for p in self.out.rglob("*.md")})

    def test_git_commit_hash_per_document(self):
        _git(self.root, "init", "-q")
        _git(self.root, "add", "-A")
        _git(self.root, "commit", "-q", "-m", "one")
        _render(self.root, self.out)
        self.assertEqual(_render(self.root, self.out, "--stale")[0], 0)
        self.assertRegex((self.out / "hrm_x/rfc-0001.md").read_text().splitlines()[0], r"hash=[0-9a-f]{40} ")
        _rfc(self.root / "addons/country/hrm_x", "0001", "Country rule 2", ', references=(ref("hrm_core", "rfc", "0002"),)')
        _git(self.root, "add", "-A")
        _git(self.root, "commit", "-q", "-m", "two")
        code, out, _ = _render(self.root, self.out, "--stale")
        self.assertEqual(out, "stale: hrm_x/index.md, hrm_x/rfc-0001.md, index.md\n")


class CleanupTest(unittest.TestCase):
    def test_old_flat_files_with_marker_go_foreign_stay(self):
        root = _tree()
        out = Path(tempfile.mkdtemp()) / "arch"
        out.mkdir()
        (out / "hrm_core.md").write_text("<!-- pydacc-render module=hrm_core hash=abc -->\n\n# old\n")
        (out / "gone_module.md").write_text("<!-- pydacc-render module=gone_module hash=abc -->\n")
        (out / "NOTES.md").write_text("# mine\n")
        (out / "hrm_core" / "").mkdir()
        (out / "hrm_core" / "mine.md").write_text("# mine too\n")
        (out / "gone").mkdir()
        (out / "gone" / "rfc-0001.md").write_text("<!-- pydacc-render doc=gone::rfc/0001 hash=x -->\n")
        (out / "foreign").mkdir()
        (out / "foreign" / "a.md").write_text("# foreign\n")
        (out / "foreign" / "deep").mkdir()
        (out / "foreign" / "deep" / "b.md").write_text("<!-- pydacc-render doc=x hash=1 -->\n")
        # the old flat file is reported as extra by --stale
        code, text, _ = _render(root, out, "--stale")
        self.assertEqual(code, 1)
        self.assertIn("extra: gone/rfc-0001.md, gone_module.md, hrm_core.md", text)
        code, text, _ = _render(root, out)
        self.assertEqual(code, 0)
        self.assertIn("removed 3 obsolete files", text)
        self.assertFalse((out / "hrm_core.md").exists())
        self.assertFalse((out / "gone_module.md").exists())
        self.assertFalse((out / "gone").exists())  # emptied directory goes with its last file
        self.assertEqual((out / "NOTES.md").read_text(), "# mine\n")
        self.assertEqual((out / "hrm_core" / "mine.md").read_text(), "# mine too\n")
        self.assertEqual((out / "foreign" / "a.md").read_text(), "# foreign\n")
        self.assertTrue((out / "foreign" / "deep" / "b.md").exists())
        self.assertTrue((out / "hrm_core" / "rfc-0001.md").exists())

    def test_never_overwrites_a_file_without_marker(self):
        root = _tree()
        out = Path(tempfile.mkdtemp()) / "arch"
        (out / "hrm_core").mkdir(parents=True)
        (out / "hrm_core" / "rfc-0001.md").write_text("# hand written\n")
        code, _, err = _render(root, out)
        self.assertEqual(code, 2)
        self.assertIn("hrm_core/rfc-0001.md", err)
        self.assertEqual((out / "hrm_core" / "rfc-0001.md").read_text(), "# hand written\n")
        self.assertFalse((out / "index.md").exists())

    def test_no_docs(self):
        root = Path(tempfile.mkdtemp())
        self.assertEqual(_render(root, Path(tempfile.mkdtemp()))[0], 2)


if __name__ == "__main__":
    unittest.main()
