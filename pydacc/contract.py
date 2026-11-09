"""The access contract: what an rfc/plan document says a role may do, against the code.

A decision designs access BEFORE the code (``access=`` of :func:`pydacc.spec.rfc`
and :func:`pydacc.spec.plan`):

    access=(
        grant("hr_head", "hrm.leave", "cru", scope="company"),
        grant("hr_head", "hrm.leave", "action:approve", test="hrm_absents.tests.test_leave.LeaveCase.test_approve"),
        sees("hr_head", "hrm.employee", ("general", "pdn")),
    )

The *live* documents (DRAFT or ACCEPTED, not superseded) add up to the contract of
every role; a role also has the contract of the roles it ``includes``. What the code
must honour depends on how far the decision is:

- ``implementation`` IN_PROGRESS / IMPLEMENTED (and unset or OBSOLETE, as before) —
  the document is the *contract*. ``docs check`` (when the project declares roles)
  compares it with the access the project's files compute — the groups,
  ``ir.access.csv`` and its domains classified into scopes (:mod:`pydacc.odoo.domains`):

  - the code gives MORE than the contract — an operation no grant gives, a scope
    wider than the grants, a class of data no ``sees`` gives (the role reads a model
    with fields of that class) — is an error, ``WIDEN``;
  - the code gives LESS — a grant or ``sees`` the code does not (yet) honour — is a
    warning, ``not implemented``;
  - a test of a grant that does not exist is an error;

- ``implementation`` PLANNED — the document is the *goal*, the code is yet to change.
  Its entries do not put a model under contract, and the differences from the code
  are neither errors nor warnings: they are the **target**, information on what will
  change (:class:`Target`; ``docs access --diff``, ``docs query --part access``) —
  also a model that is not in the code yet. A test that is not written yet is a
  warning (``test not written yet``). A model that is also named by a contract
  document is compared with that document only.

Named actions are not computed: they need a ``test``, as does every grant with ``when``.
A model is *under contract* as soon as one contract entry (grant or sees) names it; from
then on every role with access to it must be covered. A domain of a class the builder
does not know is an error, never a guess. ``[roles] require_access`` makes a
decision that is not done yet carry an «Доступ» section (or ``no_access(reason)``).
"""

from __future__ import annotations

import difflib
from collections.abc import Iterator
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
ACTIVE = (Implementation.IN_PROGRESS, Implementation.IMPLEMENTED)     # the code exists: tests must too
ELLIPSIS_AFTER = 6


# --------------------------------------------------------------------------
# The live entries


def is_goal(doc: Doc) -> bool:
    """The code of this decision is yet to be written (``implementation`` PLANNED): its
    «Доступ» is the goal — the target — not the contract the code is held to."""
    return doc.implementation is Implementation.PLANNED


def tests_may_wait(doc: Doc) -> bool:
    """A test the document names may not be written yet: the decision is PLANNED, or a
    DRAFT whose code is not under way (IN_PROGRESS / IMPLEMENTED always have their tests)."""
    return is_goal(doc) or (doc.status is Status.DRAFT and doc.implementation not in ACTIVE)


@dataclass(frozen=True)
class Item:
    """A grant or sees as written in a live document."""

    key: Key
    rel: str
    doc: Doc
    entry: Grant | Sees

    @property
    def goal(self) -> bool:
        return is_goal(self.doc)


@dataclass(frozen=True)
class Target:
    """What a PLANNED decision changes against the code: the lines say what the code does
    not give yet (``not implemented``) and what it gives beyond the goal (``code is wider
    than the goal``). Information, never a failure of ``docs check``."""

    key: Key
    rel: str
    lines: tuple[str, ...]


@dataclass
class Report:
    """The access contract against the code: errors, warnings and the target."""

    hard: list[str] = field(default_factory=list)
    soft: list[str] = field(default_factory=list)
    target: list[Target] = field(default_factory=list)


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
    report = contract_report(root, cfg, model)
    return report.hard, report.soft


