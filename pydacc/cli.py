"""pydacc CLI: gate, journal, map."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import subprocess

from . import __version__
from .access import emit_docs, map_, refs_, where_
from .config import load_checks, load_roles_config, load_snapshot_links
from .deadfields import report as deadfields_report
from .docs import (
    discover,
    effective_status,
    graph_report,
    loaded_docs,
    loaded_stories,
    render_json,
    render_md,
    status_report,
    validate,
)
from .help import HelpError, help_exports, write_help
from .gate import Check, has_staged, index_snapshot, run
from .stories import AUDIENCES, compose, render_guide_json, render_guide_md, render_story_json, render_story_md
from .hash import content_hash, index_hash
from .journal import SELF_COMMIT, append, parse, render, utc_now
from .measure import measure as measure_sessions
from .measure import report as measure_report
from .modelinfo import (
    model_fields as modelinfo_model_fields,
    module_tests as modelinfo_module_tests,
    render_model_fields_text,
    render_tests_text,
    render_xmlid_text,
    xmlid as modelinfo_xmlid,
)
from .odoo.digest import (
    digest_text,
    render_json as digest_json,
    render_text,
    render_xml as digest_xml,
    resolve_source,
)
from .data_classes import discover_data
from .roles import discover_roles
from .roles_snapshot import run_access
from .query import PARTS, QueryError, render_text as query_text, render_xml as query_xml, run_query
from .readiness import (
    coverage as readiness_coverage,
    history as readiness_history,
    render_coverage_text,
    render_history_text,
    render_stale_impl_text,
    render_stats_text,
    stale_impl as readiness_stale_impl,
    stats as readiness_stats,
)
from .snapshot import run_check

DEFAULT_JOURNAL = "journal"


def _root() -> Path:
    return Path.cwd()


def _cmd_hash(journal: str, rev: str) -> int:
    digest = content_hash(_root(), journal, rev)
    if digest is None:
        print(f"journal hash: revision {rev} cannot be read", file=sys.stderr)
        return 2
    print(digest)
    return 0


def _cmd_show(journal: str) -> int:
    path = Path(f"{journal}.toml")
    if not path.exists():
        print(f"journal show: {path} not found", file=sys.stderr)
        return 2
    for record in parse(path.read_text(encoding="utf-8")):
        print(render(record))
    return 0


def _cmd_map(fmt: str, all_: bool) -> int:
    print(map_(_root(), fmt, addons_only=not all_))
    return 0


def _checks() -> list[Check]:
    configured = load_checks(_root())
    if configured is not None:
        return configured
    return [
        Check("tests", ["python3", "-m", "unittest", "discover", "-s", "tests", "-t", "."]),
        Check("cargo-test", ["cargo", "test", "--manifest-path", "crates/pydacc-gate/Cargo.toml", "--quiet"]),
        Check("emit-fresh", ["python3", "-m", "pydacc.cli", "emit", "--check"]),
    ]


def _progress(name: str) -> None:
    print(f"gate: {name} …", file=sys.stderr, flush=True)


def _report_failed(verdict) -> None:
    for name in verdict.failed:
        print(f"\n--- {name} ---", file=sys.stderr)
        if verdict.output.get(name):
            print(verdict.output[name], file=sys.stderr)


def _run_checks(env: dict[str, str] | None = None):
    """Run the catalog; `snapshot` checks see the index when something is staged
    (a commit in progress), the working tree otherwise (a manual gate)."""
    checks = _checks()
    if any(c.snapshot for c in checks) and has_staged(_root()):
        with index_snapshot(_root(), load_snapshot_links(_root())) as snap:
            return run(_root(), checks, env=env, on_start=_progress, snapshot=snap)
    return run(_root(), checks, env=env, on_start=_progress)


def _cmd_gate() -> int:
    verdict = _run_checks()
    print(f"passed={verdict.passed_count} total={verdict.total}")
    if verdict.failed:
        _report_failed(verdict)
        print("failed: " + ", ".join(verdict.failed), file=sys.stderr)
    else:
        print("passed: " + ", ".join(verdict.passed))
    return 0 if verdict.ok else 1


def _cmd_commit(journal: str, work: str, message: str) -> int:
    staged = subprocess.run(
        ["git", "-C", str(_root()), "diff", "--cached", "--quiet"]
    ).returncode != 0
    if not staged:
        print("commit: nothing staged — stage your work first (git add)", file=sys.stderr)
        return 2
    env = {"PYDACC_WORK": work, "PYDACC_COMMIT_MESSAGE": message}
    verdict = _run_checks(env)
    if not verdict.ok:
        _report_failed(verdict)
        print("gate failed: " + ", ".join(verdict.failed), file=sys.stderr)
        return 1
    tree = index_hash(_root(), journal)
    if tree is None:
        print("commit: cannot hash the index (nothing staged?)", file=sys.stderr)
        return 2
    at = utc_now()
    events = [
        {
            "event": "gate", "work": work, "at": at, "gate": "commit", "tree": tree,
            "passed": str(verdict.passed_count), "total": str(verdict.total), "attacks": "0",
        },
        {"event": "landed", "work": work, "at": at, "commit": SELF_COMMIT, "tree": tree},
    ]
    append(Path(f"{journal}.toml"), events)
    subprocess.run(["git", "-C", str(_root()), "add", f"{journal}.toml"], check=True)
    subprocess.run(["git", "-C", str(_root()), "commit", "-m", message], check=True)
    print(f"landed {work} tree={tree}")
    return 0


def _cmd_emit(check: bool) -> int:
    docs = emit_docs(_root())
    if check:
        drifted = [
            name
            for name, content in docs.items()
            if not Path(name).exists() or Path(name).read_text(encoding="utf-8") != content
        ]
        if drifted:
            print("emit --check: drifted: " + ", ".join(drifted), file=sys.stderr)
            return 1
        print("emit --check: fresh")
        return 0
    for name, content in docs.items():
        Path(name).write_text(content, encoding="utf-8")
        print(f"emit: {name} written")
    return 0


def _cmd_where(file: str) -> int:
    print(where_(_root(), file))
    return 0


def _cmd_refs(term: str) -> int:
    print(refs_(_root(), term))
    return 0


def _cmd_deadfields() -> int:
    print(deadfields_report(_root()))
    return 0


def _cmd_docs_list() -> int:
    for loc in discover(_root()):
        print(f"{loc.rel}\t{loc.kind}\t{loc.layer}\t{loc.module}")
    try:
        skip = load_roles_config(_root()).skip_layers
    except ValueError:
        skip = ()
    for f in discover_roles(_root(), skip):
        print(f"{f.rel}\troles\t{f.layer}\t{f.module}")
    for f in discover_data(_root(), skip):
        print(f"{f.rel}\tdata\t{f.layer}\t{f.module}")
    return 0


def _cmd_docs_validate() -> int:
    problems = validate(_root())
    for p in problems:
        print(p, file=sys.stderr)
    print(f"docs validate: {'ok' if not problems else f'{len(problems)} problem(s)'}")
    return 0 if not problems else 1


def _cmd_docs_check() -> int:
    """Validate refs/schema/supersedes graph, user.md and help export freshness (for gate)."""
    problems, soft = run_check(_root())
    for p in problems:
        print(p, file=sys.stderr)
    for w in soft:
        print(f"warning: {w}", file=sys.stderr)
    print(f"docs check: {'fresh' if not problems else f'{len(problems)} problem(s)'}")
    return 0 if not problems else 1


def _cmd_docs_status() -> int:
    print(status_report(_root()))
    return 0


def _cmd_docs_graph(module: str | None) -> int:
    print(graph_report(_root(), module))
    return 0


def _cmd_docs_render(module: str | None, kind: str | None, ident: str | None, fmt: str) -> int:
    docs, sb, _ = loaded_docs(_root())
    stories, _ = loaded_stories(_root())
    keys = sorted([*docs, *stories])
    if module is not None:
        keys = [k for k in keys if k[0] == module]
    if kind is not None:
        keys = [k for k in keys if k[1] == kind]
    if ident is not None:
        keys = [k for k in keys if k[2] == ident]
    if not keys:
        print("docs render: no docs found", file=sys.stderr)
        return 2
    for key in keys:
        if key in stories:
            loc, story = stories[key]
            print(f"# {loc.rel}", file=sys.stderr)
            print(render_story_json(loc, story) if fmt == "json" else render_story_md(_root(), loc, story))
            continue
        loc, doc = docs[key]
        eff = effective_status(doc, key in sb)
        print(f"# {loc.rel}", file=sys.stderr)
        print(render_json(loc, doc, eff) if fmt == "json" else render_md(loc, doc, eff))
    return 0


ARCH_HEADER = "pydacc-render"


def _arch_source_hash(root: Path, rels: list[str]) -> str:
    """Hash of the latest commit touching any of the doc files (relative paths)."""
    r = subprocess.run(
        ["git", "-C", str(root), "log", "-1", "--format=%H", "--", *rels],
        capture_output=True, text=True,
    )
    return r.stdout.strip()


def _render_module_md(root: Path, module: str, docs, sb, stories) -> str:
    """Markdown of every doc and story of one module, concatenated."""
    keys = sorted(k for k in (*docs, *stories) if k[0] == module)
    parts = []
    for key in keys:
        if key in stories:
            loc, story = stories[key]
            parts.append(render_story_md(root, loc, story))
        else:
            loc, doc = docs[key]
            parts.append(render_md(loc, doc, effective_status(doc, key in sb)))
    return "\n\n".join(parts)


def _arch_header_hash(path: Path) -> str:
    """Hash embedded in a rendered file's header, or '' when missing."""
    try:
        first = path.read_text(encoding="utf-8").splitlines()[0]
    except (IndexError, OSError):
        return ""
    if ARCH_HEADER not in first:
        return ""
    for part in first.split():
        if part.startswith("hash="):
            return part[len("hash="):]
    return ""


