"""The access contract: what an rfc/plan document says a role may do, against the code.

A decision designs access BEFORE the code (``access=`` of :func:`pydacc.spec.rfc`
and :func:`pydacc.spec.plan`):

    access=(
        grant("hr_head", "hrm.leave", "cru", scope="company"),
        grant("hr_head", "hrm.leave", "action:approve", test="hrm_absents.tests.test_leave.LeaveCase.test_approve"),
        sees("hr_head", "hrm.employee", ("general", "pdn")),
    )

The *live* documents (DRAFT or ACCEPTED, not superseded) add up to the contract of
every role; a role also has the contract of the roles it ``includes``. ``docs check``
(when the project declares roles) compares it with the access the project's files
compute — the groups, ``ir.access.csv`` and its domains classified into scopes
(:mod:`pydacc.odoo.domains`):

- the code gives MORE than the contract — an operation no grant gives, a scope
  wider than the grants, a class of data no ``sees`` gives (the role reads a model
  with fields of that class) — is an error, ``WIDEN``;
- the code gives LESS — a grant or ``sees`` the code does not (yet) honour — is a
  warning, ``not implemented``;
- named actions are not computed: they need a ``test``, as does every grant with ``when``.

A model is *under contract* as soon as one live grant or sees names it; from then
on every role with access to it must be covered. A domain of a class the builder
does not know is an error, never a guess. ``[roles] require_access`` makes a
decision that is not done yet carry an «Доступ» section (or ``no_access(reason)``).
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass, field
from pathlib import Path

from .config import RolesConfig
from .data_classes import DataRegistry, discover_data, load_data_registry
from .docs import Key, Located, effective_status, loaded_docs
from .modelinfo import ModelIndex, model_index
from .odoo.access import OPS
from .odoo.domains import region_text, uncovered, widening
from .spec import GENERAL_CLASS, Doc, Grant, Implementation, NoAccess, Sees, Status
from .stories import _TestIndex, modules

LIVE = (Status.DRAFT, Status.ACCEPTED)
DONE = (Implementation.IMPLEMENTED, Implementation.OBSOLETE)
ELLIPSIS_AFTER = 6


# --------------------------------------------------------------------------
# The live entries


@dataclass(frozen=True)
class Item:
    """A grant or sees as written in a live document."""

    key: Key
    rel: str
    doc: Doc
    entry: Grant | Sees


def live_docs(docs: dict[Key, tuple[Located, Doc]], sb: dict[Key, list[Key]]) -> dict[Key, tuple[Located, Doc]]:
    """The documents whose word counts: DRAFT or ACCEPTED, not superseded."""
    return {k: v for k, v in sorted(docs.items()) if effective_status(v[1], k in sb) in LIVE}


def live_items(docs: dict[Key, tuple[Located, Doc]], sb: dict[Key, list[Key]]) -> list[Item]:
    return [
        Item(key, loc.rel, doc, entry)
        for key, (loc, doc) in live_docs(docs, sb).items()
        for entry in doc.access if isinstance(entry, (Grant, Sees))
    ]


@dataclass
class Effective:
    """The contract of one role: operations with their scopes, and classes of data, per model."""

    ops: dict[str, dict[str, set[str]]] = field(default_factory=dict)
    sees: dict[str, set[str]] = field(default_factory=dict)


def effective(items: list[Item], chain: set[str]) -> Effective:
    """What the role (and the roles it includes: ``chain``) is given, scopes of the same
    operation adding up."""
    eff = Effective()
    for item in items:
        e = item.entry
        if e.role not in chain:
            continue
        if isinstance(e, Grant):
            for op in e.ops:
                eff.ops.setdefault(e.model, {}).setdefault(op, set()).add(e.scope)
        else:
            eff.sees.setdefault(e.model, set()).update(e.data)
    return eff


def _plural(n: int, one: str, many: str) -> str:
    return one if n == 1 else many


def _list(names, limit: int = ELLIPSIS_AFTER) -> str:
    names = list(names)
    return ", ".join(names[:limit]) + (f", … (+{len(names) - limit})" if len(names) > limit else "")


# --------------------------------------------------------------------------
# docs check


def contract_check(root: Path, cfg: RolesConfig, model=None) -> tuple[list[str], list[str]]:
    """(hard problems, soft warnings) of the access contract. ``model`` is the
    :class:`pydacc.roles.RoleModel`, ``None`` when the project declares no roles.
    Costs one load of the docs when the project has no contract at all."""
    docs, sb, _ = loaded_docs(root)
    items = live_items(docs, sb)
    data_files = discover_data(root, cfg.skip_layers)
    if not items and not data_files and cfg.require_access == "off":
        return [], []
    hard: list[str] = []
    soft: list[str] = []
    if cfg.require_access != "off":
        found = _require(docs, sb, cfg.require_access)
        (hard if cfg.require_access == "error" else soft).extend(found)

    mods = model.rs.mods if model is not None else modules(root)[0]
    row_models = {r.model for r in model.access.rows} if model is not None else set()
    registry = DataRegistry()
    index = ModelIndex()
    if items or data_files:
        index = model_index(root, mods, cfg.skip_layers)
    if data_files:
        registry, d_hard, d_soft = load_data_registry(root, data_files, cfg.data_classes, index)
        hard += d_hard
        soft += d_soft
    if not items:
        return hard, soft
    if model is None:
        for rel in sorted({i.rel for i in items}):
            hard.append(f"{rel}: has an «Доступ» section but the project declares no roles "
                        "(addons/<layer>/<module>/security/roles.py)")
        return hard, soft

    s_hard, s_soft = _structure(root, cfg, model, items, index, row_models, mods)
    hard += s_hard
    soft += s_soft
    if not model.problems:
        c_hard, c_soft = _compare(cfg, model, items, registry, lambda m: index.known(m) or m in row_models,
                                  index.comodel)
        hard += c_hard
        soft += c_soft
    return hard, soft


def _require(docs, sb, mode: str) -> list[str]:
    """In-flight decisions (not IMPLEMENTED / OBSOLETE) without an «Доступ» section."""
    out = []
    for key, (loc, doc) in live_docs(docs, sb).items():
        if doc.kind not in ("rfc", "plan") or not key[2] or doc.implementation in DONE or doc.access:
            continue
        out.append(f"{loc.rel}: no «Доступ» section ([roles] require_access = {mode!r}): declare "
                   "access=(grant(…), sees(…)) or access=(no_access('why this changes no access'),)")
    return out


def _label(item: Item) -> str:
    e = item.entry
    if isinstance(e, Sees):
        return f"{item.rel}: access: sees({e.role}, {e.model})"
    what = " ".join(([e.ops] if e.ops else []) + [f"action:{a}" for a in e.actions])
    return f"{item.rel}: access: grant({e.role}, {e.model}, {what})"


def _structure(root, cfg, model, items, index, row_models, mods) -> tuple[list[str], list[str]]:
    """Each entry against the registry, the models and the tests."""
    rs, access = model.rs, model.access
    tests = _TestIndex(root, mods)
    hard: list[str] = []
    soft: list[str] = []
    for item in items:
        e = item.entry
        label = _label(item)
        if e.role not in rs.roles:
            near = difflib.get_close_matches(e.role, sorted(rs.roles), n=3)
            hard.append(f"{label}: unknown role {e.role!r}" + (f" (did you mean {', '.join(near)}?)" if near else
                                                                " (roles are the keys of security/roles.py)"))
        if not (index.known(e.model) or e.model in row_models):
            msg = f"{label}: model {e.model!r} is not in the project's code or access rows"
            if item.doc.implementation is Implementation.IMPLEMENTED:
                hard.append(msg + " although the document is IMPLEMENTED")
            else:
                soft.append(msg + " (not implemented yet?)")
        if isinstance(e, Grant):
            if (e.when or e.actions) and not e.test:
                hard.append(f"{label}: needs a test — a grant with {'when' if e.when else 'an action'} "
                            "must name the test that proves it (module.tests.file.Class.method)")
            for test_id in e.test:
                problem = tests.problem(test_id)
                if problem:
                    hard.append(f"{label}: test {test_id!r}: {problem}")
        else:
            for cls in e.data:
                if cls not in cfg.data_classes:
                    hard.append(f"{label}: unknown class of data {cls!r} (the project's classes: "
                                f"{', '.join(cfg.data_classes)})")
    return hard, soft


def _compare(cfg: RolesConfig, model, items: list[Item], registry: DataRegistry,
             known, parent_of) -> tuple[list[str], list[str]]:
    """The contract against the access the code computes: WIDEN errors, 'not implemented' warnings."""
    rs, access = model.rs, model.access
    patterns = cfg.domains
    under_contract = {i.entry.model for i in items}
    matrices = {
        key: access.matrix(access.closure(rs.effective_groups(key))) for key in sorted(rs.roles)
    }
    effs = {key: effective(items, {key, *rs.included(key)}) for key in matrices}

    # violations per role: model -> {(op, text)}; the same violation through an included role is reported once
    wide: dict[str, dict[str, set[tuple[str, str]]]] = {}
    unreadable: dict[str, dict[str, set[tuple[str, str]]]] = {}
    for key, matrix in matrices.items():
        eff = effs[key]
        for name in sorted(matrix):
            if name not in under_contract:
                continue
            for op in OPS:
                if op not in matrix[name]:
                    continue
                got = access.scope_region(matrix, name, op, patterns, parent_of)
                if not got.region:
                    continue        # the row inherits from a parent the role cannot reach: it gives no records
                if got.unknown:
                    unreadable.setdefault(key, {}).setdefault(name, set()).add((op, "; ".join(got.unknown)))
                    continue
                allowed = eff.ops.get(name, {}).get(op)
                if allowed is None:
                    wide.setdefault(key, {}).setdefault(name, set()).add((op, "no live grant gives it"))
                    continue
                over = widening(got.region, allowed)
                if over:
                    text = (f"reaches {' | '.join(region_text(frozenset({t})) for t in over)} "
                            f"where the contract gives {_list(sorted(allowed))}")
                    wide.setdefault(key, {}).setdefault(name, set()).add((op, text))
    hard = _report(rs, wide, "WIDEN role {role}, model {model}: {ops}: {text}") \
        + _report(rs, unreadable, "role {role}, model {model}: {ops}: the access domain cannot be classified "
                                  "({text}) — map its field in [roles.domains] of pydacc.toml or change the rule")

    leaked: dict[str, dict[str, set[str]]] = {}      # role -> model -> classes of data the role reads without a sees
    for key, matrix in matrices.items():
        for name, classes in _readable_classes(matrix, registry, under_contract).items():
            missing = classes - effs[key].sees.get(name, set())
            if missing:
                leaked.setdefault(key, {})[name] = missing
    hard += _report_data(rs, leaked, registry)

    soft = _not_implemented(cfg, access, rs, items, matrices, patterns, registry, known, parent_of)
    return hard, soft


def _readable_classes(matrix, registry: DataRegistry, under_contract) -> dict[str, set[str]]:
    """model -> the classes of data (other than general) a role that may read it reads."""
    return {
        name: set(registry.declared(name))
        for name in sorted(under_contract)
        if "r" in matrix.get(name, {}) and registry.declared(name)
    }


def _report_data(rs, leaked: dict[str, dict[str, set[str]]], registry: DataRegistry) -> list[str]:
    """Classes of data a role reads without any live sees(); an included role's are left to it."""
    out: list[str] = []
    for key in sorted(leaked):
        for name in sorted(leaked[key]):
            missing = set(leaked[key][name])
            for other in rs.included(key):
                missing -= leaked.get(other, {}).get(name, set())
            if missing:
                classes = sorted(missing)
                fields = [f for cls in classes for f in registry.fields(name, cls)]
                out.append(
                    f"{rs.roles[key].rel}: WIDEN role {key}, model {name}: reads {name}, which has "
                    f"{', '.join(classes)} data ({_list(fields)}), but no live sees() gives the role "
                    f"{_plural(len(classes), 'that class', 'those classes')}"
                )
    return out