def contract_report(root: Path, cfg: RolesConfig, model=None, docs=None, sb=None) -> Report:
    """The contract against the code: errors, warnings, and the target of the PLANNED decisions
    (``docs`` and ``sb`` of the registry when the caller has them loaded)."""
    if docs is None or sb is None:
        docs, sb, _ = loaded_docs(root)
    items = live_items(docs, sb)
    data_files = discover_data(root, cfg.skip_layers)
    report = Report()
    if not items and not data_files and cfg.require_access == "off":
        return report
    hard, soft = report.hard, report.soft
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
        return report
    if model is None:
        for rel in sorted({i.rel for i in items}):
            hard.append(f"{rel}: has an «Доступ» section but the project declares no roles "
                        "(addons/<layer>/<module>/security/roles.py)")
        return report

    s_hard, s_soft = _structure(root, cfg, model, items, index, row_models, mods)
    hard += s_hard
    soft += s_soft
    if not model.problems:
        c_hard, c_soft, report.target = _compare(
            cfg, model, items, registry, lambda m: index.known(m) or m in row_models, index.comodel)
        hard += c_hard
        soft += c_soft
    return report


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
            elif not item.goal:        # the model of a PLANNED decision is not there yet: the target says so
                soft.append(msg + " (not implemented yet?)")
        if isinstance(e, Grant):
            if (e.when or e.actions) and not e.test:
                hard.append(f"{label}: needs a test — a grant with {'when' if e.when else 'an action'} "
                            "must name the test that proves it (module.tests.file.Class.method)")
            for test_id in e.test:
                found = tests.diagnose(test_id)
                if found is None:
                    continue
                kind, problem = found
                if kind == "missing" and tests_may_wait(item.doc):
                    soft.append(f"{label}: test not written yet: {test_id!r}: {problem}")
                else:
                    hard.append(f"{label}: test {test_id!r}: {problem}")
        else:
            for cls in e.data:
                if cls not in cfg.data_classes:
                    hard.append(f"{label}: unknown class of data {cls!r} (the project's classes: "
                                f"{', '.join(cfg.data_classes)})")
    return hard, soft


def _compare(cfg: RolesConfig, model, items: list[Item], registry: DataRegistry,
             known, parent_of) -> tuple[list[str], list[str], list[Target]]:
    """The code against the access the documents design. The contract (documents that are not
    PLANNED) gives WIDEN errors and 'not implemented' warnings; the goal (PLANNED) only the target."""
    rs, access = model.rs, model.access
    patterns = cfg.domains
    contract = [i for i in items if not i.goal]
    goals = [i for i in items if i.goal]
    under_contract = {i.entry.model for i in contract}
    matrices = {
        key: access.matrix(access.closure(rs.effective_groups(key))) for key in sorted(rs.roles)
    }

    wide, unreadable, effs = _excess(rs, access, matrices, contract, under_contract, patterns, parent_of,
                                     "no live grant gives it")
    hard = _report(rs, wide, "WIDEN role {role}, model {model}: {ops}: {text}") \
        + _report(rs, unreadable, "role {role}, model {model}: {ops}: the access domain cannot be classified "
                                  "({text}) — map its field in [roles.domains] of pydacc.toml or change the rule")
    for key, name, classes, fields in _data_leaks(rs, _leaked(matrices, effs, registry, under_contract), registry):
        hard.append(
            f"{rs.roles[key].rel}: WIDEN role {key}, model {name}: reads {name}, which has "
            f"{', '.join(classes)} data ({_list(fields)}), but no live sees() gives the role "
            f"{_plural(len(classes), 'that class', 'those classes')}"
        )

    gap_args = (cfg, access, rs, matrices, patterns, registry, known, parent_of)
    soft = [f"{item.rel}: {text}" for item, text in _gaps(contract, *gap_args)]
    target = _target(goals, under_contract, gap_args)
    return hard, soft, target