def _cmd_render_arch(out: str, stale: bool) -> int:
    """Render every module to out/<module>.md with a source-hash header (--stale: report)."""
    root = _root()
    out_dir = Path(out)
    located = discover(root)
    docs, sb, _ = loaded_docs(root)
    stories, _ = loaded_stories(root)
    by_module: dict[str, list] = {}
    for loc in located:
        by_module.setdefault(loc.module, []).append(loc)
    if not by_module:
        print("docs render --all: no docs found", file=sys.stderr)
        return 2
    if stale:
        stale_files = []
        for module in sorted(by_module):
            current = _arch_source_hash(root, [loc.rel for loc in by_module[module]])
            if _arch_header_hash(out_dir / f"{module}.md") != current:
                stale_files.append(f"{module}.md")
        if stale_files:
            print("stale: " + ", ".join(stale_files))
            return 1
        print("arch renders fresh")
        return 0
    out_dir.mkdir(parents=True, exist_ok=True)
    for module in sorted(by_module):
        current = _arch_source_hash(root, [loc.rel for loc in by_module[module]])
        body = _render_module_md(root, module, docs, sb, stories)
        (out_dir / f"{module}.md").write_text(
            f"<!-- {ARCH_HEADER} module={module} hash={current} -->\n\n{body}",
            encoding="utf-8",
        )
    print(f"rendered {len(by_module)} modules to {out_dir}")
    return 0


