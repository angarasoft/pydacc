"""mcp_server without the SDK installed: the base install stays dependency-free.

The full protocol round-trip is probed live (a venv with the ``mcp`` extra);
these unit tests cover what the repo itself can guarantee — importing the
module and the CLI refusing gracefully when the SDK is absent.
"""

import contextlib
import importlib.util
import io
import unittest

MCP_INSTALLED = importlib.util.find_spec("mcp") is not None


class McpServerTest(unittest.TestCase):
    def test_module_imports_without_sdk(self):
        # базовая установка не тянет SDK: модуль импортируется всегда
        import pydacc.mcp_server  # noqa: F401

    @unittest.skipIf(MCP_INSTALLED, "the mcp SDK is installed — the refusal path is untestable")
    def test_missing_sdk_refuses_with_hint(self):
        from pydacc.mcp_server import MISSING, _require_sdk

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                _require_sdk()
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("pydacc[mcp]", err.getvalue())
        self.assertIn("pydacc[mcp]", MISSING)

    @unittest.skipIf(MCP_INSTALLED, "the mcp SDK is installed — the refusal path is untestable")
    def test_cli_mcp_exits_2_with_hint(self):
        from pydacc.cli import main

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                main(["mcp"])
        # main() прокидывает SystemExit от mcp_server; код — 2
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("pydacc[mcp]", err.getvalue())


class CapTest(unittest.TestCase):
    def test_short_text_untouched(self):
        from pydacc.mcp_server import _cap

        self.assertEqual(_cap("short answer"), "short answer")

    def test_long_text_truncated_at_line_boundary(self):
        from pydacc.mcp_server import ANSWER_BUDGET, _cap

        lines = [f"line {i:04d} " + "x" * 40 for i in range(2000)]
        text = "\n".join(lines)
        out = _cap(text)
        self.assertLessEqual(len(out), ANSWER_BUDGET + 120)
        self.assertIn("answer truncated", out)
        self.assertIn("refine the query", out)
        self.assertTrue(out.endswith("for the full output)"))
        # обрезано по границе строки: каждая строка целая
        for ln in out.splitlines()[:-1]:
            self.assertTrue(ln.startswith("line ") or ln.startswith("…"))

    def test_omitted_count_is_exact(self):
        from pydacc.mcp_server import _cap

        text = "a\n" * 500  # 1000 chars, под бюджетом — не обрезается
        self.assertEqual(_cap(text), text)

    def test_no_newline_single_huge_line(self):
        from pydacc.mcp_server import ANSWER_BUDGET, _cap

        text = "x" * (ANSWER_BUDGET * 2)
        out = _cap(text)
        self.assertIn("answer truncated", out)


class ConfigToolRunTest(unittest.TestCase):
    """`_run_config_tool` is pure subprocess — testable without the SDK."""

    def test_runs_command_and_substitutes_params(self):
        from pathlib import Path

        from pydacc.mcp_server import _run_config_tool

        tool = {
            "name": "echo", "description": "",
            "command": ["python3", "-c", "import sys; print(sys.argv[1])", "{x}"],
            "params": {"x": "значение"},
        }
        self.assertEqual(_run_config_tool(Path("."), tool, {"x": "hello"}), "hello")

    def test_nonzero_exit_reports_error(self):
        from pathlib import Path

        from pydacc.mcp_server import _run_config_tool

        tool = {"name": "f", "description": "", "command": ["python3", "-c", "import sys; sys.exit(3)"], "params": {}}
        out = _run_config_tool(Path("."), tool, {})
        self.assertIn("error (exit 3)", out)

    def test_missing_command(self):
        from pathlib import Path

        from pydacc.mcp_server import _run_config_tool

        tool = {"name": "f", "description": "", "command": ["no-such-binary-xyz"], "params": {}}
        self.assertIn("not found", _run_config_tool(Path("."), tool, {}))


if __name__ == "__main__":
    unittest.main()
