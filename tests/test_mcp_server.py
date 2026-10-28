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


if __name__ == "__main__":
    unittest.main()
