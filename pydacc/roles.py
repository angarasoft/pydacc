"""Roles registry: who is who in the product and what the rules give them.

A module declares its roles in ``addons/<layer>/<module>/security/roles.py``
(``ROLES`` and ``TECHNICAL``, :mod:`pydacc.spec`); Odoo never imports the file.
A module that depends on the declaring one supplements a role with
``role(key, extends=True, groups=…)`` — the same superposition as user stories.

This module loads and composes the declarations, checks them against the access
data of the project (:mod:`pydacc.odoo.access`: groups, ``ir.access.csv``, menus)
and answers the registry queries. Snapshots of the computed access live in
:mod:`pydacc.roles_snapshot`. What is project knowledge — which zone model, which
layers are tests, where snapshots live — comes from ``[roles]`` in pydacc.toml.
"""

from __future__ import annotations

import importlib.util
import os
import re
from dataclasses import dataclass, field, replace
from functools import cached_property
from pathlib import Path

from .config import RolesConfig, load_roles_config
from .odoo.access import OPS, AccessModel, build
from .spec import Role, Technical, Zone
from .stories import ModuleInfo, dependency_order, depends_closure, modules

ROLES_DIRNAME = "security"
ROLES_FILENAME = "roles.py"
KEY_RE = re.compile(r"^[a-z][a-z0-9_]*$")
GROUP_RE = re.compile(r"^[a-z_][a-z0-9_]*\.[A-Za-z0-9_]+$")
_USE_SUFFIXES = {".py", ".xml", ".js"}
_USE_SKIP_DIRS = {"tests", "rfc", "plan", "stories", "docs", "static", "__pycache__", "migrations", "i18n"}


# --------------------------------------------------------------------------
# Discovery and loading


@dataclass(frozen=True)
class RolesFile:
    path: Path
    layer: str
    module: str
    rel: str


def discover_roles(
    root: Path, skip_layers: tuple[str, ...] | list[str] = (), filename: str = ROLES_FILENAME,
) -> list[RolesFile]:
    """Every ``addons/<layer>/<module>/security/roles.py`` (layers in ``skip_layers``
    excluded); ``filename`` finds its neighbour ``data.py`` the same way."""
    found: list[RolesFile] = []
    addons = root / "addons"
    if not addons.is_dir():
        return found
    for layer_dir in sorted(p for p in addons.iterdir() if p.is_dir()):
        if layer_dir.name in skip_layers:
            continue
        for mod_dir in sorted(p for p in layer_dir.iterdir() if p.is_dir()):
            path = mod_dir / ROLES_DIRNAME / filename
            if path.is_file():
                found.append(RolesFile(path, layer_dir.name, mod_dir.name, path.relative_to(root).as_posix()))
    return found


def load_roles_file(f: RolesFile) -> tuple[list[Role], list[Technical]]:
    """Execute a roles file (compiled from source, never from a bytecode cache)
    and return its ``ROLES`` and ``TECHNICAL`` stamped with the module."""
    spec = importlib.util.spec_from_file_location(f"pydacc_roles_{f.layer}_{f.module}", f.path)
    if spec is None:
        raise ImportError(f"cannot load {f.rel}")
    module = importlib.util.module_from_spec(spec)
    exec(compile(f.path.read_text(encoding="utf-8"), str(f.path), "exec"), module.__dict__)
    roles = getattr(module, "ROLES", None)
    tech = getattr(module, "TECHNICAL", None)
    if roles is None and tech is None:
        raise ValueError("defines neither ROLES nor TECHNICAL")
    roles, tech = list(roles or ()), list(tech or ())
    for r in roles:
        if not isinstance(r, Role):
            raise TypeError(f"ROLES must contain role(…), got {type(r).__name__}")
    for t in tech:
        if not isinstance(t, Technical):
            raise TypeError(f"TECHNICAL must contain technical(…), got {type(t).__name__}")
    return [replace(r, module=f.module) for r in roles], [replace(t, module=f.module) for t in tech]


# --------------------------------------------------------------------------
# Composition


@dataclass(frozen=True)
class Decl:
    """One ``role(...)`` as written, with where it was written."""

    module: str
    rel: str
    role: Role


