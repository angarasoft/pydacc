"""Digest of an Odoo test-run log: the essence, not the bytes.

The digest answers the agent's question after a failed run — what fell, why,
where the full log is — in hundreds of bytes instead of the raw 7–208 KB log.
The path to the full log and the exact count of suppressed derivative lines
are always stated: the digest is a view, the log is the record.
"""

from __future__ import annotations

import json
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

from .logparse import Report, demo_failures, parse_log

FORMAT = 1


def digest_text(text: str, source: str, test: bool = True) -> dict:
    m = parse_log(text, test=test, log=source)
    demos = demo_failures(text)
    lines_total = len(text.splitlines())
    shown = (
        len(m.problems) + len(m.skipped) + len(demos)
        + (1 if not m.loaded else 0)
    )
    return {
        "format": FORMAT,
        "source": source,
        "log": {"bytes": len(text.encode("utf-8")), "lines": lines_total},
        "digest": {"lines": shown, "suppressed_lines": max(lines_total - shown, 0)},
        "verdict": {
            "loaded": m.loaded,
            "tests": m.tests,
            "problems": len(m.problems),
            "env_skips": len(m.env_skips),
            "skipped": len(m.skipped),
            "demo_failures": len(demos),
        },
        "problems": dict(sorted(m.problems.items())),
        "skipped": dict(sorted(m.skipped.items())),
        "demo_failures": dict(sorted(demos.items())),
    }


def _report_from(d: dict) -> Report:
    rep = Report(log=d["source"])
    rep.loaded, rep.tests = d["verdict"]["loaded"], d["verdict"]["tests"]
    rep.problems = dict(d["problems"])
    rep.skipped = dict(d["skipped"])
    return rep


def newest_log(directory: Path) -> Path | None:
    """The newest ``run.log`` under a reports directory (the latest gate run)."""
    logs = sorted(
        (p for p in directory.rglob("run.log") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
    )
    return logs[-1] if logs else None


def resolve_source(path: Path) -> Path | None:
    if path.is_file():
        return path
    if path.is_dir():
        return newest_log(path)
    return None


def render_text(d: dict) -> str:
    v, log = d["verdict"], d["log"]
    lines = [
        f"digest: {d['source']} — {log['bytes']} bytes, {log['lines']} lines "
        f"(suppressed {d['digest']['suppressed_lines']} derivative lines)"
    ]
    if not v["loaded"]:
        lines.append("verdict: Odoo did not load the registry/modules")
    lines.append(
        f"verdict: {'loaded' if v['loaded'] else 'not loaded'}, {v['tests']} tests, "
        f"{v['problems']} problems, {v['env_skips']} env-skips, "
        f"{v['skipped']} skipped, {v['demo_failures']} demo failures"
    )
    env = set(_report_from(d).env_skips)
    for test_id, msg in d["problems"].items():
        lines.append(f"  ✗ {test_id}: {msg}")
    for test_id, msg in d["demo_failures"].items():
        lines.append(f"  ✗ demo {test_id}: {msg}")
    for test_id, reason in d["skipped"].items():
        mark = "~ env-skip" if test_id in env else "~ skipped"
        lines.append(f"  {mark} {test_id}: {reason}")
    lines.append(f"full log: {d['source']}")
    return "\n".join(lines)


def render_json(d: dict) -> str:
    return json.dumps(d, indent=2, ensure_ascii=False) + "\n"


def render_xml(d: dict) -> str:
    """Self-describing XML view of the digest (test ids and module names are
    attribute values — dots are not legal in element names)."""
    v, log, dig = d["verdict"], d["log"], d["digest"]
    lines = [
        f"<digest source={quoteattr(d['source'])} format=\"{d['format']}\">",
        f"  <log bytes=\"{log['bytes']}\" lines=\"{log['lines']}\"/>",
        f"  <suppressed lines=\"{dig['suppressed_lines']}\"/>",
        f"  <verdict loaded=\"{str(v['loaded']).lower()}\" tests=\"{v['tests']}\""
        f" problems=\"{v['problems']}\" env_skips=\"{v['env_skips']}\""
        f" skipped=\"{v['skipped']}\" demo_failures=\"{v['demo_failures']}\"/>",
    ]
    for test_id, msg in d["problems"].items():
        lines.append(f"  <problem test={quoteattr(test_id)}>{escape(msg)}</problem>")
    for module, msg in d["demo_failures"].items():
        lines.append(f"  <demo module={quoteattr(module)}>{escape(msg)}</demo>")
    env = set(_report_from(d).env_skips)
    for test_id, reason in d["skipped"].items():
        env_attr = ' env="true"' if test_id in env else ""
        lines.append(f"  <skip test={quoteattr(test_id)}{env_attr}>{escape(reason)}</skip>")
    lines.append(f"  <full_log>{escape(d['source'])}</full_log>")
    lines.append("</digest>")
    return "\n".join(lines)