def _excess(rs, access, matrices, items: list[Item], models: set[str], patterns, parent_of, none_text: str):
    """What the code gives beyond ``items`` on ``models``: ``(wide, unreadable, effs)`` — violations
    per role: model -> {(op, text)}, and the contract of every role (``effs``). The same violation
    through an included role is reported once (:func:`_dedup`)."""
    effs = {key: effective(items, {key, *rs.included(key)}) for key in matrices}
    wide: dict[str, dict[str, set[tuple[str, str]]]] = {}
    unreadable: dict[str, dict[str, set[tuple[str, str]]]] = {}
    for key, matrix in matrices.items():
        eff = effs[key]
        for name in sorted(matrix):
            if name not in models:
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
                    wide.setdefault(key, {}).setdefault(name, set()).add((op, none_text))
                    continue
                over = widening(got.region, allowed)
                if over:
                    text = (f"reaches {' | '.join(region_text(frozenset({t})) for t in over)} "
                            f"where the contract gives {_list(sorted(allowed))}")
                    wide.setdefault(key, {}).setdefault(name, set()).add((op, text))
    return wide, unreadable, effs


def _leaked(matrices, effs, registry: DataRegistry, models: set[str]) -> dict[str, dict[str, set[str]]]:
    """role -> model -> classes of data the role reads on ``models`` without a ``sees``."""
    leaked: dict[str, dict[str, set[str]]] = {}
    for key, matrix in matrices.items():
        for name, classes in _readable_classes(matrix, registry, models).items():
            missing = classes - effs[key].sees.get(name, set())
            if missing:
                leaked.setdefault(key, {})[name] = missing
    return leaked


def _readable_classes(matrix, registry: DataRegistry, under_contract) -> dict[str, set[str]]:
    """model -> the classes of data (other than general) a role that may read it reads."""
    return {
        name: set(registry.declared(name))
        for name in sorted(under_contract)
        if "r" in matrix.get(name, {}) and registry.declared(name)
    }


def _data_leaks(rs, leaked: dict[str, dict[str, set[str]]], registry: DataRegistry
                ) -> Iterator[tuple[str, str, list[str], list[str]]]:
    """(role, model, classes, fields) of the data a role reads without any sees(); an included
    role's are left to it."""
    for key in sorted(leaked):
        for name in sorted(leaked[key]):
            missing = set(leaked[key][name])
            for other in rs.included(key):
                missing -= leaked.get(other, {}).get(name, set())
            if missing:
                classes = sorted(missing)
                yield key, name, classes, [f for cls in classes for f in registry.fields(name, cls)]


def _dedup(rs, found: dict[str, dict[str, set[tuple[str, str]]]]) -> Iterator[tuple[str, str, str, str]]:
    """(role, model, ops, text), one per role, model and text: what an included role already
    reports is left to it."""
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
                yield key, name, ops, text


def _report(rs, found: dict[str, dict[str, set[tuple[str, str]]]], template: str) -> list[str]:
    """One line per role and model."""
    return [f"{rs.roles[key].rel}: " + template.format(role=key, model=name, ops=ops, text=text)
            for key, name, ops, text in _dedup(rs, found)]


def _gaps(items: list[Item], cfg, access, rs, matrices, patterns, registry, known, parent_of
          ) -> list[tuple[Item, str]]:
    """(entry, what the code does not give of it) — grants and sees the code does not honour (yet)."""
    out: list[tuple[Item, str]] = []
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
                out.append((item, f"not implemented: grant({e.role}, {e.model}, {e.ops}): " + "; ".join(parts)))
        else:
            declared = set(registry.declared(e.model))
            if "r" not in matrix.get(e.model, {}):
                out.append((item, f"not implemented: sees({e.role}, {e.model}): the code gives the role no read access"))
            for cls in e.data:
                if cls != GENERAL_CLASS and cls in cfg.data_classes and cls not in declared:
                    out.append((item, f"sees({e.role}, {e.model}): no field of {e.model} is declared "
                                      f"{cls!r} (security/data.py)"))
    return out