@dataclass(frozen=True)
class ComposedRole:
    key: str
    module: str                       # the module that declares the base role
    rel: str                          # its roles file
    title: str
    who: str
    kind: str
    companies: str
    groups: tuple[str, ...]           # own groups, then the supplements'
    includes: tuple[str, ...]
    zones: tuple[Zone, ...]
    modules: tuple[str, ...]          # base module, then supplementing modules
    decls: tuple[Decl, ...]


@dataclass
class RoleSet:
    roles: dict[str, ComposedRole] = field(default_factory=dict)
    technical: dict[str, Technical] = field(default_factory=dict)
    technical_rel: dict[str, str] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    mods: dict[str, ModuleInfo] = field(default_factory=dict)

    def included(self, key: str) -> list[str]:
        """Roles whose rights ``key`` includes, transitively (sorted, without ``key``)."""
        seen: set[str] = set()
        stack = list(self.roles[key].includes) if key in self.roles else []
        while stack:
            k = stack.pop()
            if k in seen or k not in self.roles:
                continue
            seen.add(k)
            stack.extend(self.roles[k].includes)
        seen.discard(key)
        return sorted(seen)

    def effective_groups(self, key: str) -> tuple[str, ...]:
        """Groups of the role and of every role it includes (sorted, unique)."""
        groups = set(self.roles[key].groups)
        for k in self.included(key):
            groups.update(self.roles[k].groups)
        return tuple(sorted(groups))

    def direct_groups(self) -> set[str]:
        """Every group some role names (directly)."""
        return {g for r in self.roles.values() for g in r.groups}


def _module_ok(mods: dict[str, ModuleInfo], decl_module: str, target_module: str) -> bool:
    """A declaration in ``decl_module`` may use things of itself, its dependencies
    and ``base`` (every module depends on it, listed or not)."""
    return (
        target_module in (decl_module, "base") or target_module in depends_closure(mods, decl_module)
    )


def compose_roles(
    loaded: list[tuple[RolesFile, list[Role], list[Technical]]],
    mods: dict[str, ModuleInfo],
) -> RoleSet:
    """Compose the declarations of every module into roles; structural problems
    (duplicates, broken supplements, includes, group modules) are collected."""
    rs = RoleSet(mods=mods)
    problems = rs.problems
    rank = {m: i for i, m in enumerate(dependency_order(mods, set(mods)))}
    decls: dict[str, list[Decl]] = {}
    for f, roles, tech in loaded:
        for r in roles:
            decls.setdefault(r.key, []).append(Decl(f.module, f.rel, r))
        for t in tech:
            _technical(rs, f, t)

    for key in sorted(decls):
        ds = decls[key]
        if not KEY_RE.match(key):
            problems.append(f"{ds[0].rel}: role key {key!r} must be snake_case (a-z, 0-9, _)")
            continue
        bases = [d for d in ds if not d.role.extends]
        exts = sorted((d for d in ds if d.role.extends), key=lambda d: (rank.get(d.module, 0), d.module))
        if len(bases) > 1:
            where = ", ".join(f"{d.module}" for d in bases)
            problems.append(f"{bases[1].rel}: role {key!r} is declared more than once (modules {where}); "
                            "a module that depends on the first supplements it with extends=True")
        if not bases:
            for d in exts:
                problems.append(f"{d.rel}: role {key!r}: extends=True but no module declares the role")
            continue
        base = bases[0]
        problems += _base_problems(base)
        good_exts = []
        for d in exts:
            issues = _ext_problems(mods, base, d)
            problems += issues
            if not issues:
                good_exts.append(d)
        used = [base, *good_exts]
        groups = _unique(g for d in used for g in d.role.groups)
        includes = _unique(i for d in used for i in d.role.includes)
        zones = _unique(z for d in used for z in d.role.zones)
        problems += _zone_problems(key, base.rel, zones)
        rs.roles[key] = ComposedRole(
            key=key, module=base.module, rel=base.rel, title=base.role.title, who=base.role.who,
            kind=base.role.kind, companies=base.role.companies,
            groups=groups, includes=includes, zones=zones,
            modules=tuple(d.module for d in used), decls=tuple(used),
        )

    for key, composed in sorted(rs.roles.items()):
        for d in composed.decls:
            problems += _decl_problems(rs, key, d)
    problems += _cycle_problems(rs)
    return rs