def _cmd_docs_query(
    module: str | None, kind: str | None, ident: str | None, part: str,
    req: str | None, priority: str | None, implementation: str | None, fmt: str,
    model: str | None = None,
) -> int:
    """Point query over the docs registry: the answer, not the document."""
    try:
        payload = run_query(
            _root(), module=module, kind=kind, ident=ident, part=part,
            req=req, priority=priority, implementation=implementation, model=model,
        )
    except QueryError as exc:
        print(f"docs query: {exc}", file=sys.stderr)
        return 2
    if fmt == "json":
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    elif fmt == "xml":
        print(query_xml(payload, "req" if req is not None else part))
    else:
        print(query_text(payload, req if req is not None else part))
    return 0


def _cmd_docs_render_roles(module: str | None, ident: str | None, fmt: str) -> int:
    """«Кто что может»: the roles registry as md (for people) or json."""
    from .roles import load_role_model, render_roles_md, role_access, select_roles

    rm = load_role_model(_root())
    if rm is None:
        print("docs render: no roles declared (addons/<layer>/<module>/security/roles.py)", file=sys.stderr)
        return 2
    if rm.problems:
        for p in rm.problems:
            print(p, file=sys.stderr)
        print(f"docs render: {len(rm.problems)} problem(s) in the roles or access data — fix them first", file=sys.stderr)
        return 2
    keys = select_roles(rm, module, ident)
    if not keys:
        print("docs render: no roles match; roles: " + ", ".join(sorted(rm.rs.roles)), file=sys.stderr)
        return 2
    if fmt == "json":
        print(json.dumps([b for k in keys for b in role_access(rm, k, None)], ensure_ascii=False, indent=2))
    else:
        print(render_roles_md(rm, keys), end="")
    return 0


