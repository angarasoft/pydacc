import json
import tempfile
import unittest
from pathlib import Path

from pydacc.cli import main
from pydacc.query import QueryError, render_xml, run_query
from pydacc.spec import PRIORITIES  # noqa: F401 — держит импорт спецификации рядом

SECTIONS_PY = (
    "sections=(" + ", ".join(f'Section("{t}", "body")' for t in (
        "Резюме", "Мотивация", "Контракт", "Альтернативы",
        "Security", "Performance", "Verification", "Change Log",
    )) + ")"
)


def _tree() -> Path:
    root = Path(tempfile.mkdtemp())
    mod = root / "addons" / "base" / "hrm_core"
    mod.mkdir(parents=True)
    (mod / "__rfc__.py").write_text(
        "from pydacc.spec import rfc, Section, Status\n"
        'RFC = rfc(module="hrm_core", title="HRM core", status=Status.ACCEPTED,'
        ' summary="Ядро кадрового учёта.", ' + SECTIONS_PY + ", invariants=(\"INV-1\",))\n",
        encoding="utf-8",
    )
    dec = mod / "rfc"
    dec.mkdir()
    (dec / "0001.py").write_text(
        "from pydacc.spec import rfc, Section, Status, ref, req, Implementation\n"
        'RFC = rfc(module="hrm_core", title="Приём на работу", status=Status.ACCEPTED,'
        ' summary="Механизм приёма.", ' + SECTIONS_PY + ",\n"
        "    requirements=(\n"
        "        req('HRM-EFF-01', 'Ежемесячный отчёт по остаткам отпусков',\n"
        "            why='Требование ТК', affects='Отчёты', used_in=('menu_reports',),\n"
        "            priority='P0', target='hrm_core', implementation=Implementation.PLANNED),\n"
        "        req('HRM-EFF-02', 'Суммарный учёт отпусков',\n"
        "            why='Экономия', affects='Расчёты', used_in=('hrm_summarized',),\n"
        "            priority='P1', target='hrm_summarized', implementation=Implementation.IN_PROGRESS),\n"
        "    ))\n",
        encoding="utf-8",
    )
    (dec / "0002.py").write_text(
        "from pydacc.spec import rfc, Section, Status, ref\n"
        'RFC = rfc(module="hrm_core", title="Приём v2", status=Status.DRAFT,'
        ' summary="Переосмысление приёма.", ' + SECTIONS_PY + ",\n"
        '    supersedes=(ref("hrm_core", "rfc", "0001"),))\n',
        encoding="utf-8",
    )
    stories = mod / "stories"
    stories.mkdir()
    (stories / "0003.py").write_text(
        "from pydacc.spec import ref, scenario, step, story\n"
        'STORY = story(module="hrm_core", title="Приём на работу",\n'
        "    role='кадровик', goal='оформить приём', benefit='работник в штате',\n"
        '    implements=(ref("hrm_core", "rfc", "0001"),), requirements=("HRM-EFF-01",),\n'
        "    steps=('Открыть «Сотрудники»', step('Открыть карточку', 'static/description/stories/hire_1.png')),\n"
        "    scenarios=(scenario('S1', 'работник без назначения', 'кадровик принимает',\n"
        "        'создано назначение', tests=('hrm_core.tests.test_hire.TestHire.test_hire',),\n"
        "        title='Приём с будущей даты'),))\n",
        encoding="utf-8",
    )
    return root