def _unique(items) -> tuple:
    out: list = []
    for item in items:
        if item not in out:
            out.append(item)
    return tuple(out)


def _technical(rs: RoleSet, f: RolesFile, t: Technical) -> None:
    label = f"{f.rel}: technical {t.group!r}"
    if not GROUP_RE.match(t.group):
        rs.problems.append(f"{label}: expected a full group id module.group_x")
        return
    if not t.reason.strip():
        rs.problems.append(f"{label}: empty reason (say why no role grants it)")
    if t.group in rs.technical:
        rs.problems.append(f"{label}: declared twice (also in {rs.technical_rel[t.group]})")
        return
    module = t.group.partition(".")[0]
    if not _module_ok(rs.mods, f.module, module):
        rs.problems.append(f"{label}: module {module!r} is not {f.module!r} or one of its dependencies")
    rs.technical[t.group] = t
    rs.technical_rel[t.group] = f.rel


def _base_problems(d: Decl) -> list[str]:
    label = f"{d.rel}: role {d.role.key!r}"
    out = []
    for name in ("title", "who"):
        if not getattr(d.role, name).strip():
            out.append(f"{label}: empty {name!r}")
    if not (d.role.groups or d.role.zones or d.role.includes):
        out.append(f"{label}: grants nothing (needs groups, includes or zones)")
    return out


def _ext_problems(mods: dict[str, ModuleInfo], base: Decl, d: Decl) -> list[str]:
    label = f"{d.rel}: role {d.role.key!r} (extends)"
    out = []
    if d.module == base.module:
        out.append(f"{label}: must supplement a role of another module — add it to the base declaration")
    elif base.module not in depends_closure(mods, d.module):
        out.append(f"{label}: module {base.module!r} (declares the role) is not in the depends closure of {d.module!r}")
    for name in ("title", "who", "kind", "companies"):
        if getattr(d.role, name):
            out.append(f"{label}: must not set {name!r} (taken from the base declaration)")
    return out


def _zone_problems(key: str, rel: str, zones: tuple[Zone, ...]) -> list[str]:
    out, seen = [], {}
    for z in zones:
        if not z.code.strip() or not z.level.strip():
            out.append(f"{rel}: role {key!r}: zone with empty code or level")
        elif seen.setdefault(z.code, z.level) != z.level:
            out.append(f"{rel}: role {key!r}: zone {z.code!r} has two levels ({seen[z.code]!r}, {z.level!r})")
    return out


def _decl_problems(rs: RoleSet, key: str, d: Decl) -> list[str]:
    """groups and includes of one declaration, against the module that wrote it."""
    out = []
    label = f"{d.rel}: role {key!r}"
    for g in d.role.groups:
        if not GROUP_RE.match(g):
            out.append(f"{label}: group {g!r}: expected a full id module.group_x")
        elif not _module_ok(rs.mods, d.module, g.partition(".")[0]):
            out.append(f"{label}: group {g}: module {g.partition('.')[0]!r} is not {d.module!r} or one of its dependencies")
    for inc in d.role.includes:
        target = rs.roles.get(inc)
        if target is None:
            out.append(f"{label}: includes unknown role {inc!r}")
        elif inc == key:
            out.append(f"{label}: includes itself")
        elif not _module_ok(rs.mods, d.module, target.module):
            out.append(f"{label}: includes {inc!r}, declared in {target.module!r}, "
                       f"which {d.module!r} does not depend on")
    return out


def _cycle_problems(rs: RoleSet) -> list[str]:
    out, reported = [], set()
    for start in sorted(rs.roles):
        stack = [(start, [start])]
        while stack:
            node, path = stack.pop()
            for nxt in rs.roles[node].includes:
                if nxt == start and len(path) > 1:
                    cycle = frozenset(path)
                    if cycle not in reported:
                        reported.add(cycle)
                        out.append(f"{rs.roles[start].rel}: includes cycle: " + " -> ".join([*path, start]))
                elif nxt in rs.roles and nxt not in path:
                    stack.append((nxt, [*path, nxt]))
    return out


