import json
import tempfile
import unittest
from pathlib import Path

from pydacc.odoo.digest import (
    digest_text,
    newest_log,
    render_json,
    render_text,
    render_xml,
    resolve_source,
)
from pydacc.odoo.logparse import Report, demo_failures, parse_log


def _log(text: str) -> Path:
    root = Path(tempfile.mkdtemp())
    path = root / "run.log"
    path.write_text(text, encoding="utf-8")
    return path


OK_LOG = """2026-10-28 10:00:00,000 100 INFO ? odoo.modules.registry: module loaded
2026-10-28 10:00:01,000 100 INFO ? odoo: 0 failed, 0 error(s) of 12 tests when loading database angaralink_gate_1
"""

FAIL_LOG = """2026-10-28 10:00:00,000 100 INFO ? odoo.modules.registry: module loaded
2026-10-28 10:00:01,000 100 ERROR ? odoo.addons.hrm_core.tests.test_appoint.TestAppoint.test_hire: FAIL
Traceback (most recent call last):
  File "addons/base/hrm_core/tests/test_appoint.py", line 30, in test_hire
    self.assertEqual(rec.state, "done")
AssertionError: 'draft' != 'done'
2026-10-28 10:00:02,000 100 ERROR ? Failure example of test test_hire (odoo.addons.hrm_core.tests.test_appoint.TestAppoint.test_hire) in module hrm_core.
2026-10-28 10:00:02,000 100 ERROR ? odoo.addons.hrm_core.tests.test_appoint.TestAppoint.test_hire: AssertionError: 'draft' != 'done' in test_hire
2026-10-28 10:00:03,000 100 ERROR ? Failed: odoo.addons.hrm_core.tests.test_appoint.TestAppoint.test_hire - AssertionError: 'draft' != 'done'
2026-10-28 10:00:04,000 100 INFO ? 1 failed, 0 error(s) of 12 tests when loading database angaralink_gate_1
"""

FIXTURE_LOG = """2026-10-28 10:00:00,000 100 INFO ? odoo.modules.registry: module loaded
2026-10-28 10:00:01,000 100 ERROR ? setUpClass (odoo.addons.bpm_core.tests.test_route.TestRoute) failed
2026-10-28 10:00:02,000 100 ERROR ? Error: setUpClass (odoo.addons.bpm_core.tests.test_route.TestRoute) - psycopg2.errors.UndefinedTable
2026-10-28 10:00:03,000 100 INFO ? 0 failed, 1 error(s) of 12 tests when loading database angaralink_gate_1
"""

SKIP_LOG = """2026-10-28 10:00:00,000 100 INFO ? odoo.modules.registry: module loaded
2026-10-28 10:00:01,000 100 INFO ? skipped odoo.addons.hrm_core.tests.test_ui.TestUi.test_click : chrome not found
2026-10-28 10:00:02,000 100 INFO ? skipped odoo.addons.hrm_core.tests.test_x.TestX.test_slow : needs demo data
2026-10-28 10:00:03,000 100 INFO ? 0 failed, 0 error(s) of 12 tests when loading database angaralink_gate_1
"""

NOT_LOADED_LOG = """2026-10-28 10:00:00,000 100 CRITICAL ? odoo.service.server: Failed to load registry
2026-10-28 10:00:01,000 100 CRITICAL ? Traceback (most recent call last):
"""

DEMO_LOG = """2026-10-28 10:00:00,000 100 WARNING ? odoo.modules.loading: Module hrm_core demo data failed to install, installed without demo data
Traceback (most recent call last):
  File "addons/base/hrm_core/data/menu.xml", line 5, in _tag_record
    f_val = self.id_get(f_ref)
odoo.exceptions.ValidationError: Поле не найдено
2026-10-28 10:00:01,000 100 INFO ? odoo: 0 failed, 0 error(s) of 3 tests when loading database x
"""


class ParseLogTest(unittest.TestCase):
    def test_ok_log(self):
        rep = parse_log(OK_LOG)
        self.assertTrue(rep.loaded)
        self.assertEqual(rep.tests, 12)
        self.assertEqual(rep.problems, {})

    def test_failure_extracted(self):
        rep = parse_log(FAIL_LOG)
        self.assertEqual(rep.tests, 12)
        key = "odoo.addons.hrm_core.tests.test_appoint.TestAppoint.test_hire"
        self.assertIn(key, rep.problems)
        self.assertIn("AssertionError", rep.problems[key])

    def test_fixture_failure_fails_whole_class(self):
        rep = parse_log(FIXTURE_LOG)
        key = "setUpClass (odoo.addons.bpm_core.tests.test_route.TestRoute)"
        self.assertIn(key, rep.problems)
        self.assertTrue(rep.failed("odoo.addons.bpm_core.tests.test_route.TestRoute.test_a"))
        self.assertFalse(rep.failed("odoo.addons.other.tests.Test.test_a"))

    def test_skips_and_env(self):
        rep = parse_log(SKIP_LOG)
        self.assertEqual(len(rep.skipped), 2)
        self.assertEqual(len(rep.env_skips), 1)
        self.assertIn("chrome", list(rep.env_skips.values())[0])

    def test_not_loaded(self):
        rep = parse_log(NOT_LOADED_LOG)
        self.assertFalse(rep.loaded)

    def test_demo_failures_root_cause(self):
        demos = demo_failures(DEMO_LOG)
        self.assertEqual(list(demos), ["hrm_core"])
        self.assertIn("ValidationError", demos["hrm_core"])
        self.assertIn("Поле не найдено", demos["hrm_core"])


