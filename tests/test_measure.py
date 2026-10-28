import json
import tempfile
import unittest
from pathlib import Path

from pydacc.measure import Measurement, measure, report


def _claude_log(path: Path, calls: list[dict], results: list[dict]) -> None:
    """Claude Code format: assistant tool_use blocks, user tool_result blocks."""
    lines = [
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": calls},
        },
        {
            "type": "user",
            "message": {"role": "user", "content": results},
        },
    ]
    path.write_text("\n".join(json.dumps(l) for l in lines), encoding="utf-8")


def _qwen_log(path: Path, calls: list[dict], results: list[dict]) -> None:
    """Qwen Code format: functionCall parts, functionResponse parts."""
    lines = [
        {"type": "assistant", "message": {"role": "model", "parts": [
            {"functionCall": c} for c in calls
        ]}},
        {"type": "tool_result", "message": {"role": "user", "parts": [
            {"functionResponse": r} for r in results
        ]}},
    ]
    path.write_text("\n".join(json.dumps(l) for l in lines), encoding="utf-8")


class MeasureTest(unittest.TestCase):
    def _tmp(self) -> Path:
        return Path(tempfile.mkdtemp())

    def test_claude_format_categories(self):
        root = self._tmp()
        _claude_log(
            root / "s.jsonl",
            calls=[
                {"type": "tool_use", "id": "1", "name": "Read",
                 "input": {"file_path": "/p/addons/base/m/rfc/0001.py"}},
                {"type": "tool_use", "id": "2", "name": "Bash",
                 "input": {"command": "python3 scripts/run_tests.py hrm_core"}},
            ],
            results=[
                {"type": "tool_result", "tool_use_id": "1", "content": "x" * 100},
                {"type": "tool_result", "tool_use_id": "2", "content": "y" * 200},
            ],
        )
        m = measure([root / "s.jsonl"])
        self.assertEqual(m.files, 1)
        self.assertEqual(m.results, 2)
        self.assertEqual(m.categories["docs"].bytes, 100)
        self.assertEqual(m.categories["tests"].bytes, 200)

    def test_qwen_format_categories(self):
        root = self._tmp()
        _qwen_log(
            root / "s.jsonl",
            calls=[
                {"id": "c1", "name": "run_shell_command",
                 "args": {"command": "./run/angaralink.sh pydacc map"}},
                {"id": "c2", "name": "run_shell_command",
                 "args": {"command": "make coffee"}},
            ],
            results=[
                {"id": "c1", "name": "run_shell_command", "response": {"output": "a" * 50}},
                {"id": "c2", "name": "run_shell_command", "response": {"output": "b" * 10}},
            ],
        )
        m = measure([root / "s.jsonl"])
        self.assertEqual(m.categories["navigation"].bytes, 50)
        self.assertEqual(m.categories["other"].bytes, 10)

    def test_logs_and_code_reads(self):
        root = self._tmp()
        _claude_log(
            root / "s.jsonl",
            calls=[
                {"type": "tool_use", "id": "1", "name": "read_file",
                 "input": {"file_path": "/p/reports/gate/1/run.log"}},
                {"type": "tool_use", "id": "2", "name": "read_file",
                 "input": {"file_path": "/p/addons/base/m/models.py"}},
                {"type": "tool_use", "id": "3", "name": "Read",
                 "input": {"file_path": "/p/AGENTS.md"}},
                {"type": "tool_use", "id": "4", "name": "Read",
                 "input": {"file_path": "/p/docs/architecture/module_map.md"}},
                {"type": "tool_use", "id": "5", "name": "Read",
                 "input": {"file_path": "/p/addons/base/m/docs/user.py"}},
            ],
            results=[
                {"type": "tool_result", "tool_use_id": "1", "content": "l" * 1000},
                {"type": "tool_result", "tool_use_id": "2", "content": "c" * 500},
                {"type": "tool_result", "tool_use_id": "3", "content": "d" * 300},
                {"type": "tool_result", "tool_use_id": "4", "content": "m" * 700},
                {"type": "tool_result", "tool_use_id": "5", "content": "u" * 250},
            ],
        )
        m = measure([root / "s.jsonl"])
        self.assertEqual(m.categories["logs"].bytes, 1000)
        self.assertEqual(m.categories["code"].bytes, 500)
        self.assertEqual(m.categories["docs"].bytes, 300 + 700 + 250)

    def test_rereads_counted_beyond_first(self):
        root = self._tmp()
        _qwen_log(
            root / "s.jsonl",
            calls=[
                {"id": "c1", "name": "read_file",
                 "args": {"file_path": "/p/addons/base/m/__rfc__.py"}},
                {"id": "c2", "name": "read_file",
                 "args": {"file_path": "/p/addons/base/m/__rfc__.py"}},
            ],
            results=[
                {"id": "c1", "name": "read_file", "response": {"output": "x" * 400}},
                {"id": "c2", "name": "read_file", "response": {"output": "x" * 400}},
            ],
        )
        m = measure([root / "s.jsonl"])
        self.assertEqual(m.reread().calls, 1)
        self.assertEqual(m.reread().bytes, 400)

    def test_report_json(self):
        m = Measurement()
        m.files, m.results = 1, 1
        m.categories["docs"].add(120)
        data = json.loads(report(m, "json"))
        self.assertEqual(data["files"], 1)
        self.assertEqual(data["categories"]["docs"]["bytes"], 120)
        self.assertEqual(data["categories"]["docs"]["tokens"], 30)

    def test_report_text_mentions_categories(self):
        m = Measurement()
        m.categories["tests"].add(2048)
        out = report(m, "text")
        self.assertIn("tests", out)
        self.assertIn("2.0 KB", out)

    def test_directory_scan_skips_ledger(self):
        root = self._tmp()
        (root / "chats").mkdir()
        _qwen_log(root / "chats" / "s.jsonl", [], [])
        (root / "chats" / "s.ledger.jsonl").write_text("{}\n", encoding="utf-8")
        m = measure(sorted(root.rglob("*.jsonl")))
        self.assertEqual(m.files, 2)  # фильтр ledger — на стороне CLI-команды
        from pydacc.cli import _cmd_measure
        import contextlib, io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = _cmd_measure([str(root)], "text")
        self.assertEqual(rc, 0)
        self.assertIn("1 files", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