# --------------------------------------------------------------------------
# Loading the whole project


@dataclass
class RoleModel:
    """Everything the registry answers from: config, composed roles and — built
    on first use, it reads every module's data files — the access data."""

    cfg: RolesConfig
    rs: RoleSet
    root: Path

    @cached_property
    def access(self) -> AccessModel:
        return build(
            self.root, skip_layers=self.cfg.skip_layers, external_groups=self.cfg.external_groups,
            zone_model=self.cfg.zone_model, zone_field=self.cfg.zone_field,
        )

    @property
    def problems(self) -> list[str]:
        return [*self.rs.problems, *self.access.problems]


def load_role_set(root: Path, cfg: RolesConfig) -> RoleSet | None:
    """Compose every roles file; ``None`` when the project declares no roles."""
    files = discover_roles(root, cfg.skip_layers)
    if not files:
        return None
    mods, mod_problems = modules(root)
    loaded: list[tuple[RolesFile, list[Role], list[Technical]]] = []
    load_problems: list[str] = []
    for f in files:
        try:
            roles, tech = load_roles_file(f)
        except Exception as exc:  # noqa: BLE001 — report, don't crash
            load_problems.append(f"{f.rel}: {exc}")
            continue
        loaded.append((f, roles, tech))
    rs = compose_roles(loaded, mods)
    rs.problems[:0] = [*mod_problems, *load_problems]
    return rs


def load_role_model(root: Path, cfg: RolesConfig | None = None) -> RoleModel | None:
    """Roles plus the (lazily computed) access data; ``None`` when no roles are declared."""
    cfg = cfg or load_roles_config(root)
    rs = load_role_set(root, cfg)
    return None if rs is None else RoleModel(cfg, rs, root)


class RoleCache:
    """A long-lived process (the MCP server) builds the role model once and
    rebuilds it when the files it was computed from change."""

    def __init__(self, root: Path):
        self._root = root
        self._key: str | None = None
        self._model: RoleModel | None = None

    def get(self) -> RoleModel | None:
        from .snapshot import tree_fingerprint

        key = tree_fingerprint(self._root)
        if self._key != key:
            self._model = load_role_model(self._root)
            self._key = key
        return self._model


# --------------------------------------------------------------------------
# Checks (`pydacc docs check`)


def _uses(model: RoleModel) -> dict[str, int]:
    """How many lines of the product's code, views and data use each project group
    (its own definition, ``implied_ids`` lines, access rows, tests, docs and
    the roles file do not count)."""
    access, root = model.access, model.root
    groups = {g.id: g for g in access.groups.values() if g.module}
    counts = {gid: 0 for gid in groups}
    patterns = {
        gid: (re.compile(r"(?<![\w.])(?:" + re.escape(g.module) + r"\.)?" + re.escape(gid.partition(".")[2]) + r"(?!\w)"),
              re.compile(r"(?<![\w.])" + re.escape(gid) + r"(?!\w)"), g.module)
        for gid, g in groups.items()
    }
    for name, info in sorted(access.modules.items()):
        for dirpath, dirnames, filenames in os.walk(info.path):
            dirnames[:] = sorted(d for d in dirnames if d not in _USE_SKIP_DIRS)
            for fname in sorted(filenames):
                path = Path(dirpath) / fname
                if path.suffix not in _USE_SUFFIXES or fname == ROLES_FILENAME:
                    continue
                try:
                    text = path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
                for gid, (bare, full, module) in patterns.items():
                    token = gid.partition(".")[2]
                    if token not in text:
                        continue
                    rx = bare if name == module else full
                    for line in text.splitlines():
                        if rx.search(line) and "implied_ids" not in line and "implied_by_ids" not in line \
                                and 'model="res.groups"' not in line:
                            counts[gid] += 1
    return counts