class DigestTest(unittest.TestCase):
    def test_digest_of_failure(self):
        d = digest_text(FAIL_LOG, "reports/gate/1/run.log")
        self.assertEqual(d["source"], "reports/gate/1/run.log")
        self.assertEqual(d["verdict"]["tests"], 12)
        self.assertEqual(d["verdict"]["problems"], 1)
        self.assertEqual(d["log"]["lines"], len(FAIL_LOG.splitlines()))
        self.assertEqual(
            d["digest"]["suppressed_lines"],
            d["log"]["lines"] - d["digest"]["lines"],
        )
        text = render_text(d)
        self.assertIn("reports/gate/1/run.log", text)      # путь к полному логу
        self.assertIn("suppressed", text)                  # точное число подавленных
        self.assertIn("test_hire", text)

    def test_digest_json_roundtrip(self):
        d = digest_text(FAIL_LOG, "x/run.log")
        data = json.loads(render_json(d))
        self.assertEqual(data["verdict"]["problems"], 1)
        self.assertEqual(data["format"], 1)

    def test_digest_not_loaded(self):
        d = digest_text(NOT_LOADED_LOG, "x/run.log")
        self.assertFalse(d["verdict"]["loaded"])
        self.assertIn("did not load", render_text(d))

    def test_digest_demo_and_env_skip(self):
        d = digest_text(DEMO_LOG + SKIP_LOG, "x/run.log")
        self.assertEqual(d["verdict"]["demo_failures"], 1)
        self.assertEqual(d["verdict"]["env_skips"], 1)
        text = render_text(d)
        self.assertIn("demo hrm_core", text)
        self.assertIn("env-skip", text)

    def test_newest_log_in_directory(self):
        root = Path(tempfile.mkdtemp())
        (root / "a").mkdir()
        (root / "b").mkdir()
        (root / "a" / "run.log").write_text(OK_LOG, encoding="utf-8")
        import os, time
        newer = root / "b" / "run.log"
        newer.write_text(FAIL_LOG, encoding="utf-8")
        os.utime(newer, (time.time() + 10, time.time() + 10))
        self.assertEqual(resolve_source(root), newer)
        self.assertEqual(resolve_source(newer), newer)
        self.assertIsNone(resolve_source(root / "nope"))

    def test_failed_helper_on_ported_report(self):
        rep = parse_log(FIXTURE_LOG)
        self.assertIsInstance(rep, Report)


ESC_LOG = """2026-10-28 10:00:00,000 100 INFO ? odoo.modules.registry: module loaded
2026-10-28 10:00:03,000 100 ERROR ? Failed: odoo.addons.hrm_core.tests.test_esc.TestEsc.test_esc - AssertionError: a < b & c
2026-10-28 10:00:04,000 100 INFO ? 1 failed, 0 error(s) of 12 tests when loading database x
"""


class DigestXmlTest(unittest.TestCase):
    def test_xml_parses_and_carries_fields(self):
        import xml.etree.ElementTree as ET

        d = digest_text(FAIL_LOG, "reports/gate/1/run.log")
        root = ET.fromstring(render_xml(d))
        self.assertEqual(root.tag, "digest")
        self.assertEqual(root.get("source"), "reports/gate/1/run.log")
        self.assertEqual(root.find("verdict").get("tests"), "12")
        self.assertEqual(root.find("verdict").get("loaded"), "true")
        problems = root.findall("problem")
        self.assertEqual(len(problems), 1)
        self.assertTrue(problems[0].get("test").endswith("test_hire"))
        self.assertIn("AssertionError", problems[0].text)
        self.assertEqual(root.findtext("full_log"), "reports/gate/1/run.log")
        self.assertEqual(root.find("suppressed").get("lines"), str(d["digest"]["suppressed_lines"]))

    def test_xml_escapes_markup_in_messages(self):
        import xml.etree.ElementTree as ET

        d = digest_text(ESC_LOG, "x/run.log")
        problem = ET.fromstring(render_xml(d)).find("problem")
        self.assertIn("a < b & c", problem.text)

    def test_xml_env_skip_and_demo(self):
        import xml.etree.ElementTree as ET

        d = digest_text(DEMO_LOG + SKIP_LOG, "x/run.log")
        root = ET.fromstring(render_xml(d))
        self.assertEqual(root.find("demo").get("module"), "hrm_core")
        self.assertIn("ValidationError", root.find("demo").text)
        skips = root.findall("skip")
        envs = [s for s in skips if s.get("env") == "true"]
        self.assertEqual(len(envs), 1)
        self.assertIn("chrome", envs[0].text)

    def test_cli_xml_format(self):
        import contextlib
        import io
        import os
        import xml.etree.ElementTree as ET

        from pydacc.cli import main

        log = _log(FAIL_LOG)
        out, err = io.StringIO(), io.StringIO()
        cwd = os.getcwd()
        os.chdir(log.parent.parent)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = main(["digest", str(log), "--format", "xml"])
        finally:
            os.chdir(cwd)
        self.assertEqual(code, 0)
        self.assertEqual(ET.fromstring(out.getvalue()).tag, "digest")


if __name__ == "__main__":
    unittest.main()