def _report(rs, found: dict[str, dict[str, set[tuple[str, str]]]], template: str) -> list[str]:
    """One line per role and model: what an included role already reports is left to it."""
    out: list[str] = []
    for key in sorted(found):
        inherited: dict[str, set[tuple[str, str]]] = {}
        for other in rs.included(key):
            for name, pairs in found.get(other, {}).items():
                inherited.setdefault(name, set()).update(pairs)
        for name in sorted(found[key]):
            own = found[key][name] - inherited.get(name, set())
            by_text: dict[str, str] = {}
            for op, text in sorted(own, key=lambda p: (OPS.index(p[0]), p[1])):
                by_text[text] = by_text.get(text, "") + op
            for text, ops in by_text.items():
                out.append(f"{rs.roles[key].rel}: " + template.format(role=key, model=name, ops=ops, text=text))
    return out


def _not_implemented(cfg, access, rs, items, matrices, patterns, registry, known, parent_of) -> list[str]:
    """Grants and sees the code does not honour (yet)."""
    out: list[str] = []
    for item in items:
        e = item.entry
        if e.role not in rs.roles or not known(e.model):
            continue        # said already: an unknown role or model
        matrix = matrices[e.role]
        if isinstance(e, Grant):
            parts: list[str] = []
            for op in e.ops:
                if op not in matrix.get(e.model, {}):
                    parts.append(f"{op}: the code gives the role no such access")
                    continue
                got = access.scope_region(matrix, e.model, op, patterns, parent_of)
                if not got.unknown and uncovered(got.region, e.scope):
                    parts.append(f"{op}: the contract gives {e.scope}, the code gives {region_text(got.region)}")
            if parts:
                out.append(f"{item.rel}: not implemented: grant({e.role}, {e.model}, {e.ops}): " + "; ".join(parts))
        else:
            declared = set(registry.declared(e.model))
            if "r" not in matrix.get(e.model, {}):
                out.append(f"{item.rel}: not implemented: sees({e.role}, {e.model}): the code gives the role no read access")
            for cls in e.data:
                if cls != GENERAL_CLASS and cls in cfg.data_classes and cls not in declared:
                    out.append(f"{item.rel}: sees({e.role}, {e.model}): no field of {e.model} is declared "
                               f"{cls!r} (security/data.py)")
    return out