def _group_problems(model: RoleModel) -> tuple[list[str], list[str]]:
    rs, access = model.rs, model.access
    hard: list[str] = []
    soft: list[str] = []
    covered = rs.direct_groups() | set(rs.technical)
    for gid, g in sorted(access.groups.items()):
        if g.module and gid not in covered:
            hard.append(f"{g.where}: group {gid} is in no role and not declared technical "
                        "(add it to a role in security/roles.py or to TECHNICAL with a reason)")
    for key, role in sorted(rs.roles.items()):
        for d in role.decls:
            for gid in d.role.groups:
                if GROUP_RE.match(gid) and gid not in access.groups:
                    hard.append(f"{d.rel}: role {key!r}: unknown group {gid}")
    for gid, t in sorted(rs.technical.items()):
        if GROUP_RE.match(gid) and gid not in access.groups:
            hard.append(f"{rs.technical_rel[gid]}: technical {gid!r}: unknown group")
    for gid in sorted(set(rs.technical) & rs.direct_groups()):
        soft.append(f"{rs.technical_rel[gid]}: group {gid} is declared technical but a role names it — drop the declaration")
    return hard, soft


def _zone_problems_vs_data(model: RoleModel) -> list[str]:
    cfg, access = model.cfg, model.access
    if not cfg.zone_model:
        return []
    out = []
    for key, role in sorted(model.rs.roles.items()):
        for z in role.zones:
            if z.code and z.code not in access.zone_codes:
                out.append(f"{role.rel}: role {key!r}: unknown zone {z.code!r} "
                           f"(no record of {cfg.zone_model} with {cfg.zone_field}={z.code!r})")
    return out


def _dead_and_bare(model: RoleModel) -> list[str]:
    """Soft: groups nobody checks and no ACL row names; project models without any row."""
    access = model.access
    soft: list[str] = []
    with_rows = {r.group for r in access.rows if r.group}
    uses = _uses(model)
    for gid, g in sorted(access.groups.items()):
        if g.module and gid not in with_rows and uses.get(gid, 0) == 0:
            soft.append(f"{g.where}: group {gid} has no access rows and no use in code, views or data — dead?")
    modeled = {r.model for r in access.rows}
    for name, m in sorted(access.models.items()):
        if not m.abstract and not m.transient and name not in modeled:
            soft.append(f"{m.where}: model {name} has no access rows (nobody can read it)")
    return soft


def _story_role_problems(model: RoleModel) -> tuple[list[str], list[str]]:
    mode = model.cfg.story_role
    if mode == "off":
        return [], []
    from .docs import loaded_stories

    stories, _ = loaded_stories(model.root)
    out = []
    for key in sorted(stories):
        loc, story = stories[key]
        if story.extends is None and story.role and story.role not in model.rs.roles:
            out.append(f"{loc.rel}: story role {story.role!r} is not a role key of the registry")
    return (out, []) if mode == "error" else ([], out)


def roles_check(root: Path) -> tuple[list[str], list[str]]:
    """(hard problems, soft warnings) of the roles registry and of the access contract
    written in the documents (:mod:`pydacc.contract`); ``([], [])`` when the project
    declares no roles and no document has an «Доступ» section."""
    try:
        cfg = load_roles_config(root)
    except ValueError as exc:
        return [f"pydacc.toml: {exc}"], []
    from .contract import contract_check

    if not discover_roles(root, cfg.skip_layers):
        return contract_check(root, cfg, None)     # no registry: only a contract written in a document speaks
    model = load_role_model(root, cfg)
    if model is None:
        return [], []
    hard = list(model.problems)
    soft: list[str] = []
    g_hard, g_soft = _group_problems(model)
    hard += g_hard
    soft += g_soft
    hard += _zone_problems_vs_data(model)
    s_hard, s_soft = _story_role_problems(model)
    hard += s_hard
    soft += s_soft
    soft += _dead_and_bare(model)
    if cfg.snapshots and not model.problems:
        from .roles_snapshot import snapshot_problems

        hard += snapshot_problems(model)
    c_hard, c_soft = contract_check(root, cfg, model)
    return hard + c_hard, soft + c_soft


# --------------------------------------------------------------------------
# Queries (`docs query --kind role`, MCP `role_access`)

ROLE_PARTS = ("card", "groups", "matrix", "menus")


