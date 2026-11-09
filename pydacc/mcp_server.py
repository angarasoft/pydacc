"""MCP transport for the channel tools — optional extra ``pydacc[mcp]``.

The tool contracts live in the regular modules (access, query, odoo.digest);
this module only adapts them to the Model Context Protocol over stdio through
the official SDK. The base install stays dependency-free: without the extra
the command explains how to enable it. Every tool is read-only — the mutating
commands (``pydacc commit``) stay in the CLI.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from .access import map_, refs_, where_
from .config import load_mcp_tools
from .journal import parse, summarize
from . import modelinfo
from .odoo.digest import (
    digest_text,
    render_json as digest_json,
    render_text as digest_render,
    render_xml as digest_xml,
    resolve_source,
)
from .query import QueryError, render_text as query_text, render_xml as query_xml, run_query
from .evidence import EvidenceContext
from . import readiness
from .roles import RoleCache, render_role_text, role_access as roles_role_access
from .snapshot import CheckSnapshot, DocsSnapshot

MISSING = "pydacc mcp: the MCP SDK is not installed — pip install 'pydacc[mcp]'"
FORMATS = ("text", "json", "xml")
CONFIG_TOOL_TIMEOUT = 120  # секунды; project command must answer within this
ANSWER_BUDGET = 12_000  # символов: потолок текстового ответа канала


def _cap(text: str) -> str:
    """Обрезать текстовый ответ до бюджета по границе строки, с явной пометкой,
    сколько упущено. Структурные форматы (json/xml) — явный запрос полного
    вывода — не обрезаются: вызывающий сам выбрал формат."""
    if len(text) <= ANSWER_BUDGET:
        return text
    cut = text[:ANSWER_BUDGET].rfind("\n")
    if cut < 0:
        cut = ANSWER_BUDGET
    omitted = len(text) - cut
    return (
        text[:cut]
        + f"\n… (answer truncated: {omitted} chars omitted — "
        "refine the query or use the CLI for the full output)"
    )


def _require_sdk():
    try:
        from mcp.server.mcpserver import MCPServer
    except ImportError as exc:
        print(MISSING, file=sys.stderr)
        raise SystemExit(2) from exc
    return MCPServer


def _run_config_tool(root: Path, tool: dict, args: dict) -> str:
    """Run a project `[[mcp-tools]]` command and return its stdout as the answer."""
    argv = [part.format(**args) for part in tool["command"]]
    try:
        proc = subprocess.run(
            argv, cwd=root, capture_output=True, text=True, timeout=CONFIG_TOOL_TIMEOUT,
        )
    except FileNotFoundError:
        return f"error: {argv[0]} not found"
    except subprocess.TimeoutExpired:
        return f"error: timed out after {CONFIG_TOOL_TIMEOUT}s"
    out = proc.stdout.strip()
    if proc.returncode != 0:
        err = proc.stderr.strip()
        return f"error (exit {proc.returncode}): {out or err}".strip()
    return _cap(out)


def _register_config_tools(server, root: Path, tools: list[dict]) -> None:
    """Register `[[mcp-tools]]` as MCP tools. The SDK derives the input schema
    from the function signature, so each is a small generated function whose
    signature carries the declared params (all required strings)."""
    for tool in tools:
        params = tool["params"]
        sig = ", ".join(f"{p}: str" for p in params)
        call = ", ".join(f"{p}={p}" for p in params)
        src = f"def _tool({sig}) -> str:\n    return _run_config_tool(root, tool, dict({call}))\n"
        ns = {"_run_config_tool": _run_config_tool, "root": root, "tool": tool}
        exec(src, ns)  # noqa: S102 — generated from validated snake_case names
        server.add_tool(
            ns["_tool"], name=tool["name"], description=tool["description"],
            structured_output=False,
        )


def role_access_answer(cache: RoleCache, role: str, model: str, fmt: str) -> str:
    """The text of the ``role_access`` tool (a function of its own: testable
    without the MCP SDK)."""
    if fmt not in FORMATS:
        return f"error: format must be one of {', '.join(FORMATS)}"
    rm = cache.get()
    if rm is None:
        return "error: no roles declared (addons/<layer>/<module>/security/roles.py)"
    problems = rm.problems
    if problems:
        return _cap(
            f"error: the roles or access data have {len(problems)} problem(s), the answer would be wrong "
            "— run docs_check:\n" + "\n".join(problems[:5])
        )
    try:
        payload = roles_role_access(rm, role or None, model or None)
    except ValueError as exc:
        return f"error: {exc}"
    if not payload:
        return f"error: no role has access to {model}"
    if fmt == "json":
        import json

        return json.dumps(payload, ensure_ascii=False, indent=2)
    if fmt == "xml":
        return query_xml(payload, "role")
    return _cap(render_role_text(payload))


def build_server(root: Path):
    """A read-only MCP server over the channel tools of this project tree."""
    server = _require_sdk()("pydacc")
    snapshot = DocsSnapshot(root)  # one registry per process, rebuilt on hash change
    check_snapshot = CheckSnapshot(root)  # cached docs-check result
    evidence_ctx = EvidenceContext(root)  # cached model/xmlid/test registries
    role_cache = RoleCache(root)  # roles + computed access, rebuilt on a file change

    # structured_output=False: a plain-string return otherwise lands in BOTH
    # structuredContent ({"result": "…"}) and content — every answer read
    # twice by the client, twice the tokens the channel exists to save.
    def tool(fn):
        return server.tool(structured_output=False)(fn)

    @tool
    def map(format: str = "text", all: bool = False) -> str:  # noqa: A002 — CLI flag name
        """Project map: every Odoo model of addons/ as `module<TAB>name<TAB>path`
        (read-only). `format=json` for structured output; `all=true` adds
        vendored code (build/odoo) — large, prefer the default view."""
        out = map_(root, format, addons_only=not all)
        return out if format == "json" else _cap(out)

    @tool
    def where(file: str) -> str:
        """What introspection knows about a Python file: the models it defines,
        their _inherit and fields (read-only). `file` is a path relative to the
        project root (or a suffix of one)."""
        return _cap(where_(root, file))

    @tool
    def refs(term: str) -> str:
        """Where a term appears in the project sources, as `file:line` (read-only)."""
        return _cap(refs_(root, term))

    @tool
    def docs_query(
        module: str | None = None,
        kind: str | None = None,
        ident: str | None = None,
        part: str = "card",
        req: str | None = None,
        priority: str | None = None,
        implementation: str | None = None,
        format: str = "text",
        model: str | None = None,
    ) -> str:
        """Point query over the docs registry — the answer, not the document
        (read-only). A decision card (`part=card`, the default) carries the
        computed status including supersedes; `part` is one of:
        card, status, summary, invariants, open-questions, requirements,
        sections, access (rfc/plan/user; `access` is the «Доступ» of a decision —
        its grants and sees) or scenarios, steps, implements (stories) or,
        with `kind=role`, card, groups, matrix, menus (who the role is, its
        groups with what they imply, models with operations and domains, visible
        menus) and contract (what the live decisions design for the role;
        `model=M` narrows it); `model=M` alone answers who can do what on a model.
        `req=IDENT` returns one requirement in full (what/why/affects/used_in),
        searched across modules. With `part=requirements`, `priority` (P0–P2)
        and `implementation` (planned/in_progress/implemented/obsolete) filter
        — `implementation` matches the EFFECTIVE status computed from evidence,
        not the hand-written axis. Without `module` the query runs
        across every module. `format`: text (default, compact), json, xml
        (self-describing tags — the most robust for deep answers)."""
        if format not in FORMATS:
            return f"error: format must be one of {', '.join(FORMATS)}"
        try:
            payload = run_query(
                root, module=module, kind=kind, ident=ident, part=part,
                req=req, priority=priority, implementation=implementation,
                snapshot=snapshot, evidence=evidence_ctx, model=model, role_cache=role_cache,
            )
        except QueryError as exc:
            return f"error: {exc}"
        if format == "json":
            import json

            return json.dumps(payload, ensure_ascii=False, indent=2)
        if format == "xml":
            return query_xml(payload, "req" if req is not None else part)
        return _cap(query_text(payload, req if req is not None else part))

    @tool
    def role_access(role: str = "", model: str = "", format: str = "text") -> str:
        """What a role can do, or who can do what on a model — computed from the
        groups, access rows and menus of the project (read-only). `role=KEY`: the
        role's card, groups with what they imply, models with operations and
        domains, visible menus. `model=M`: every role with access to M (operations
        and domains) plus the restrictions that bind everyone. Both: the role's
        access to that model. `format`: text (default), json, xml."""
        return role_access_answer(role_cache, role, model, format)

    @tool
    def digest(path: str, format: str = "text") -> str:
        """Essence of an Odoo test-run log instead of the raw 7–208 KB
        (read-only): verdict, failures with their assertion essence, demo-data
        root causes, env-skips. `path` is a run.log file or a reports directory
        (its newest run.log). The answer always names the full log and the
        exact number of suppressed lines. `format`: text (default), json, xml."""
        if format not in FORMATS:
            return f"error: format must be one of {', '.join(FORMATS)}"
        source = resolve_source(Path(path))
        if source is None:
            return f"error: {path} not found (a run.log file or a reports directory)"
        text = source.read_text(encoding="utf-8", errors="replace")
        d = digest_text(text, str(source))
        if format == "json":
            return digest_json(d)
        if format == "xml":
            return digest_xml(d)
        return _cap(digest_render(d))

    @tool
    def journal_show(work: str = "") -> str:
        """Append-only journal of landed works, pointwise (read-only). `work`
        filters to one work slug (e.g. w-fix-x); empty shows all events. Each
        line is one event: kind, work, time, and the key fields."""
        path = root / "journal.toml"
        if not path.exists():
            return "journal: no journal.toml"
        events = parse(path.read_text(encoding="utf-8"))
        if work:
            events = [e for e in events if e.get("work") == work or e.get("slice") == work]
        if not events:
            return "journal: no events" + (f" for {work}" if work else "")
        return _cap("\n".join(summarize(e) for e in events))

    def _modelinfo(fmt: str, payload: dict, render_text) -> str:
        if fmt not in ("text", "json"):
            return "error: format must be one of text, json"
        if fmt == "json":
            import json

            return json.dumps(payload, ensure_ascii=False, indent=2)
        return _cap(render_text(payload))

    @tool
    def model_fields(model: str, format: str = "text") -> str:
        """Fields of an Odoo model with their type and declaring module, plus
        who inherits the model — static across modules, no Odoo runtime
        (read-only). Replaces grep across modules for a field's origin."""
        return _modelinfo(format, modelinfo.model_fields(root, model), modelinfo.render_model_fields_text)

    @tool
    def xmlid(name: str, format: str = "text") -> str:
        """Where an XML id (record, menuitem, template, view) is defined and who
        inherits it (read-only). `name` is `module.id` or a bare id searched
        across every module."""
        return _modelinfo(format, modelinfo.xmlid(root, name), modelinfo.render_xmlid_text)

    @tool
    def tests(module: str, format: str = "text") -> str:
        """Test files of a module with their classes and methods (read-only) —
        helps pick the test for a scenario or a change. The story's declared
        tests are already in docs_query (--part scenarios)."""
        return _modelinfo(format, modelinfo.module_tests(root, module), modelinfo.render_tests_text)

    @tool
    def docs_check() -> str:
        """Validate docs as code — the same as `pydacc docs check` (read-only):
        schema, refs, supersedes graph, stories, menu/test resolution and the
        help-export freshness. The result is cached until the tree changes, so
        repeat calls are instant; the first call is one full validation."""
        problems, soft = check_snapshot.check()
        lines = [f"docs check: {'fresh' if not problems else f'{len(problems)} problem(s)'}"]
        lines += [f"  {p}" for p in problems]
        lines += [f"  warning: {w}" for w in soft]
        return _cap("\n".join(lines))

    @tool
    def req_diff(format: str = "text") -> str:
        """Docs/code drift: requirements still PLANNED whose declared models
        already exist in code (read-only). Superseded docs are skipped."""
        return _modelinfo(format, readiness.stale_impl(root), readiness.render_stale_impl_text)

    @tool
    def coverage(format: str = "text") -> str:
        """Module → artifact matrix: contract (__rfc__.py), rfc/plan/story/user
        docs and tests, one line per module (read-only)."""
        return _modelinfo(format, readiness.coverage(root), readiness.render_coverage_text)

    @tool
    def stats(format: str = "text") -> str:
        """Per module: LOC (product vs tests, docs-as-code excluded), test
        files/classes/methods (read-only). Static, no Odoo runtime."""
        return _modelinfo(format, readiness.stats(root), readiness.render_stats_text)

    @tool
    def history(days: int = 30, format: str = "text") -> str:
        """Journal summary for the last N days: works per day, tempo, recent
        works (read-only). Gate durations are not in the journal — that lives
        in the project's reports."""
        return _modelinfo(format, readiness.history(root, days), readiness.render_history_text)

    # Project-specific read-only tools declared in pydacc.toml (`[[mcp-tools]]`).
    _register_config_tools(server, root, load_mcp_tools(root))

    return server


def main() -> int:
    build_server(Path.cwd()).run("stdio")
    return 0