class RunQueryTest(unittest.TestCase):
    def test_doc_card(self):
        payload = run_query(_tree(), module="hrm_core", kind="rfc", ident="0001")
        self.assertEqual(len(payload), 1)
        card = payload[0]
        self.assertEqual(card["key"], "hrm_core::rfc/0001")
        self.assertEqual(card["status"], "accepted")
        self.assertEqual(card["effective_status"], "superseded")
        self.assertEqual(card["superseded_by"], ["hrm_core::rfc/0002"])
        self.assertEqual(card["requirements"], 2)

    def test_contract_card(self):
        payload = run_query(_tree(), module="hrm_core", kind="rfc", ident="")
        self.assertEqual(payload[0]["key"], "hrm_core::rfc")
        self.assertEqual(payload[0]["effective_status"], "accepted")

    def test_all_cards_of_module(self):
        payload = run_query(_tree(), module="hrm_core")
        keys = {p["key"] for p in payload}
        self.assertEqual(
            keys, {"hrm_core::rfc", "hrm_core::rfc/0001", "hrm_core::rfc/0002", "hrm_core::story/0003"}
        )

    def test_status_part(self):
        payload = run_query(_tree(), module="hrm_core", kind="rfc", ident="0001", part="status")
        self.assertEqual(payload[0]["declared"], "accepted")
        self.assertEqual(payload[0]["effective"], "superseded")
        self.assertEqual(payload[0]["superseded_by"], ["hrm_core::rfc/0002"])

    def test_requirements_part_and_filters(self):
        tree = _tree()
        payload = run_query(tree, module="hrm_core", kind="rfc", ident="0001", part="requirements")
        self.assertEqual([q["ident"] for q in payload[0]["requirements"]], ["HRM-EFF-01", "HRM-EFF-02"])

        p0 = run_query(tree, module="hrm_core", part="requirements", priority="P0")
        self.assertEqual([q["ident"] for q in p0[0]["requirements"]], ["HRM-EFF-01"])

        planned = run_query(tree, module="hrm_core", part="requirements", implementation="planned")
        self.assertEqual([q["ident"] for q in planned[0]["requirements"]], ["HRM-EFF-01"])

    def test_req_search_full_fields(self):
        tree = _tree()
        payload = run_query(tree, req="HRM-EFF-01")
        self.assertEqual(len(payload), 1)
        match = payload[0]
        self.assertEqual(match["doc"], "hrm_core::rfc/0001")
        self.assertEqual(match["why"], "Требование ТК")
        self.assertEqual(match["used_in"], ["menu_reports"])
        self.assertEqual(match["priority"], "P0")

    def test_story_scenarios(self):
        payload = run_query(_tree(), kind="story", part="scenarios")
        s = payload[0]["scenarios"][0]
        self.assertEqual(s["ident"], "S1")
        self.assertEqual(s["title"], "Приём с будущей даты")
        self.assertEqual(s["tests"], ["hrm_core.tests.test_hire.TestHire.test_hire"])

    def test_story_steps_and_implements(self):
        tree = _tree()
        steps = run_query(tree, kind="story", part="steps")
        self.assertEqual(steps[0]["steps"][1]["screenshot"], "static/description/stories/hire_1.png")
        impl = run_query(tree, kind="story", part="implements")
        self.assertEqual(impl[0]["implements"], ["hrm_core::rfc/0001"])
        self.assertEqual(impl[0]["requirements"], ["HRM-EFF-01"])

    def test_story_card(self):
        payload = run_query(_tree(), kind="story", part="card")
        card = payload[0]
        self.assertEqual(card["key"], "hrm_core::story/0003")
        self.assertEqual(card["scenarios"], 1)
        self.assertEqual(card["steps"], 2)

    def test_errors(self):
        tree = _tree()
        with self.assertRaises(QueryError):
            run_query(tree, module="nope")
        with self.assertRaises(QueryError):
            run_query(tree, req="NOPE-42")
        with self.assertRaises(QueryError):
            run_query(tree, part="requirements", priority="P9")
        with self.assertRaises(QueryError):
            run_query(tree, kind="story", part="invariants")
        with self.assertRaises(QueryError):
            run_query(tree, module="hrm_core", part="requirements", priority="P2")

    def test_no_match_hints_modules_with_docs(self):
        tree = _tree()
        with self.assertRaises(QueryError) as ctx:
            run_query(tree, module="nope")
        self.assertIn("no docs match the query", str(ctx.exception))
        self.assertIn("modules with docs: hrm_core", str(ctx.exception))

    def test_no_match_without_any_docs(self):
        empty = Path(tempfile.mkdtemp())
        with self.assertRaises(QueryError) as ctx:
            run_query(empty, module="nope")
        self.assertIn("no modules have docs", str(ctx.exception))


def _cli(root: Path, *argv: str) -> tuple[int, str, str]:
    import contextlib
    import io
    import os

    out, err = io.StringIO(), io.StringIO()
    cwd = os.getcwd()
    os.chdir(root)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["docs", "query", *argv])
    finally:
        os.chdir(cwd)
    return code, out.getvalue(), err.getvalue()


class QueryCliTest(unittest.TestCase):
    def test_card_text(self):
        code, out, _ = _cli(_tree(), "--module", "hrm_core", "--kind", "rfc", "--ident", "0001")
        self.assertEqual(code, 0)
        self.assertIn("hrm_core::rfc/0001 [accepted→superseded]", out)
        self.assertIn("superseded by hrm_core::rfc/0002", out)

    def test_card_json(self):
        code, out, _ = _cli(_tree(), "--module", "hrm_core", "--kind", "rfc", "--ident", "0001",
                            "--format", "json")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data[0]["effective_status"], "superseded")

    def test_req_text(self):
        code, out, _ = _cli(_tree(), "--req", "HRM-EFF-01")
        self.assertEqual(code, 0)
        self.assertIn("HRM-EFF-01 · hrm_core::rfc/0001 · P0 · planned", out)
        self.assertIn("why: Требование ТК", out)

    def test_requirements_filter_text(self):
        code, out, _ = _cli(_tree(), "--part", "requirements", "--priority", "P0")
        self.assertEqual(code, 0)
        self.assertIn("HRM-EFF-01 P0 planned", out)
        self.assertNotIn("HRM-EFF-02", out)

    def test_scenarios_text(self):
        code, out, _ = _cli(_tree(), "--kind", "story", "--part", "scenarios")
        self.assertEqual(code, 0)
        self.assertIn("S1 «Приём с будущей даты»", out)
        self.assertIn("tests: hrm_core.tests.test_hire.TestHire.test_hire", out)

    def test_no_match_exit_2(self):
        code, _, err = _cli(_tree(), "--module", "nope")
        self.assertEqual(code, 2)
        self.assertIn("no docs match", err)

    def test_bad_filter_exit_2(self):
        code, _, err = _cli(_tree(), "--part", "requirements", "--priority", "P9")
        self.assertEqual(code, 2)
        self.assertIn("unknown priority", err)