def domain_groups(domains: dict[str, list[str]]) -> list[tuple[str, list[str]]]:
    """Operations that share the same domain alternatives, written together
    (``[("cru", ["[…]"]), ("d", ["[…]"])]``), in the order of their first operation."""
    grouped: dict[tuple[str, ...], str] = {}
    for op in OPS:
        if op in domains:
            key = tuple(domains[op])
            grouped[key] = grouped.get(key, "") + op
    return [(ops, list(alts)) for alts, ops in grouped.items()]


def format_domains(domains: dict[str, list[str]], sep: str = "  ") -> str:
    return "".join(f"{sep}{ops}={' OR '.join(alts)}" for ops, alts in domain_groups(domains))


def _closure_of(model: RoleModel, key: str) -> frozenset[str]:
    return model.access.closure(model.rs.effective_groups(key))


def role_models(model: RoleModel, key: str) -> list[dict]:
    """The access of a role: one entry per model, ``ops`` in crud order and the
    domains (alternatives, OR) of the ops that have one."""
    matrix = model.access.matrix(_closure_of(model, key))
    out = []
    for name in sorted(matrix):
        per_op = matrix[name]
        out.append({
            "model": name,
            "ops": "".join(op for op in OPS if op in per_op),
            "domains": {op: sorted(per_op[op]) for op in OPS if op in per_op and per_op[op] is not None},
        })
    return out


def role_menus(model: RoleModel, key: str) -> list[str]:
    closure = _closure_of(model, key)
    return model.access.visible_menus(closure, model.access.matrix(closure))


def _role_card(role: ComposedRole) -> dict:
    return {
        "type": "role",
        "part": "card",
        "key": f"{role.module}::role/{role.key}",
        "ident": role.key,
        "path": role.rel,
        "module": role.module,
        "title": role.title,
        "who": role.who,
        "kind": role.kind,
        "companies": role.companies,
        "groups": list(role.groups),
        "includes": list(role.includes),
        "zones": [{"code": z.code, "level": z.level} for z in role.zones],
        "extended_by": list(role.modules[1:]),
    }


def role_payload(model: RoleModel, key: str, part: str) -> dict:
    role = model.rs.roles[key]
    head = {"type": "role", "part": part, "key": f"{role.module}::role/{key}", "ident": key}
    if part == "card":
        return _role_card(role)
    if part == "groups":
        direct = model.rs.effective_groups(key)
        return {
            **head,
            "groups": [
                {"group": g, "implied": sorted(model.access.closure([g]) - {g})} for g in direct
            ],
        }
    if part == "matrix":
        return {**head, "models": role_models(model, key)}
    return {**head, "menus": role_menus(model, key)}   # menus


def model_payload(model: RoleModel, name: str, keys: list[str]) -> list[dict]:
    """Who can do what on one model: every role with any access, then the restrictions."""
    out = []
    for key in keys:
        per_op = model.access.matrix(_closure_of(model, key)).get(name)
        if per_op:
            role = model.rs.roles[key]
            out.append({
                "type": "role", "part": "model", "key": f"{role.module}::role/{key}", "ident": key,
                "model": name,
                "ops": "".join(op for op in OPS if op in per_op),
                "domains": {op: sorted(per_op[op]) for op in OPS if op in per_op and per_op[op] is not None},
            })
    restrictions = model.access.restrictions().get(name)
    if restrictions:
        out.append({
            "type": "restrictions", "model": name,
            "restrictions": [{"domain": dom, "ops": "".join(ops)} for dom, ops in restrictions.items()],
        })
    return out


def select_roles(model: RoleModel, module: str | None, ident: str | None) -> list[str]:
    keys = [
        k for k, r in sorted(model.rs.roles.items())
        if (module is None or r.module == module) and (ident is None or k == ident)
    ]
    return keys