def _cmd_docs_access(write: bool, diff: bool, show: str | None, model: str | None) -> int:
    """Per-role access snapshots: write, diff against the files, or look at one role/model."""
    return run_access(_root(), write=write, diff=diff, show=show, model_name=model)


def _cmd_docs_help(check: bool, module: str | None) -> int:
    """Per-module in-app help: ``static/help/stories.json`` of each module with stories."""
    try:
        exports = help_exports(_root(), module)
    except HelpError as exc:
        print(f"docs help: {exc}", file=sys.stderr)
        return 2
    if check:
        stale = [e.rel for e in exports if e.stale()]
        for rel in stale:
            print(rel)
        print(f"docs help --check: {'fresh' if not stale else f'{len(stale)} stale'}", file=sys.stderr)
        return 1 if stale else 0
    for rel, action in write_help(exports):
        print(f"docs help: {rel} {action}")
    return 0


def _cmd_docs_guide(solution: str, fmt: str, audience: str) -> int:
    """Guide of a solution: stories of its depends closure, superposed."""
    try:
        composed = compose(_root(), solution)
    except ValueError as exc:
        print(f"docs render: {exc}", file=sys.stderr)
        return 2
    if not composed:
        print(f"docs render: no stories for solution {solution!r}", file=sys.stderr)
        return 2
    if fmt == "json":
        print(render_guide_json(composed, solution, audience))
    else:
        print(render_guide_md(_root(), composed, solution, audience), end="")
    return 0


def _cmd_digest(path: str, fmt: str) -> int:
    """Essence of an Odoo test-run log instead of the raw 7–208 KB."""
    source = resolve_source(Path(path))
    if source is None:
        hint = " — no run.log under it" if Path(path).is_dir() else ""
        print(f"digest: {path} not found{hint}", file=sys.stderr)
        return 2
    text = source.read_text(encoding="utf-8", errors="replace")
    d = digest_text(text, str(source))
    if fmt == "json":
        print(digest_json(d))
    elif fmt == "xml":
        print(digest_xml(d))
    else:
        print(render_text(d))
    return 0


def _print_modelinfo(payload: dict, render_text, fmt: str) -> int:
    if fmt == "json":
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(render_text(payload))
    return 0


def _cmd_model_fields(model: str, fmt: str) -> int:
    return _print_modelinfo(modelinfo_model_fields(_root(), model), render_model_fields_text, fmt)


def _cmd_xmlid(name: str, fmt: str) -> int:
    return _print_modelinfo(modelinfo_xmlid(_root(), name), render_xmlid_text, fmt)


def _cmd_tests(module: str, fmt: str) -> int:
    return _print_modelinfo(modelinfo_module_tests(_root(), module), render_tests_text, fmt)


def _cmd_req_diff(fmt: str) -> int:
    return _print_modelinfo(readiness_stale_impl(_root()), render_stale_impl_text, fmt)


def _cmd_coverage(fmt: str) -> int:
    return _print_modelinfo(readiness_coverage(_root()), render_coverage_text, fmt)


