"""gettext gap analysis: what the template has that the translation misses.

Generic gettext tooling (``msgmerge``/``msgfmt``/``msgattrib``), no Odoo
runtime. The runner — exporting the ``.pot`` from a loaded module on a temporary
database — stays in the project, exactly like the test-run runner.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path

_UNTRANSLATED_RE = re.compile(r"(\d+) untranslated")


def _merged(po: Path, pot: Path, tmp: str) -> tuple[Path, str | None]:
    """msgmerge po into pot; (merged path, error message or None)."""
    merged = Path(tmp) / "merged.po"
    res = subprocess.run(
        ["msgmerge", "-q", "--no-fuzzy-matching", "-o", str(merged), str(po), str(pot)],
        capture_output=True, text=True,
    )
    if res.returncode:
        return merged, (res.stderr.strip().splitlines()[0] if res.stderr.strip() else "msgmerge: error")
    return merged, None


def po_gaps(po: Path, pot: Path) -> int | str:
    """Number of template strings without a translation (or an error string).

    ``po`` missing = everything untranslated. Ported from the pilot's testkit."""
    if not pot.is_file():
        return "error: no pot file"
    if not po.is_file():
        return (
            sum(1 for ln in pot.read_text(encoding="utf-8").splitlines() if ln.startswith('msgid "'))
            - 1  # header
        )
    with tempfile.TemporaryDirectory() as tmp:
        merged, err = _merged(po, pot, tmp)
        if err:
            return err
        out = subprocess.run(
            ["msgfmt", "--statistics", "-o", "/dev/null", str(merged)],
            capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"},
        ).stderr
        m = _UNTRANSLATED_RE.search(out)
        return int(m.group(1)) if m else 0


def _parse_untranslated(path: Path) -> list[dict]:
    """Untranslated msgids with their ``#:`` source locations, from a po file.

    Непереведённым считается msgstr без единого непустого продолжения:
    многострочный ``msgstr ""`` + ``"текст"`` — перевод, а не пробел."""
    out: list[dict] = []
    locations: list[str] = []
    msgid: str | None = None
    msgstr: str | None = None
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("#:"):
            locations.extend(line[2:].strip().split())
        elif line.startswith("msgid "):
            msgid = line[6:].strip().strip('"')
            msgstr = None
        elif line.startswith("msgstr "):
            msgstr = line[7:].strip().strip('"')
        elif msgstr is not None and line.startswith('"'):
            msgstr += line.strip().strip('"')
        elif not line.strip():
            if msgid and msgstr == "":
                out.append({"msgid": msgid, "locations": locations})
            msgid, msgstr, locations = None, None, []
    if msgid and msgstr == "":
        out.append({"msgid": msgid, "locations": locations})
    return out


def untranslated(po: Path, pot: Path) -> list[dict] | str:
    """Untranslated msgids with their source locations.

    ``po`` missing = every template string is untranslated (locations from the
    pot). Otherwise msgmerge + msgattrib keep only the untranslated entries."""
    if not pot.is_file():
        return "error: no pot file"
    if not po.is_file():
        return _parse_untranslated(pot)
    with tempfile.TemporaryDirectory() as tmp:
        merged, err = _merged(po, pot, tmp)
        if err:
            return err
        filtered = Path(tmp) / "untranslated.po"
        res = subprocess.run(
            ["msgattrib", "--untranslated", "-o", str(filtered), str(merged)],
            capture_output=True, text=True,
        )
        if res.returncode:
            return "msgattrib: error"
        if not filtered.is_file():  # нет непереведённых — msgattrib не пишет файл
            return []
        return _parse_untranslated(filtered)