def render_role_text(payload: list[dict]) -> str:
    """Compact text of role payloads (each block names its ``part``)."""
    lines: list[str] = []
    for b in payload:
        part = b.get("part")
        if b["type"] == "restrictions":
            lines.append(f"restrictions on {b['model']} (everyone, AND):")
            lines += [f"  {r['domain'] or '(no domain)'}  [{r['ops']}]" for r in b["restrictions"]]
        elif part == "model":
            lines.append(f"{b['ident']}\t{b['ops']}{format_domains(b['domains'])}")
        elif part == "card":
            extra = f" · extended by {', '.join(b['extended_by'])}" if b["extended_by"] else ""
            lines.append(f"{b['key']} «{b['title']}» [{b['kind']}, {b['companies']} company]{extra}")
            lines.append(f"  {b['who']}")
            lines.append(f"  groups: {', '.join(b['groups']) or '-'}")
            if b["includes"]:
                lines.append(f"  includes: {', '.join(b['includes'])}")
            if b["zones"]:
                lines.append("  zones: " + ", ".join(f"{z['code']}({z['level']})" for z in b["zones"]))
            lines.append(f"  {b['path']}")
        elif part == "contract":
            from .contract import render_contract_text

            lines.append(render_contract_text(b))
        elif part == "groups":
            lines.append(f"{b['key']} · {len(b['groups'])} groups")
            lines += [f"  {g['group']} -> {' '.join(g['implied']) or '-'}" for g in b["groups"]]
        elif part == "matrix":
            lines.append(f"{b['key']} · {len(b['models'])} models")
            for m in b["models"]:
                lines.append(f"  {m['model']}\t{m['ops']}{format_domains(m['domains'])}")
        else:
            lines.append(f"{b['key']} · {len(b['menus'])} menus")
            lines += [f"  {m}" for m in b["menus"]]
    return "\n".join(lines)


def render_roles_md(model: RoleModel, keys: list[str]) -> str:
    """«Кто что может» for people: the roles, then per model which roles can
    create / read / update / delete (``*`` — only some records)."""
    rs = model.rs
    lines = [
        "# Кто что может", "",
        "Роли продукта и их права. Вычислено по группам, правилам доступа и меню проекта; "
        "условия на записи — `pydacc docs access --model <модель>`.", "",
        "## Роли", "",
        "| Роль | Название | Тип | Кто | Группы | Включает | Зоны | Предприятий |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for key in keys:
        r = rs.roles[key]
        zones = ", ".join(f"{z.code} ({z.level})" for z in r.zones)
        lines.append(
            f"| `{key}` | {r.title} | {r.kind} | {r.who} | {', '.join(f'`{g}`' for g in r.groups)} "
            f"| {', '.join(r.includes)} | {zones} | {r.companies} |"
        )
    table: dict[str, dict[str, list[str]]] = {}
    for key in keys:
        for name, per_op in model.access.matrix(_closure_of(model, key)).items():
            for op, doms in per_op.items():
                table.setdefault(name, {}).setdefault(op, []).append(key + ("" if doms is None else "*"))
    lines += [
        "", "## Права по моделям", "",
        "c — создание, r — чтение, u — правка, d — удаление; `*` — только часть записей.", "",
        "| Модель | c | r | u | d |", "|---|---|---|---|---|",
    ]
    for name in sorted(table):
        cells = [", ".join(table[name].get(op, [])) for op in OPS]
        lines.append(f"| `{name}` | " + " | ".join(cells) + " |")
    restrictions = model.access.restrictions()
    if restrictions:
        lines += ["", "## Ограничения для всех", "", "Правила без группы: действуют на всех и складываются по «И».", ""]
        for name, doms in restrictions.items():
            for dom, ops in doms.items():
                lines.append(f"- `{name}` [{''.join(ops)}]: `{dom or 'без условия'}`")
    return "\n".join(lines) + "\n"


def role_access(model: RoleModel, role: str | None, model_name: str | None) -> list[dict]:
    """The MCP ``role_access`` answer: one role (card + groups + matrix + menus),
    or one model across roles, or the role's access to that model."""
    if role is None and model_name is None:
        raise ValueError("give role=KEY, model=MODEL or both")
    if role is not None and role not in model.rs.roles:
        raise ValueError(f"unknown role {role!r}; roles: {', '.join(sorted(model.rs.roles))}")
    keys = [role] if role is not None else sorted(model.rs.roles)
    if model_name is not None:
        return model_payload(model, model_name, keys)
    return [role_payload(model, role, part) for part in ROLE_PARTS]   # type: ignore[arg-type]
