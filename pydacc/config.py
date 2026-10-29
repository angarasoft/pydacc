"""Per-project gate catalog from pydacc.toml."""

from __future__ import annotations

import keyword
import re
import tomllib
from pathlib import Path

from .gate import Check

_IDENT = re.compile(r"^[a-z][a-z0-9_]*$")


def _load(root: Path) -> dict | None:
    path = root / "pydacc.toml"
    if not path.exists():
        return None
    return tomllib.loads(path.read_text(encoding="utf-8"))


def load_checks(root: Path) -> list[Check] | None:
    """Read `[[checks]]` from pydacc.toml; None when the file is absent."""
    data = _load(root)
    if data is None:
        return None
    checks = []
    for entry in data.get("checks", []):
        checks.append(
            Check(
                name=str(entry["name"]),
                command=[str(c) for c in entry["command"]],
                snapshot=bool(entry.get("snapshot", False)),
            )
        )
    return checks


def load_snapshot_links(root: Path) -> list[str]:
    """`[snapshot] link = [...]`: untracked paths symlinked into the index snapshot."""
    data = _load(root) or {}
    return [str(p) for p in data.get("snapshot", {}).get("link", [])]


def load_mcp_tools(root: Path) -> list[dict]:
    """Read `[[mcp-tools]]` from pydacc.toml: project-specific read-only MCP
    tools the channel serves alongside the built-ins.

    Each entry: ``name`` (snake_case identifier), ``description``, ``command``
    (argv list with ``{param}`` placeholders, no shell) and optional ``params``
    (name → description; every param is a required string). The command runs in
    the project root and its stdout is the tool answer — the project owns the
    tool, pydacc only wires it (the same trust boundary as the gate catalog).
    """
    data = _load(root) or {}
    tools = []
    for entry in data.get("mcp-tools", []):
        name = str(entry["name"])
        if not _IDENT.match(name) or keyword.iskeyword(name):
            raise ValueError(f"mcp-tool name {name!r} is not a snake_case identifier")
        params = {str(k): str(v) for k, v in entry.get("params", {}).items()}
        for p in params:
            if not _IDENT.match(p) or keyword.iskeyword(p):
                raise ValueError(f"mcp-tool {name!r}: param {p!r} is not a snake_case identifier")
        tools.append(
            {
                "name": name,
                "description": str(entry.get("description", "")),
                "command": [str(c) for c in entry["command"]],
                "params": params,
            }
        )
    return tools
