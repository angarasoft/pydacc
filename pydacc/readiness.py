"""Readiness and coherence checks: point answers over the project's own state.

The channel's job beyond navigation — does the docs axis drift from the code
(``stale_impl``), which artifacts a module carries (``coverage``), how big is
the code (``stats``), what landed when (``history``). All static: docs registry,
AST scan, filesystem, journal. No Odoo runtime.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .docs import discover, effective_status, loaded_docs
from .introspect_ast import scan
from .journal import parse
from .modelinfo import module_tests
from .spec import Implementation
from .stories import modules

_MODEL_RE = re.compile(r"\b[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*){1,2}\b")

COVERAGE_KINDS = ("contract", "rfc", "plan", "story", "user", "tests")
_DOC_DIRS = {"rfc", "plan", "stories", "docs"}  # docs-as-code, not product LOC


def _key(key) -> str:
    module, kind, ident = key
    return f"{module}::{kind}" + (f"/{ident}" if ident else "")


# --- stale_impl: docs axis vs code ------------------------------------------


def stale_impl(root: Path) -> dict:
    """Requirements still ``PLANNED`` whose declared models already exist in
    code — the docs/code drift (finding D1) caught mechanically. Superseded
    docs are skipped. Model names are matched against the static registry."""
    docs, sb, _ = loaded_docs(root)
    models = {m.name for m in scan(root, addons_only=True)}
    drift: list[dict] = []
    for key, (loc, doc) in docs.items():
        if key in sb:
            continue
        for q in doc.requirements:
            if q.implementation is not Implementation.PLANNED:
                continue
            text = " ".join([q.what, q.affects, *q.used_in, q.target])
            for model in sorted({t for t in _MODEL_RE.findall(text) if t in models}):
                drift.append(
                    {"doc": _key(key), "requirement": q.ident, "model": model, "path": loc.rel}
                )
    return {"drift": drift}


# --- coverage: which artifacts a module carries -----------------------------


def coverage(root: Path) -> dict:
    """Module → artifact matrix: contract (``__rfc__.py``), rfc/plan/story docs,
    user.py, tests. Presence from the registry + filesystem, not content."""
    mods, _ = modules(root)
    per: dict[str, dict] = {m: {k: False for k in COVERAGE_KINDS} for m in mods}
    for loc in discover(root):
        if loc.module not in per:
            continue
        if loc.kind == "rfc" and not loc.ident:
            per[loc.module]["contract"] = True
        else:
            per[loc.module][loc.kind] = True
    for m in mods:
        t = mods[m].path / "tests"
        if t.is_dir() and any(t.glob("*.py")):
            per[m]["tests"] = True
    rows = [
        {"module": m, "layer": mods[m].layer, **per[m]} for m in sorted(per)
    ]
    return {"modules": rows}


# --- stats: LOC and test counts --------------------------------------------


def stats(root: Path) -> dict:
    """Per module: lines of code (product vs tests), test files/classes/methods.
    Static — reads the module's own ``*.py``, no Odoo runtime."""
    mods, _ = modules(root)
    rows: list[dict] = []
    for m in sorted(mods):
        info = mods[m]
        prod = test = 0
        for py in info.path.rglob("*.py"):
            if "__pycache__" in py.parts:
                continue
            rel = py.relative_to(info.path)
            if rel.parts and rel.parts[0] == "tests":
                bucket = "test"
            elif rel.parts and (rel.parts[0] in _DOC_DIRS or rel.name == "__rfc__.py"):
                continue  # docs-as-code, не продуктовый код
            else:
                bucket = "prod"
            try:
                lines = sum(1 for _ in py.read_text(encoding="utf-8", errors="replace").splitlines())
            except OSError:
                continue
            if bucket == "test":
                test += lines
            else:
                prod += lines
        t = module_tests(root, m)
        rows.append(
            {
                "module": m,
                "layer": info.layer,
                "product_loc": prod,
                "test_loc": test,
                "test_files": len(t["files"]),
                "test_classes": sum(len(f["classes"]) for f in t["files"]),
                "test_methods": sum(len(c["methods"]) for f in t["files"] for c in f["classes"]),
            }
        )
    totals = {
        "product_loc": sum(r["product_loc"] for r in rows),
        "test_loc": sum(r["test_loc"] for r in rows),
        "test_files": sum(r["test_files"] for r in rows),
        "test_classes": sum(r["test_classes"] for r in rows),
        "test_methods": sum(r["test_methods"] for r in rows),
    }
    return {"modules": rows, "totals": totals}


