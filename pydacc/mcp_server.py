"""MCP transport for the channel tools — optional extra ``pydacc[mcp]``.

The tool contracts live in the regular modules (access, query, odoo.digest);
this module only adapts them to the Model Context Protocol over stdio through
the official SDK. The base install stays dependency-free: without the extra
the command explains how to enable it. Every tool is read-only — the mutating
commands (``pydacc commit``) stay in the CLI.
"""

from __future__ import annotations

import sys
from pathlib import Path

from .access import map_, refs_, where_
from .odoo.digest import (
    digest_text,
    render_json as digest_json,
    render_text as digest_render,
    render_xml as digest_xml,
    resolve_source,
)
from .query import QueryError, render_text as query_text, render_xml as query_xml, run_query

MISSING = "pydacc mcp: the MCP SDK is not installed — pip install 'pydacc[mcp]'"
FORMATS = ("text", "json", "xml")


def _require_sdk():
    try:
        from mcp.server.mcpserver import MCPServer
    except ImportError as exc:
        print(MISSING, file=sys.stderr)
        raise SystemExit(2) from exc
    return MCPServer


def build_server(root: Path):
    """A read-only MCP server over the channel tools of this project tree."""
    server = _require_sdk()("pydacc")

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
        return map_(root, format, addons_only=not all)

    @tool
    def where(file: str) -> str:
        """What introspection knows about a Python file: the models it defines,
        their _inherit and fields (read-only). `file` is a path relative to the
        project root (or a suffix of one)."""
        return where_(root, file)

    @tool
    def refs(term: str) -> str:
        """Where a term appears in the project sources, as `file:line` (read-only)."""
        return refs_(root, term)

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
    ) -> str:
        """Point query over the docs registry — the answer, not the document
        (read-only). A decision card (`part=card`, the default) carries the
        computed status including supersedes; `part` is one of:
        card, status, summary, invariants, open-questions, requirements,
        sections (rfc/plan/user) or scenarios, steps, implements (stories).
        `req=IDENT` returns one requirement in full (what/why/affects/used_in),
        searched across modules. With `part=requirements`, `priority` (P0–P2)
        and `implementation` (planned/in_progress/implemented/obsolete) filter
        — e.g. the P0-not-implemented backlog. Without `module` the query runs
        across every module. `format`: text (default, compact), json, xml
        (self-describing tags — the most robust for deep answers)."""
        if format not in FORMATS:
            return f"error: format must be one of {', '.join(FORMATS)}"
        try:
            payload = run_query(
                root, module=module, kind=kind, ident=ident, part=part,
                req=req, priority=priority, implementation=implementation,
            )
        except QueryError as exc:
            return f"error: {exc}"
        if format == "json":
            import json

            return json.dumps(payload, ensure_ascii=False, indent=2)
        if format == "xml":
            return query_xml(payload, "req" if req is not None else part)
        return query_text(payload, req if req is not None else part)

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
        return digest_render(d)

    return server


def main() -> int:
    build_server(Path.cwd()).run("stdio")
    return 0
