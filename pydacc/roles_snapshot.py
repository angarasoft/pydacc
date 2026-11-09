"""Per-role access snapshots and the ``pydacc docs access`` command.

A snapshot is the computed access of one role as sorted text — the groups it
holds with what they imply, the models with their operations and domains, the
visible menus — committed next to the tests. A change of a group, an access row
or a menu changes the snapshot of every role it touches; ``docs check`` fails
until the snapshot is regenerated, so the diff of the commit shows who gained
or lost what. Rights restricting everyone (rows without a group: company
rules) are the same for all roles and live once in ``_restrictions.txt``.

Layout of ``<role>.txt``::

    role hr_head

    [groups]
    hrm_core.group_hr_manager<TAB>base.group_user hrm_core.group_hr_officer …

    [models]
    hrm.employee<TAB>cru<TAB>u=[('company_id', 'in', company_ids)]

    [menus]
    hrm_core.menu_hrm_root
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

from .odoo.access import OPS
from .roles import RoleModel, domain_groups, load_role_model, role_models, role_menus
from .config import load_roles_config

SUFFIX = ".txt"
RESTRICTIONS = "_restrictions"
SECTIONS = ("groups", "models", "menus", "restrictions")
KEYED = ("groups", "models")
OR = " OR "


# --------------------------------------------------------------------------
# Text


def _model_line(item: dict) -> str:
    parts = [item["model"], item["ops"]]
    parts += [f"{ops}={OR.join(alts)}" for ops, alts in domain_groups(item["domains"])]
    return "\t".join(parts)


def role_text(model: RoleModel, key: str) -> str:
    """The snapshot of one role (computed, deterministic)."""
    access = model.access
    direct = model.rs.effective_groups(key)
    lines = [f"role {key}", "", "[groups]"]
    for g in direct:
        implied = sorted(access.closure([g]) - {g})
        lines.append(f"{g}\t{' '.join(implied)}" if implied else g)
    lines += ["", "[models]"]
    lines += [_model_line(item) for item in role_models(model, key)]
    lines += ["", "[menus]"]
    lines += role_menus(model, key)
    return "\n".join(lines) + "\n"


def restrictions_text(model: RoleModel) -> str:
    lines = ["restrictions (rows without a group: they apply to everyone and AND)", "", "[restrictions]"]
    for name, doms in model.access.restrictions().items():
        for dom, ops in doms.items():
            lines.append(f"{name}\t{''.join(ops)}\t{dom}" if dom else f"{name}\t{''.join(ops)}")
    return "\n".join(lines) + "\n"


def compute(model: RoleModel) -> dict[str, str]:
    """File name -> computed text, for every role and the restrictions."""
    out = {f"{key}{SUFFIX}": role_text(model, key) for key in sorted(model.rs.roles)}
    out[f"{RESTRICTIONS}{SUFFIX}"] = restrictions_text(model)
    return out


def snapshot_dir(model: RoleModel) -> Path | None:
    return model.root / model.cfg.snapshots if model.cfg.snapshots else None


def read_existing(directory: Path) -> dict[str, str]:
    if not directory.is_dir():
        return {}
    return {p.name: p.read_text(encoding="utf-8") for p in sorted(directory.glob(f"*{SUFFIX}"))}


# --------------------------------------------------------------------------
# Diff


@dataclass(frozen=True)
class Change:
    section: str
    key: str
    old: str | None
    new: str | None
    widen: bool

    @property
    def kind(self) -> str:
        return "+" if self.old is None else "-" if self.new is None else "~"


def parse_sections(text: str) -> dict[str, dict[str, str]]:
    """section -> key -> line. Groups and models are keyed by their first column;
    menus and restrictions are lines of their own."""
    out: dict[str, dict[str, str]] = {}
    section: str | None = None
    for line in text.splitlines():
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
            out.setdefault(section, {})
        elif section is not None and line.strip():
            out[section][line.split("\t", 1)[0] if section in KEYED else line] = line
    return out


def _model_widens(old: str, new: str) -> bool:
    def read(line: str):
        cols = line.split("\t")
        domains: dict[str, frozenset[str] | None] = {op: None for op in cols[1]}
        for col in cols[2:]:
            ops, _, dom = col.partition("=")
            for op in ops:
                domains[op] = frozenset(dom.split(OR))
        return domains

    before, after = read(old), read(new)
    for op, alts in after.items():
        if op not in before:
            return True
        was = before[op]
        if was is not None and (alts is None or alts - was):
            return True
    return False


def _group_widens(old: str, new: str) -> bool:
    def closure(line: str) -> set[str]:
        return set(line.partition("\t")[2].split())

    return bool(closure(new) - closure(old))


def diff_text(old: str, new: str, restrictions: bool = False) -> list[Change]:
    """Changes from ``old`` to ``new`` snapshot text. Access that grows is flagged
    ``widen``: a new group, model, operation, menu; a domain loosened or dropped.
    For the restrictions file every removed or altered line widens (a rule that
    held back everyone is gone)."""
    before, after = parse_sections(old), parse_sections(new)
    changes: list[Change] = []
    for section in sorted(set(before) | set(after), key=lambda s: SECTIONS.index(s) if s in SECTIONS else 99):
        b, a = before.get(section, {}), after.get(section, {})
        for key in sorted(set(b) | set(a)):
            was, now = b.get(key), a.get(key)
            if was == now:
                continue
            if restrictions:
                widen = was is not None
            elif was is None:
                widen = True
            elif now is None:
                widen = False
            elif section == "models":
                widen = _model_widens(was, now)
            elif section == "groups":
                widen = _group_widens(was, now)
            else:
                widen = False
            changes.append(Change(section, key, was, now, widen))
    if old != new and not changes:
        changes.append(Change("", "text", old, new, False))   # header or layout only
    return changes


def render_changes(name: str, changes: list[Change]) -> str:
    """WIDEN first (access grows), then the rest."""
    widen = [c for c in changes if c.widen]
    lines = [f"{name}: {len(changes)} change(s), {len(widen)} WIDEN"]

    def show(c: Change, mark: str) -> None:
        head = f"  {mark:<6}{c.kind} [{c.section}] " if c.section else f"  {mark:<6}{c.kind} "
        lines.append(head + (c.new if c.new is not None else c.old or "").replace("\t", "  "))
        if c.kind == "~":
            lines.append("        was: " + (c.old or "").replace("\t", "  "))

    for c in widen:
        show(c, "WIDEN")
    for c in changes:
        if not c.widen:
            show(c, "")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# docs check


def snapshot_problems(model: RoleModel) -> list[str]:
    directory = snapshot_dir(model)
    if directory is None:
        return []
    rel = directory.relative_to(model.root).as_posix()
    computed, existing = compute(model), read_existing(directory)
    problems: list[str] = []
    for name in sorted(computed):
        if name not in existing:
            problems.append(f"{rel}/{name}: snapshot missing — run `pydacc docs access --write`")
        elif existing[name] != computed[name]:
            changes = diff_text(existing[name], computed[name], restrictions=name.startswith(RESTRICTIONS))
            problems.append(
                f"{rel}/{name}: snapshot differs from the computed access — "
                "check the change, then run `pydacc docs access --write`\n"
                + render_changes(name, changes)
            )
    for name in sorted(set(existing) - set(computed)):
        problems.append(f"{rel}/{name}: orphan snapshot (no such role) — run `pydacc docs access --write`")
    return problems


# --------------------------------------------------------------------------
# docs access


def _load(root: Path, err) -> RoleModel | None:
    try:
        cfg = load_roles_config(root)
    except ValueError as exc:
        print(f"docs access: pydacc.toml: {exc}", file=err)
        return None
    model = load_role_model(root, cfg)
    if model is None:
        print("docs access: no roles declared (addons/<layer>/<module>/security/roles.py)", file=err)
        return None
    if model.problems:
        for p in model.problems:
            print(p, file=err)
        print(f"docs access: {len(model.problems)} problem(s) in the roles or access data — fix them first "
              "(`pydacc docs check` lists them)", file=err)
        return None
    return model


def target_text(root: Path, model: RoleModel) -> str:
    """The target of the PLANNED decisions — what will change in the access once they are done —
    as an information block after the diff; empty when no PLANNED decision has an «Доступ» or
    the code already gives it. It never changes the exit code."""
    from .contract import contract_report

    targets = [t for t in contract_report(root, model.cfg, model).target if t.lines]
    if not targets:
        return ""
    lines = ["", "target (decisions PLANNED: what will change; information, not a check):"]
    for t in targets:
        lines.append(f"{t.rel}:")
        lines += [f"  {line}" for line in t.lines]
    return "\n".join(lines) + "\n"


def run_access(root: Path, *, write: bool, diff: bool, show: str | None, model_name: str | None,
               out=None, err=None) -> int:
    """``pydacc docs access`` — exactly one of ``write`` / ``diff`` / ``show`` / ``model_name``."""
    out = out or sys.stdout
    err = err or sys.stderr
    model = _load(root, err)
    if model is None:
        return 2
    if show is not None:
        if show not in model.rs.roles:
            print(f"docs access: unknown role {show!r}; roles: {', '.join(sorted(model.rs.roles))}", file=err)
            return 2
        print(role_text(model, show), end="", file=out)
        return 0
    if model_name is not None:
        from .roles import model_payload, render_role_text

        payload = model_payload(model, model_name, sorted(model.rs.roles))
        if not payload:
            print(f"docs access: no role has access to {model_name}", file=out)
            return 0
        print(f"model {model_name}: {sum(1 for b in payload if b['type'] == 'role')} of "
              f"{len(model.rs.roles)} roles", file=out)
        print(render_role_text(payload), file=out)
        return 0
    directory = snapshot_dir(model)
    if directory is None:
        print("docs access: set [roles] snapshots = \"<dir>\" in pydacc.toml", file=err)
        return 2
    computed, existing = compute(model), read_existing(directory)
    if write:
        directory.mkdir(parents=True, exist_ok=True)
        written = 0
        for name, text in computed.items():
            if existing.get(name) != text:
                (directory / name).write_text(text, encoding="utf-8")
                written += 1
        removed = sorted(set(existing) - set(computed))
        for name in removed:
            (directory / name).unlink()
        print(f"docs access: {written} written, {len(computed) - written} unchanged, "
              f"{len(removed)} removed ({directory.relative_to(root).as_posix()})", file=out)
        return 0
    assert diff
    differing = 0
    for name in sorted(set(computed) | set(existing)):
        old, new = existing.get(name), computed.get(name)
        if old == new:
            continue
        differing += 1
        if old is None:
            print(f"{name}: new snapshot (not written yet)", file=out)
        elif new is None:
            print(f"{name}: orphan snapshot (no such role)", file=out)
        else:
            print(render_changes(name, diff_text(old, new, restrictions=name.startswith(RESTRICTIONS))), file=out)
    print(f"docs access --diff: {'no differences' if not differing else f'{differing} snapshot(s) differ'}", file=out)
    print(target_text(root, model), end="", file=out)
    return 1 if differing else 0