# --- history: what landed when ---------------------------------------------


def _parse_ts(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def history(root: Path, days: int = 30) -> dict:
    """Journal summary for the last `days`: works per day, tempo, recent works.
    Gate durations are NOT in the journal (its events share one timestamp) —
    that lives in the project's reports, not here."""
    path = root / "journal.toml"
    if not path.exists():
        return {"days": days, "works": 0, "per_day": {}, "recent": []}
    landed = [r for r in parse(path.read_text(encoding="utf-8")) if r.get("event") == "landed"]
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    recent: list[dict] = []
    per_day: dict[str, int] = {}
    for r in landed:
        ts = _parse_ts(r["at"])
        if ts < cutoff:
            continue
        day = ts.strftime("%Y-%m-%d")
        per_day[day] = per_day.get(day, 0) + 1
        recent.append({"work": r["work"], "at": r["at"], "commit": r.get("commit", "")[:12]})
    recent.sort(key=lambda r: r["at"], reverse=True)
    works = sum(per_day.values())
    tempo = round(works / days, 2) if days else 0
    return {"days": days, "works": works, "tempo_per_day": tempo, "per_day": per_day, "recent": recent[:10]}


# --- text rendering ---------------------------------------------------------


def render_stale_impl_text(d: dict) -> str:
    if not d["drift"]:
        return "stale_impl: no drift (every PLANNED requirement's models are absent)"
    lines = [f"stale_impl: {len(d['drift'])} drift(s) — docs say PLANNED, code already has the model"]
    for x in d["drift"]:
        lines.append(f"  {x['doc']}: requirement {x['requirement']} — model {x['model']} exists ({x['path']})")
    return "\n".join(lines)


def render_coverage_text(d: dict) -> str:
    lines = [f"coverage: {len(d['modules'])} modules"]
    header = "module".ljust(24) + " ".join(k[:4].ljust(6) for k in COVERAGE_KINDS)
    lines.append("  " + header)
    for m in d["modules"]:
        marks = " ".join(("+    " if m[k] else "·    ").ljust(6) for k in COVERAGE_KINDS)
        lines.append(f"  {m['module'].ljust(24)}{marks} {m['layer']}")
    lines.append("  columns: " + ", ".join(COVERAGE_KINDS))
    return "\n".join(lines)


def render_stats_text(d: dict) -> str:
    t = d["totals"]
    lines = [
        f"stats: {len(d['modules'])} modules, product {t['product_loc']} LOC, "
        f"tests {t['test_loc']} LOC, {t['test_methods']} test methods in "
        f"{t['test_files']} files / {t['test_classes']} classes"
    ]
    for m in sorted(d["modules"], key=lambda m: -(m["product_loc"] + m["test_loc"]))[:15]:
        lines.append(
            f"  {m['module'].ljust(24)} prod {m['product_loc']:>6}  test {m['test_loc']:>6}  "
            f"methods {m['test_methods']:>4}"
        )
    return "\n".join(lines)


def render_history_text(d: dict) -> str:
    lines = [
        f"history: {d['works']} works in {d['days']} days "
        f"(~{d['tempo_per_day']}/day)"
    ]
    for day in sorted(d["per_day"], reverse=True)[:14]:
        lines.append(f"  {day}  {'#' * d['per_day'][day]} {d['per_day'][day]}")
    if d["recent"]:
        lines.append("  recent:")
        for r in d["recent"]:
            lines.append(f"    {r['at'][:16]}  {r['work']}  {r['commit']}")
    return "\n".join(lines)