class QueryXmlTest(unittest.TestCase):
    def _et(self, payload: list[dict], part: str):
        import xml.etree.ElementTree as ET

        return ET.fromstring(render_xml(payload, part))

    def test_doc_card_xml(self):
        root = self._et(run_query(_tree(), module="hrm_core", kind="rfc", ident="0001"), "card")
        self.assertEqual(root.tag, "answer")
        self.assertEqual(root.get("part"), "card")
        self.assertEqual(root.get("count"), "1")
        doc = root.find("doc")
        self.assertEqual(doc.findtext("key"), "hrm_core::rfc/0001")
        self.assertEqual(doc.findtext("status"), "accepted")
        self.assertEqual(doc.findtext("effective_status"), "superseded")
        self.assertEqual(doc.findtext("superseded_by/item"), "hrm_core::rfc/0002")
        self.assertEqual(doc.findtext("requirements"), "2")

    def test_req_match_xml(self):
        root = self._et(run_query(_tree(), req="HRM-EFF-01"), "req")
        r = root.find("requirement")
        self.assertEqual(r.findtext("doc"), "hrm_core::rfc/0001")
        self.assertEqual(r.findtext("priority"), "P0")
        self.assertEqual(r.findtext("used_in/item"), "menu_reports")

    def test_story_scenarios_xml(self):
        root = self._et(run_query(_tree(), kind="story", part="scenarios"), "scenarios")
        s = root.find("story/scenarios/scenario")
        self.assertEqual(s.findtext("ident"), "S1")
        self.assertEqual(s.findtext("title"), "Приём с будущей даты")
        self.assertEqual(s.findtext("tests/test"), "hrm_core.tests.test_hire.TestHire.test_hire")

    def test_status_and_requirements_xml(self):
        tree = _tree()
        root = self._et(run_query(tree, module="hrm_core", kind="rfc", ident="0001", part="status"), "status")
        st = root.find("status")
        self.assertEqual(st.findtext("declared"), "accepted")
        self.assertEqual(st.findtext("effective"), "superseded")
        root = self._et(
            run_query(tree, module="hrm_core", part="requirements", priority="P0"), "requirements"
        )
        reqs = root.findall("doc/requirements/requirement")
        self.assertEqual([r.findtext("ident") for r in reqs], ["HRM-EFF-01"])

    def test_xml_escapes_markup(self):
        root_dir = Path(tempfile.mkdtemp())
        mod = root_dir / "addons" / "base" / "m"
        mod.mkdir(parents=True)
        (mod / "__rfc__.py").write_text(
            "from pydacc.spec import rfc, Status\n"
            'RFC = rfc(module="m", title="A & B <тест>", status=Status.DRAFT, summary="x & y")\n',
            encoding="utf-8",
        )
        doc = self._et(run_query(root_dir, module="m", kind="rfc"), "card").find("doc")
        self.assertEqual(doc.findtext("title"), "A & B <тест>")

    def test_cli_xml(self):
        code, out, _ = _cli(_tree(), "--module", "hrm_core", "--kind", "rfc", "--ident", "0001",
                            "--format", "xml")
        self.assertEqual(code, 0)
        import xml.etree.ElementTree as ET

        root = ET.fromstring(out)
        self.assertEqual(root.get("part"), "card")
        self.assertEqual(root.findtext("doc/key"), "hrm_core::rfc/0001")

    def test_cli_req_xml(self):
        code, out, _ = _cli(_tree(), "--req", "HRM-EFF-01", "--format", "xml")
        self.assertEqual(code, 0)
        import xml.etree.ElementTree as ET

        root = ET.fromstring(out)
        self.assertEqual(root.get("part"), "req")
        self.assertEqual(root.findtext("requirement/ident"), "HRM-EFF-01")


if __name__ == "__main__":
    unittest.main()