# --------------------------------------------------------------------------
# Queries (`docs query --part access`, `docs query --kind role --part contract`)


def doc_access_payload(key: Key, loc: Located, doc: Doc, sb: dict[Key, list[Key]]) -> dict:
    """The «Доступ» of one document."""
    from .query import fmt_key

    return {
        "key": fmt_key(key),
        "path": loc.rel,
        "status": doc.status.value,
        "effective_status": effective_status(doc, key in sb).value,
        "grants": [e.as_dict() for e in doc.access if isinstance(e, Grant)],
        "sees": [e.as_dict() for e in doc.access if isinstance(e, Sees)],
        "no_access": next((e.reason for e in doc.access if isinstance(e, NoAccess)), None),
    }


def has_access(block: dict) -> bool:
    return bool(block["grants"] or block["sees"] or block["no_access"])


def role_contract_payload(rs, docs, sb, key: str) -> dict:
    """What the live documents design for a role (its own entries and those of the roles
    it includes, each with the document it comes from)."""
    from .query import fmt_key

    role = rs.roles[key]
    chain = {key, *rs.included(key)}
    grants, seen = [], []
    for item in live_items(docs, sb):
        e = item.entry
        if e.role not in chain:
            continue
        block = {"doc": fmt_key(item.key), "status": item.doc.status.value, **e.as_dict()}
        (grants if isinstance(e, Grant) else seen).append(block)
    return {
        "type": "role", "part": "contract", "key": f"{role.module}::role/{key}", "ident": key,
        "includes": rs.included(key), "grants": grants, "sees": seen,
    }


