"""Session-log analyzer: what agent tool results spend context on.

Counts and classifies the bytes of tool results in Qwen Code and Claude Code
session logs: document reads, raw log reads, test-run output, navigation,
re-reads. The same analyzer measures the baseline before the machine channel
and the state after it — the delta, not an agent's self-report, is the
token-economy evidence. Only tool results are counted: the agent's own prompts
and replies are not channel traffic. Tokens are approximated as bytes / 4.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

READ_TOOLS = {"Read", "read_file"}
SEARCH_TOOLS = {"Grep", "Glob", "grep_search", "glob"}
SHELL_TOOLS = {"Bash", "run_shell_command", "bash"}

DOCS_RE = re.compile(
    r"__rfc__\.py$"
    r"|/(rfc|plan|stories)/[^/]+\.py$"
    r"|/docs/user\.py$"
    r"|/docs/.+\.md$"
    r"|(^|/)(AGENTS|QWEN|CLAUDE)\.md$"
)
LOGS_RE = re.compile(r"\.log$|(^|/)reports/gate/")
TESTS_RE = re.compile(
    r"run_tests|gate_tests|mutate\.py|pydacc\s+(commit|gate)"
    r"|angaralink\.sh\s+\S*test|odoo-bin|--test-tags|story_screens"
)
NAV_RE = re.compile(
    r"\bpydacc\s+(map|where|refs|docs|journal|deadfields|emit)\b"
    r"|\bgit\s+(log|show|diff|blame|status|ls-files)\b"
    r"|\b(grep|rg|ag|find|fd|ls)\b"
)

CATEGORIES = ("docs", "logs", "tests", "navigation", "code", "other")


@dataclass
class Tally:
    calls: int = 0
    bytes: int = 0

    def add(self, size: int) -> None:
        self.calls += 1
        self.bytes += size


@dataclass
class Measurement:
    files: int = 0
    results: int = 0
    categories: dict[str, Tally] = field(default_factory=lambda: {c: Tally() for c in CATEGORIES})
    reads: dict[str, list[int]] = field(default_factory=dict)

    @property
    def bytes(self) -> int:
        return sum(t.bytes for t in self.categories.values())

    def reread(self) -> Tally:
        t = Tally()
        for sizes in self.reads.values():
            for size in sizes[1:]:
                t.add(size)
        return t

    def top_rereads(self, limit: int = 10) -> list[tuple[str, int, int]]:
        rows = [(p, len(s), sum(s[1:])) for p, s in self.reads.items() if len(s) > 1]
        return sorted(rows, key=lambda r: -r[2])[:limit]


def _result_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                parts.append(str(block.get("text") or ""))
        return "".join(parts)
    return ""


def _iter_entries(path: Path):
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict):
                yield entry


def _message(entry: dict):
    msg = entry.get("message")
    return msg if isinstance(msg, dict) else None


def _collect_calls(entries) -> dict[str, tuple[str, dict]]:
    """Call id → (tool name, args), from assistant entries of both formats."""
    calls: dict[str, tuple[str, dict]] = {}
    for entry in entries:
        msg = _message(entry)
        if msg is None:
            continue
        content = msg.get("content")  # Claude: [{type: tool_use, id, name, input}]
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    calls[block.get("id")] = (str(block.get("name") or ""), block.get("input") or {})
        parts = msg.get("parts")  # Qwen: [{functionCall: {id, name, args}}]
        if isinstance(parts, list):
            for part in parts:
                if isinstance(part, dict) and isinstance(part.get("functionCall"), dict):
                    fc = part["functionCall"]
                    calls[fc.get("id")] = (str(fc.get("name") or ""), fc.get("args") or {})
    return calls


def _iter_results(entries):
    """Yield (call id, result text) — Claude tool_result blocks and Qwen
    functionResponse parts."""
    for entry in entries:
        msg = _message(entry)
        if msg is None:
            continue
        content = msg.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    yield block.get("tool_use_id"), _result_text(block.get("content"))
        parts = msg.get("parts")
        if isinstance(parts, list):
            for part in parts:
                if isinstance(part, dict) and isinstance(part.get("functionResponse"), dict):
                    fr = part["functionResponse"]
                    resp = fr.get("response")
                    out = resp.get("output", "") if isinstance(resp, dict) else ""
                    yield fr.get("id"), _result_text(out)


def _classify(name: str, args: dict) -> tuple[str, str]:
    """(category, file path or ""). The path drives the re-read accounting."""
    if name in READ_TOOLS:
        path = str(args.get("file_path") or args.get("path") or "")
        if DOCS_RE.search(path):
            return "docs", path
        if LOGS_RE.search(path):
            return "logs", path
        return "code", path
    if name in SEARCH_TOOLS:
        return "navigation", ""
    if name in SHELL_TOOLS:
        cmd = str(args.get("command") or "")
        if TESTS_RE.search(cmd):
            return "tests", ""
        if NAV_RE.search(cmd):
            return "navigation", ""
    return "other", ""


def measure(paths: list[Path]) -> Measurement:
    m = Measurement()
    for path in paths:
        entries = list(_iter_entries(path))
        calls = _collect_calls(entries)
        m.files += 1
        for call_id, text in _iter_results(entries):
            name, args = calls.get(call_id, ("", {}))
            category, file_path = _classify(name, args)
            size = len(text.encode("utf-8"))
            m.results += 1
            m.categories[category].add(size)
            if file_path:
                m.reads.setdefault(file_path, []).append(size)
    return m


def _human(size: int) -> str:
    n = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{int(n)} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{size} B"


def report(m: Measurement, fmt: str = "text") -> str:
    total = m.bytes
    if fmt == "json":
        reread = m.reread()
        return json.dumps(
            {
                "files": m.files,
                "results": m.results,
                "bytes": total,
                "tokens": total // 4,
                "categories": {
                    c: {"calls": t.calls, "bytes": t.bytes, "tokens": t.bytes // 4}
                    for c, t in m.categories.items()
                },
                "reread": {"calls": reread.calls, "bytes": reread.bytes, "tokens": reread.bytes // 4},
                "top_rereads": [
                    {"path": p, "reads": n, "bytes": b} for p, n, b in m.top_rereads()
                ],
            },
            indent=2,
            ensure_ascii=False,
        )
    lines = [
        f"measure: {m.files} files, {m.results} tool results, "
        f"{_human(total)} (~{total // 4} tokens)"
    ]
    for cat in CATEGORIES:
        t = m.categories[cat]
        share = f"{100 * t.bytes / total:.0f}%" if total else "0%"
        lines.append(
            f"  {cat:<12} {t.calls:>5} calls  {_human(t.bytes):>10}  {share:>4}  (~{t.bytes // 4} tokens)"
        )
    reread = m.reread()
    if reread.calls:
        lines.append(f"  {'re-reads':<12} {reread.calls:>5} calls  {_human(reread.bytes):>10}")
        for path, count, size in m.top_rereads(5):
            lines.append(f"    {path} ×{count}  {_human(size)}")
    return "\n".join(lines)