def _cmd_stats(fmt: str) -> int:
    return _print_modelinfo(readiness_stats(_root()), render_stats_text, fmt)


def _cmd_history(days: int, fmt: str) -> int:
    return _print_modelinfo(readiness_history(_root(), days), render_history_text, fmt)


def _cmd_measure(paths: list[str], fmt: str) -> int:
    """Session-log analyzer: what agent tool results spent context on."""
    files: list[Path] = []
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            files += sorted(p for p in path.rglob("*.jsonl") if not p.name.endswith(".ledger.jsonl"))
        elif path.exists():
            files.append(path)
        else:
            print(f"measure: {path} not found", file=sys.stderr)
            return 2
    if not files:
        print("measure: no session logs (*.jsonl) found", file=sys.stderr)
        return 2
    print(measure_report(measure_sessions(files), fmt))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pydacc", description="DACC methodology for Python")
    parser.add_argument("--version", action="version", version=f"pydacc {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    journal_p = sub.add_parser("journal", help="append-only journal")
    journal_sub = journal_p.add_subparsers(dest="journal_command", required=True)
    hash_p = journal_sub.add_parser("hash", help="content hash of a tree without the journal")
    hash_p.add_argument("rev", nargs="?", default="HEAD")
    journal_sub.add_parser("show", help="print journal events")

    sub.add_parser("gate", help="run the check catalog")
    commit_p = sub.add_parser("commit", help="gate → journal → commit in one command")
    commit_p.add_argument("--work", required=True, help="work slug like w-fix-x")
    commit_p.add_argument("-m", "--message", required=True, help="commit message")
    map_p = sub.add_parser("map", help="project map (default: only addons/)")
    map_p.add_argument("--format", choices=("text", "json"), default="text")
    map_p.add_argument("--all", action="store_true", help="include vendored code (build/odoo etc.)")
    emit_p = sub.add_parser("emit", help="generate AGENTS.md + QWEN.md from introspection")
    emit_p.add_argument("--check", action="store_true", help="fail if the generated files drifted")
    where_p = sub.add_parser("where", help="what is known about a file")
    where_p.add_argument("--file", required=True)
    refs_p = sub.add_parser("refs", help="where a term appears")
    refs_p.add_argument("term")
    sub.add_parser("deadfields", help="dead-field candidates (defined but never referenced)")
    measure_p = sub.add_parser(
        "measure", help="what agent tool results spent context on (session log analyzer)"
    )
    measure_p.add_argument("paths", nargs="+", help="session log file or a directory with *.jsonl")
    measure_p.add_argument("--format", choices=("text", "json"), default="text")
    digest_p = sub.add_parser(
        "digest", help="essence of an Odoo test-run log: failures, causes, path to the full log"
    )
    digest_p.add_argument("path", help="run.log file or a reports directory (newest run.log)")
    digest_p.add_argument("--format", choices=("text", "json", "xml"), default="text")
    mf_p = sub.add_parser(
        "model_fields", help="fields of an Odoo model: type, declaring module, who inherits"
    )
    mf_p.add_argument("model", help="model name, e.g. hrm.employee")
    mf_p.add_argument("--format", choices=("text", "json"), default="text")
    xmlid_p = sub.add_parser("xmlid", help="where an XML id is defined and who inherits it")
    xmlid_p.add_argument("name", help="`module.id` or a bare id searched across modules")
    xmlid_p.add_argument("--format", choices=("text", "json"), default="text")
    tests_p = sub.add_parser("tests", help="test files, classes and methods of a module")
    tests_p.add_argument("module", help="module name")
    tests_p.add_argument("--format", choices=("text", "json"), default="text")
    rd_p = sub.add_parser(
        "req_diff", help="docs/code drift: PLANNED requirements whose models already exist"
    )
    rd_p.add_argument("--format", choices=("text", "json"), default="text")
    cv_p = sub.add_parser("coverage", help="module → artifact matrix (contract/rfc/plan/story/user/tests)")
    cv_p.add_argument("--format", choices=("text", "json"), default="text")
    st_p = sub.add_parser("stats", help="LOC (product vs tests) and test counts per module")
    st_p.add_argument("--format", choices=("text", "json"), default="text")
    hs_p = sub.add_parser("history", help="journal summary: works per day, tempo, recent works")
    hs_p.add_argument("--days", type=int, default=30)
    hs_p.add_argument("--format", choices=("text", "json"), default="text")
    sub.add_parser(
        "mcp", help="MCP server over stdio: read-only channel tools (needs the pydacc[mcp] extra)"
    )

    docs_p = sub.add_parser("docs", help="manage RFC/plan/user docs and stories as code")
    docs_sub = docs_p.add_subparsers(dest="docs_command", required=True)
    docs_sub.add_parser("list", help="list discovered doc modules")
    docs_sub.add_parser("validate", help="check schema + refs + supersedes graph")
    docs_sub.add_parser("check", help="validate + committed user.md / help export freshness (for gate)")
    docs_sub.add_parser("status", help="declared vs effective status of all decisions")
    graph_p = docs_sub.add_parser("graph", help="supersedes chain (было → стало)")
    graph_p.add_argument("--module", help="only this module")
    help_p = docs_sub.add_parser(
        "help", help="write static/help/stories.json (in-app help) of every module with stories"
    )
    help_p.add_argument("--check", action="store_true", help="write nothing; print stale files, exit 1 if any")
    help_p.add_argument("--module", help="only this module")
    render_p = docs_sub.add_parser("render", help="render docs to md/json")
    render_target = render_p.add_mutually_exclusive_group()
    render_target.add_argument("--module", help="render only this module")
    render_target.add_argument(
        "--solution", help="user guide of this solution: stories of its depends closure, superposed"
    )
    render_p.add_argument("--format", choices=("md", "json"), default="md")
    render_p.add_argument("--kind", choices=("rfc", "plan", "user", "story", "role"), default=None,
                          help="with --module: render only this kind of document; `role` renders "
                               "«Кто что может» (the roles registry; --module = declaring module, --ident = role key)")
    render_p.add_argument("--ident", default=None,
                          help="with --module: render only this document (rfc/plan/story number, or '' for the contract)")
    render_p.add_argument(
        "--audience", choices=AUDIENCES, default=None,
        help="with --solution: dev (default; tests, modules, menus) or user (end-user guide by section)",
    )
    render_p.add_argument("--all", dest="render_all", action="store_true",
                          help="render every module to files (needs --out)")
    render_p.add_argument("--out", default=None,
                          help="output directory for --all (e.g. docs/arch_rend)")
    render_p.add_argument("--stale", action="store_true",
                          help="with --all --out: report stale files instead of rendering")
    access_p = docs_sub.add_parser(
        "access",
        help="per-role access snapshots (security/roles.py + ir.access.csv + groups + menus)",
    )
    access_mode = access_p.add_mutually_exclusive_group(required=True)
    access_mode.add_argument("--write", action="store_true",
                             help="write the snapshots of every role (and drop orphans)")
    access_mode.add_argument("--diff", action="store_true",
                             help="compare the files with the computed access; WIDEN marks access that grows; exit 1 on a difference; "
                                  "then the target of the PLANNED decisions (information, not in the exit code)")
    access_mode.add_argument("--show", metavar="ROLE", help="the computed snapshot of one role")
    access_mode.add_argument("--model", metavar="MODEL", help="who can do what on this model")
    query_p = docs_sub.add_parser(
        "query", help="point query over the registry: the answer, not the document"
    )
    query_p.add_argument("--module", help="only this module (omit: every module)")
    query_p.add_argument("--kind", choices=("rfc", "plan", "user", "story", "role"), default=None)
    query_p.add_argument("--ident", default=None,
                         help="only this document (rfc/plan/story number, or '' for the module contract)")
    query_p.add_argument("--part", choices=PARTS, default="card",
                         help="card (default), status, requirements, scenarios, access (the «Доступ» of a "
                              "decision; a PLANNED one with its target), … of the selected docs; for roles: card, groups, matrix, menus, "
                              "contract (what the live decisions design for the role; --model M filters it)")
    query_p.add_argument("--model", default=None,
                         help="who can do what on this model (roles with access, ops, domains)")
    query_p.add_argument("--req", default=None,
                         help="one requirement by ident (full what/why/affects/used_in), across modules")
    query_p.add_argument("--priority", default=None, help="with --part requirements: only this priority")
    query_p.add_argument("--implementation", default=None,
                         help="with --part requirements: only this EFFECTIVE implementation status (computed from evidence, not the hand-written axis)")
    query_p.add_argument("--format", choices=("text", "json", "xml"), default="text")

    args = parser.parse_args(argv)
    journal = DEFAULT_JOURNAL

    if args.command == "journal":
        if args.journal_command == "hash":
            return _cmd_hash(journal, args.rev)
        if args.journal_command == "show":
            return _cmd_show(journal)
    if args.command == "map":
        return _cmd_map(args.format, args.all)
    if args.command == "gate":
        return _cmd_gate()
    if args.command == "commit":
        return _cmd_commit(journal, args.work, args.message)
    if args.command == "emit":
        return _cmd_emit(args.check)
    if args.command == "where":
        return _cmd_where(args.file)
    if args.command == "refs":
        return _cmd_refs(args.term)
    if args.command == "deadfields":
        return _cmd_deadfields()
    if args.command == "measure":
        return _cmd_measure(args.paths, args.format)
    if args.command == "digest":
        return _cmd_digest(args.path, args.format)
    if args.command == "model_fields":
        return _cmd_model_fields(args.model, args.format)
    if args.command == "xmlid":
        return _cmd_xmlid(args.name, args.format)
    if args.command == "tests":
        return _cmd_tests(args.module, args.format)
    if args.command == "req_diff":
        return _cmd_req_diff(args.format)
    if args.command == "coverage":
        return _cmd_coverage(args.format)
    if args.command == "stats":
        return _cmd_stats(args.format)
    if args.command == "history":
        return _cmd_history(args.days, args.format)
    if args.command == "mcp":
        from .mcp_server import main as mcp_main

        return mcp_main()
    if args.command == "docs":
        if args.docs_command == "list":
            return _cmd_docs_list()
        if args.docs_command == "validate":
            return _cmd_docs_validate()
        if args.docs_command == "check":
            return _cmd_docs_check()
        if args.docs_command == "status":
            return _cmd_docs_status()
        if args.docs_command == "graph":
            return _cmd_docs_graph(args.module)
        if args.docs_command == "help":
            return _cmd_docs_help(args.check, args.module)
        if args.docs_command == "render":
            if args.render_all or args.out is not None or args.stale:
                if not (args.render_all and args.out is not None):
                    print("docs render: --all needs --out", file=sys.stderr)
                    return 2
                if (args.module is not None or args.solution is not None
                        or args.kind is not None or args.ident is not None or args.audience is not None):
                    print("docs render: --all cannot be combined with --module/--solution/--kind/--ident/--audience",
                          file=sys.stderr)
                    return 2
                return _cmd_render_arch(args.out, args.stale)
            if args.solution is not None:
                if args.kind is not None or args.ident is not None:
                    print("docs render: --kind/--ident need --module", file=sys.stderr)
                    return 2
                return _cmd_docs_guide(args.solution, args.format, args.audience or "dev")
            if args.audience is not None:
                print("docs render: --audience needs --solution", file=sys.stderr)
                return 2
            if args.kind == "role":
                return _cmd_docs_render_roles(args.module, args.ident, args.format)
            if (args.kind is not None or args.ident is not None) and args.module is None:
                print("docs render: --kind/--ident need --module", file=sys.stderr)
                return 2
            return _cmd_docs_render(args.module, args.kind, args.ident, args.format)
        if args.docs_command == "access":
            return _cmd_docs_access(args.write, args.diff, args.show, args.model)
        if args.docs_command == "query":
            return _cmd_docs_query(
                args.module, args.kind, args.ident, args.part,
                args.req, args.priority, args.implementation, args.format, args.model,
            )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