def _grant_text(g: dict) -> str:
    ops = " ".join(([g["ops"]] if g["ops"] else []) + [f"action:{a}" for a in g["actions"]])
    parts = [f"{g['model']}\t{ops}"]
    if g["scope"]:
        parts.append(f"scope={g['scope']}")
    if g["when"]:
        parts.append(f"when: {g['when']}")
    if g["test"]:
        parts.append("test: " + ", ".join(g["test"]))
    if g["note"]:
        parts.append(f"— {g['note']}")
    return "\t".join(parts)


def render_access_text(payload: list[dict]) -> str:
    lines: list[str] = []
    for b in payload:
        status = b["status"] if b["status"] == b["effective_status"] else f"{b['status']}→{b['effective_status']}"
        if b["no_access"]:
            lines.append(f"{b['key']} [{status}] · no access change: {b['no_access']}")
            continue
        lines.append(f"{b['key']} [{status}] · {len(b['grants'])} {_plural(len(b['grants']), 'grant', 'grants')}"
                     f" · {len(b['sees'])} sees · {b['path']}")
        lines += [f"  {g['role']}\t{_grant_text(g)}" for g in b["grants"]]
        lines += [f"  {s['role']}\t{s['model']}\tsees {', '.join(s['data'])}" + (f"\t— {s['note']}" if s["note"] else "")
                  for s in b["sees"]]
    return "\n".join(lines)


def render_contract_text(b: dict) -> str:
    lines = [f"{b['key']} · contract: {len(b['grants'])} {_plural(len(b['grants']), 'grant', 'grants')}"
             f" · {len(b['sees'])} sees" + (f" · includes {', '.join(b['includes'])}" if b["includes"] else "")]
    lines += [f"  {g['role']}\t{_grant_text(g)}\t[{g['doc']}]" for g in b["grants"]]
    lines += [f"  {s['role']}\t{s['model']}\tsees {', '.join(s['data'])}\t[{s['doc']}]" for s in b["sees"]]
    return "\n".join(lines)