def _target(goals: list[Item], under_contract: set[str], gap_args: tuple) -> list[Target]:
    """For every PLANNED decision with grants or sees: what the code lacks of them (a model that
    is not there yet, a grant or sees the code does not honour), and — for
    the models only PLANNED decisions name — what it gives beyond them."""
    cfg, access, rs, matrices, patterns, registry, known, parent_of = gap_args
    if not goals:
        return []
    goal_models = {i.entry.model for i in goals} - under_contract

    lacks: dict[Key, list[str]] = {}
    for item in goals:
        if not known(item.entry.model):
            lacks.setdefault(item.key, []).append(
                f"model {item.entry.model!r} is not in the project's code or access rows yet")
    for item, text in _gaps(goals, *gap_args):
        lacks.setdefault(item.key, []).append(text)

    wide, unreadable, effs = _excess(rs, access, matrices, goals, goal_models, patterns, parent_of,
                                     "no grant of a PLANNED decision gives it")
    beyond: dict[str, list[str]] = {}
    for key, name, ops, text in _dedup(rs, wide):
        beyond.setdefault(name, []).append(f"code is wider than the goal: role {key}, model {name}: {ops}: {text}")
    for key, name, ops, text in _dedup(rs, unreadable):
        beyond.setdefault(name, []).append(
            f"cannot compare with the goal: role {key}, model {name}: {ops}: the access domain cannot be classified ({text})")
    for key, name, classes, fields in _data_leaks(rs, _leaked(matrices, effs, registry, goal_models), registry):
        beyond.setdefault(name, []).append(
            f"code is wider than the goal: role {key}, model {name}: reads {name}, which has {', '.join(classes)} "
            f"data ({_list(fields)}), but no sees() gives the role {_plural(len(classes), 'that class', 'those classes')}")

    out: list[Target] = []
    for key in sorted({i.key for i in goals}):
        mine = [i for i in goals if i.key == key]
        lines = lacks.get(key, []) + [
            line for name in sorted({i.entry.model for i in mine} & goal_models) for line in beyond.get(name, [])
        ]
        out.append(Target(key, mine[0].rel, tuple(dict.fromkeys(lines))))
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
        "implementation": doc.implementation.value if doc.implementation is not None else None,
        "goal": is_goal(doc) and effective_status(doc, key in sb) in LIVE
                and any(isinstance(e, (Grant, Sees)) for e in doc.access),
        "grants": [e.as_dict() for e in doc.access if isinstance(e, Grant)],
        "sees": [e.as_dict() for e in doc.access if isinstance(e, Sees)],
        "no_access": next((e.reason for e in doc.access if isinstance(e, NoAccess)), None),
    }


def has_access(block: dict) -> bool:
    return bool(block["grants"] or block["sees"] or block["no_access"])


def target_lines(root: Path, model, docs, sb) -> dict[str, list[str]] | None:
    """Target of every PLANNED decision (formatted key -> lines); ``None`` when it cannot be
    computed — the project declares no roles, or the roles or access data are broken."""
    from .query import fmt_key

    if model is None or model.problems:
        return None
    report = contract_report(root, model.cfg, model, docs, sb)
    return {fmt_key(t.key): list(t.lines) for t in report.target}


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
        block = {"doc": fmt_key(item.key), "status": item.doc.status.value, "goal": item.goal, **e.as_dict()}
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
        if b.get("target") is not None:
            lines.append("  target — what will change (PLANNED: the goal, not a check):")
            lines += [f"    {line}" for line in b["target"]] or ["    the code already gives what the document designs"]
    return "\n".join(lines)


def render_contract_text(b: dict) -> str:
    lines = [f"{b['key']} · contract: {len(b['grants'])} {_plural(len(b['grants']), 'grant', 'grants')}"
             f" · {len(b['sees'])} sees" + (f" · includes {', '.join(b['includes'])}" if b["includes"] else "")]
    lines += [f"  {g['role']}\t{_grant_text(g)}\t[{g['doc']}{' goal' if g['goal'] else ''}]" for g in b["grants"]]
    lines += [f"  {s['role']}\t{s['model']}\tsees {', '.join(s['data'])}\t[{s['doc']}{' goal' if s['goal'] else ''}]"
              for s in b["sees"]]
    return "\n".join(lines)
