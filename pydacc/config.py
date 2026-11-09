"""Per-project gate catalog from pydacc.toml."""

from __future__ import annotations

import keyword
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .gate import Check
from .odoo.domains import DEFAULT_DOMAIN_PATTERNS, PATTERN_CLASSES
from .spec import DEFAULT_DATA_CLASSES, GENERAL_CLASS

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


STORY_ROLE_MODES = ("off", "warn", "error")
REQUIRE_ACCESS_MODES = ("off", "warn", "error")


@dataclass(frozen=True)
class RolesConfig:
    """``[roles]`` of pydacc.toml: where the project keeps what pydacc cannot know.

    ``snapshots`` — directory of the per-role access snapshots (relative to the
    root); without it snapshots are not checked. ``zone_model`` / ``zone_field`` —
    the model whose records are the zones a role may hold and the field with the
    code (without it zone codes are not checked). ``skip_layers`` — layers of
    ``addons/`` that are not part of the product (tests): neither read for access
    data nor required to be in roles. ``external_groups`` — groups of modules
    outside ``addons/`` a role may reference, with what each implies (the groups
    of ``base`` are built in). ``story_role`` — whether a story's ``role`` must be
    a role key: ``off`` (default, while stories carry free text), ``warn``, ``error``.

    The access contract of rfc/plan documents (``access=``): ``require_access`` —
    whether an in-flight decision (DRAFT/ACCEPTED, planned or in progress) must
    have an «Доступ» section or ``no_access(reason)``: ``off`` (default), ``warn``,
    ``error``. ``data_classes`` — the classes of data ``sees`` and ``data_class``
    may use (``general`` always among them). ``domains`` — which classes of
    records an ``ir.access`` domain leaf means: ``{class: [fnmatch patterns of the
    leaf's field path]}`` for ``own``, ``subordinates_today``, ``participant``,
    ``company`` (the default maps ``is_subordinate_today``); a class named here
    replaces its default patterns.
    """

    snapshots: str | None = None
    zone_model: str | None = None
    zone_field: str = "code"
    skip_layers: tuple[str, ...] = ()
    external_groups: dict[str, tuple[str, ...]] = field(default_factory=dict, hash=False)
    story_role: str = "off"
    require_access: str = "off"
    data_classes: tuple[str, ...] = DEFAULT_DATA_CLASSES
    domains: dict[str, tuple[str, ...]] = field(
        default_factory=lambda: dict(DEFAULT_DOMAIN_PATTERNS), hash=False
    )


def load_roles_config(root: Path) -> RolesConfig:
    """Read ``[roles]`` from pydacc.toml; defaults when absent. Raises ValueError
    on a malformed value (``docs check`` reports it)."""
    section = (_load(root) or {}).get("roles", {})
    if not isinstance(section, dict):
        raise ValueError("[roles] must be a table")

    def text(name: str, default: str | None) -> str | None:
        value = section.get(name, default)
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError(f"[roles] {name} must be a non-empty string")
        return value

    snapshots = text("snapshots", None)
    if snapshots is not None and (Path(snapshots).is_absolute() or ".." in Path(snapshots).parts):
        raise ValueError("[roles] snapshots must be a path inside the project")
    layers = section.get("skip_layers", [])
    if not isinstance(layers, list) or not all(isinstance(x, str) for x in layers):
        raise ValueError("[roles] skip_layers must be a list of strings")
    external = section.get("external_groups", {})
    if not isinstance(external, dict) or not all(
        isinstance(v, list) and all(isinstance(x, str) for x in v) for v in external.values()
    ):
        raise ValueError("[roles.external_groups] must map a group to a list of groups it implies")
    mode = text("story_role", "off")
    if mode not in STORY_ROLE_MODES:
        raise ValueError(f"[roles] story_role must be one of {', '.join(STORY_ROLE_MODES)}")
    require = text("require_access", "off")
    if require not in REQUIRE_ACCESS_MODES:
        raise ValueError(f"[roles] require_access must be one of {', '.join(REQUIRE_ACCESS_MODES)}")
    classes = section.get("data_classes", list(DEFAULT_DATA_CLASSES))
    if (not isinstance(classes, list) or not classes
            or not all(isinstance(x, str) and x.strip() for x in classes)):
        raise ValueError("[roles] data_classes must be a list of non-empty strings")
    if GENERAL_CLASS not in classes or len(set(classes)) != len(classes):
        raise ValueError(f"[roles] data_classes must include {GENERAL_CLASS!r} once and no class twice")
    domains = dict(DEFAULT_DOMAIN_PATTERNS)
    table = section.get("domains", {})
    if not isinstance(table, dict):
        raise ValueError("[roles.domains] must be a table")
    for name, patterns in table.items():
        if name not in PATTERN_CLASSES:
            raise ValueError(f"[roles.domains] {name!r}: use one of {', '.join(PATTERN_CLASSES)}")
        if not isinstance(patterns, list) or not all(isinstance(x, str) and x.strip() for x in patterns):
            raise ValueError(f"[roles.domains] {name} must be a list of field-path patterns")
        domains[name] = tuple(patterns)
    return RolesConfig(
        snapshots=snapshots,
        zone_model=text("zone_model", None),
        zone_field=text("zone_field", "code") or "code",
        skip_layers=tuple(layers),
        external_groups={k: tuple(v) for k, v in external.items()},
        story_role=mode,
        require_access=require,
        data_classes=tuple(classes),
        domains=domains,
    )
