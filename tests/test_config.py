import tempfile
import unittest
from pathlib import Path

from pydacc.config import load_checks, load_mcp_tools, load_snapshot_links


class ConfigTest(unittest.TestCase):
    def test_absent_returns_none(self):
        self.assertIsNone(load_checks(Path(tempfile.mkdtemp())))

    def test_reads_checks(self):
        root = Path(tempfile.mkdtemp())
        (root / "pydacc.toml").write_text(
            '[[checks]]\nname = "foo"\ncommand = ["python3", "-c", "pass"]\n'
        )
        checks = load_checks(root)
        self.assertEqual(len(checks), 1)
        self.assertEqual(checks[0].name, "foo")
        self.assertEqual(checks[0].command, ["python3", "-c", "pass"])
        self.assertFalse(checks[0].snapshot)

    def test_snapshot_flag_and_links(self):
        root = Path(tempfile.mkdtemp())
        (root / "pydacc.toml").write_text(
            '[snapshot]\nlink = ["run/env", "build"]\n\n'
            '[[checks]]\nname = "lint"\ncommand = ["true"]\nsnapshot = true\n'
        )
        self.assertTrue(load_checks(root)[0].snapshot)
        self.assertEqual(load_snapshot_links(root), ["run/env", "build"])

    def test_no_links_by_default(self):
        self.assertEqual(load_snapshot_links(Path(tempfile.mkdtemp())), [])


class McpToolsConfigTest(unittest.TestCase):
    def test_no_mcp_tools_by_default(self):
        self.assertEqual(load_mcp_tools(Path(tempfile.mkdtemp())), [])

    def test_reads_mcp_tools(self):
        root = Path(tempfile.mkdtemp())
        (root / "pydacc.toml").write_text(
            '[[mcp-tools]]\nname = "gate_status"\ndescription = "Состояние гейта (read-only)."\n'
            'command = ["python3", "scripts/gate_status.py"]\n\n'
            '[[mcp-tools]]\nname = "i18n_gaps"\ndescription = "Непереведённые строки."\n'
            'command = ["python3", "scripts/i18n_gaps.py", "--module", "{module}"]\n'
            'params = { module = "имя модуля" }\n'
        )
        tools = load_mcp_tools(root)
        self.assertEqual([t["name"] for t in tools], ["gate_status", "i18n_gaps"])
        self.assertEqual(tools[0]["command"], ["python3", "scripts/gate_status.py"])
        self.assertEqual(tools[0]["params"], {})
        self.assertEqual(tools[1]["params"], {"module": "имя модуля"})

    def test_bad_name_rejected(self):
        root = Path(tempfile.mkdtemp())
        (root / "pydacc.toml").write_text(
            '[[mcp-tools]]\nname = "Bad-Name"\ncommand = ["true"]\n'
        )
        with self.assertRaises(ValueError):
            load_mcp_tools(root)

    def test_keyword_param_rejected(self):
        root = Path(tempfile.mkdtemp())
        (root / "pydacc.toml").write_text(
            '[[mcp-tools]]\nname = "ok"\ncommand = ["true"]\nparams = { class = "x" }\n'
        )
        with self.assertRaises(ValueError):
            load_mcp_tools(root)


if __name__ == "__main__":
    unittest.main()
