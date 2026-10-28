"""Odoo test-log parsing: the platform knowledge, ported from the pilot.

Reads what Odoo 20 writes into a test run log: the summary line, per-test
failures and errors (including setUpClass/setUpModule fixtures), skips and
demo-data install failures with their root causes. Pure text in, `Report`
out — no runner, database or project layout involved.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

RESULT_RE = re.compile(r"(\d+) failed, (\d+) error\(s\) of (\d+) tests when loading database")
# Тест или подготовка его класса/модуля (setUpClass (odoo.addons.…TestX)).
PROBLEM_RE = re.compile(
    r"\b(Failed|Error): ((?:setUpClass|setUpModule) \(odoo\.addons\.[\w.]+\)|odoo\.addons\.[^\n]*?) - (.*)$", re.M)
NOT_LOADED_RE = re.compile(r"Failed to load registry|Failed to initialize database")
SKIP_RE = re.compile(r" skipped (\S+) : (.*)$", re.M)
# Пропуск из-за окружения (нет браузера/websocket-client) — не зелёный тест, а непроверенный.
ENV_SKIP_RE = re.compile(r"websocket-client|[Cc]hrome|devtools|dev tools")
# Ошибка подготовки класса или модуля тестов: «setUpClass (odoo.addons.m.tests.f.TestX)».
FIXTURE_RE = re.compile(r"^(?:setUpClass|setUpModule) \((?P<scope>[\w.]+)\)")

DEMO_FAILED_RE = re.compile(r"Module (\S+) demo data failed to install")
LOG_LINE_RE = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", re.M)
EXCEPTION_LINE_RE = re.compile(r"^[A-Za-z_][\w.]*: \S")


@dataclass
class Report:
    """Parsed verdict of one Odoo test run log."""

    log: str = ""
    loaded: bool = False
    tests: int = 0
    # test id → краткое сообщение
    problems: dict[str, str] = field(default_factory=dict)
    # Класс.метод → причина пропуска
    skipped: dict[str, str] = field(default_factory=dict)

    @property
    def env_skips(self) -> dict[str, str]:
        return {t: r for t, r in self.skipped.items() if ENV_SKIP_RE.search(r)}

    def failed(self, test_id: str) -> bool:
        """Тест упал — сам или вместе с классом/модулем: ошибка setUpClass (setUpModule)
        означает, что ни один тест класса (модуля) не прошёл."""
        for t in self.problems:
            if t == test_id or t.startswith(test_id + " "):
                return True
            fixture = FIXTURE_RE.match(t)
            if fixture and test_id.startswith(fixture["scope"] + "."):
                return True
        return False


def parse_log(text: str, test: bool = True, log: str = "") -> Report:
    """Отчёт по логу Odoo: загрузился ли реестр, сколько тестов, что упало."""
    rep = Report(log=log)
    m = RESULT_RE.search(text)
    rep.loaded = not NOT_LOADED_RE.search(text) and (m is not None or not test)
    if m:
        rep.tests = int(m.group(3))
    for kind, test_id, msg in PROBLEM_RE.findall(text):
        rep.problems[test_id] = f"{kind}: {msg.strip()}"
    for test_id, reason in SKIP_RE.findall(text):
        rep.skipped[test_id] = reason.strip()
    if rep.loaded and m and (int(m.group(1)) or int(m.group(2))) and not rep.problems:
        rep.problems["?"] = "есть падения, но не удалось разобрать лог"
    return rep


def demo_failures(text: str) -> dict[str, str]:
    """Модули, чьё демо не установилось (Odoo ставит их без демо и идёт дальше),
    → суть ошибки из трейсбека: исходное исключение, место в файле данных и
    сообщение (например, текст ValidationError)."""
    result: dict[str, str] = {}
    for m in DEMO_FAILED_RE.finditer(text):
        nxt = LOG_LINE_RE.search(text, m.end())
        block = text[m.end():nxt.start() if nxt else len(text)]
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        exc = [i for i, ln in enumerate(lines) if EXCEPTION_LINE_RE.match(ln)]
        if not exc:
            result[m.group(1)] = " | ".join(lines[-2:])
            continue
        parts = [lines[exc[0]]]
        if exc[-1] != exc[0]:
            parts.append(lines[exc[-1]])
        after = lines[exc[-1] + 1] if exc[-1] + 1 < len(lines) else ""
        if after and not after.startswith("<") and after != "View error context:":
            parts.append(after)
        result[m.group(1)] = " | ".join(parts)
    return result
