"""Architecture renders: ``docs render --all --out DIR`` writes one md file per document.

Layout (the path is derived from the document id and back, see :func:`doc_relpath` and
:func:`parse_relpath`)::

    DIR/index.md                       all modules
    DIR/<module>/index.md              documents of the module
    DIR/<module>/<kind>-<ident>.md     rfc-0020.md, plan-0001.md, story-0003.md
    DIR/<module>/<kind>.md             a document without a number: rfc.md (``__rfc__.py``), user.md

Every file starts with a marker line ``<!-- pydacc-render doc=<module>::<kind>[/<ident>] hash=<H> -->``
(``index=<module>`` / ``index`` for the contents). ``H`` is the last commit that touched the
source files of the document (and of the documents that supersede it: they decide its status);
a tree that is not under git (or an untracked file) falls back to a hash of the file contents.
Only files with the marker are ever replaced or removed; foreign files and directories stay.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .docs import (
    KINDS,
    Key,
    _fmt,
    effective_status,
    loaded_docs,
    loaded_stories,
    ref_md,
    render_md,
)
from .stories import render_story_md

ARCH_HEADER = "pydacc-render"
INDEX_NAME = "index.md"

_KIND_LABEL = {
    "rfc": "RFC",
    "plan": "Plan",
    "user": "Пользовательская документация",
    "story": "История",
}


def doc_relpath(key: Key) -> str:
    """``module/kind-ident.md`` (``module/kind.md`` for a document without a number)."""
    module, kind, ident = key
    return f"{module}/{kind}-{ident}.md" if ident else f"{module}/{kind}.md"


def parse_relpath(rel: str) -> Key | None:
    """Inverse of :func:`doc_relpath`; ``None`` for anything else (index, foreign files)."""
    parts = rel.split("/")
    if len(parts) != 2 or not parts[1].endswith(".md"):
        return None
    module, stem = parts[0], parts[1][: -len(".md")]
    kind, _, ident = stem.partition("-")
    if kind not in KINDS or (stem != kind and not ident):
        return None
    return (module, kind, ident)


def _link_to(known: set[Key]):
    """Relative link from any document file to the file of ``target`` (all sit one level down)."""

    def link(target: Key) -> str | None:
        return f"../{doc_relpath(target)}" if target in known else None

    return link


def _source_hash(root: Path, rels: list[str]) -> str:
    """Last commit touching any of the source files; content hash when git knows none."""
    r = subprocess.run(
        ["git", "-C", str(root), "log", "-1", "--format=%H", "--", *rels],
        capture_output=True, text=True,
    )
    commit = r.stdout.strip()
    if commit:
        return commit
    digest = hashlib.sha1()
    for rel in sorted(rels):
        digest.update(rel.encode())
        try:
            digest.update((root / rel).read_bytes())
        except OSError:
            pass
    return "sha1-" + digest.hexdigest()[:20]


def _set_hash(parts: list[str]) -> str:
    return "sets-" + hashlib.sha1("\n".join(parts).encode()).hexdigest()[:20]


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


@dataclass(frozen=True)
class _Entry:
    key: Key
    title: str
    status: str
    implementation: str
    hash: str


def _marker(what: str, hash_: str) -> str:
    return f"<!-- {ARCH_HEADER} {what} hash={hash_} -->\n\n"


def build(root: Path) -> tuple[dict[str, str], list[str]]:
    """Every file of the render: ``{path relative to DIR: text}``, plus load problems."""
    docs, sb, problems = loaded_docs(root)
    stories, story_problems = loaded_stories(root)
    known: set[Key] = {*docs, *stories}
    link = _link_to(known)

    files: dict[str, str] = {}
    entries: list[_Entry] = []
    for key in sorted([*docs, *stories], key=_sort_key):
        if key in stories:
            loc, story = stories[key]
            hash_ = _source_hash(root, [loc.rel])
            body = render_story_md(root, loc, story, link)
            entry = _Entry(key, story.title, "—", "—", hash_)
        else:
            loc, doc = docs[key]
            rels = [loc.rel] + [docs[k][0].rel for k in sb.get(key, []) if k in docs]
            hash_ = _source_hash(root, rels)
            eff = effective_status(doc, key in sb)
            body = render_md(loc, doc, eff, link)
            impl = doc.implementation.value if doc.implementation is not None else "—"
            entry = _Entry(key, doc.title, eff.value, impl, hash_)
        files[doc_relpath(key)] = _marker(f"doc={_fmt(key)}", hash_) + body
        entries.append(entry)

    by_module: dict[str, list[_Entry]] = {}
    for e in entries:
        by_module.setdefault(e.key[0], []).append(e)
    for module, items in by_module.items():
        hash_ = _set_hash([f"{_fmt(e.key)} {e.hash}" for e in items])
        files[f"{module}/{INDEX_NAME}"] = _marker(f"index={module}", hash_) + _module_index(module, items)
    root_hash = _set_hash([f"{m} {_set_hash([f'{_fmt(e.key)} {e.hash}' for e in items])}"
                           for m, items in sorted(by_module.items())])
    files[INDEX_NAME] = _marker("index", root_hash) + _root_index(by_module)
    return files, [*problems, *story_problems]


def _sort_key(key: Key) -> tuple[str, int, str]:
    return (key[0], KINDS.index(key[1]), key[2])


def _module_index(module: str, items: list[_Entry]) -> str:
    lines = [
        f"# {module} — документы", "",
        "[← Все модули](../index.md)", "",
        "| Документ | Название | Тип | Статус | Реализация |",
        "|---|---|---|---|---|",
    ]
    for e in items:
        name = doc_relpath(e.key).split("/", 1)[1]
        lines.append(
            f"| {ref_md(e.key, lambda _k, n=name: n)} | {_cell(e.title)} | {_KIND_LABEL[e.key[1]]}"
            f" | {e.status} | {e.implementation} |"
        )
    return "\n".join(lines) + "\n"


def _root_index(by_module: dict[str, list[_Entry]]) -> str:
    lines = ["# Документы по модулям", "", "| Модуль | Документов |", "|---|---|"]
    for module, items in sorted(by_module.items()):
        lines.append(f"| [`{module}`]({module}/{INDEX_NAME}) | {len(items)} |")
    return "\n".join(lines) + "\n"


def marker_hash(path: Path) -> str | None:
    """Hash in the marker of a rendered file; ``None`` when the file has no marker (or none exists)."""
    try:
        with path.open(encoding="utf-8") as fh:
            first = fh.readline()
    except (OSError, UnicodeDecodeError):
        return None
    if not first.startswith(f"<!-- {ARCH_HEADER} "):
        return None
    for part in first.split():
        if part.startswith("hash="):
            return part[len("hash="):]
    return ""


def _marked_files(out: Path) -> list[str]:
    """Files with the marker: ``*.md`` in DIR and in its first-level directories."""
    found = []
    for path in [*sorted(out.glob("*.md")), *sorted(out.glob("*/*.md"))]:
        if path.is_file() and not path.is_symlink() and marker_hash(path) is not None:
            found.append(path.relative_to(out).as_posix())
    return sorted(found)


def _new_hash(text: str) -> str:
    return text.split("\n", 1)[0].rsplit("hash=", 1)[1].split()[0]


def stale(out: Path, files: dict[str, str]) -> tuple[list[str], list[str], list[str]]:
    """(outdated, missing, extra): extra = marked files no document corresponds to any more."""
    outdated, missing = [], []
    for rel, text in sorted(files.items()):
        have = marker_hash(out / rel)
        if have is None:
            (missing if not (out / rel).exists() else outdated).append(rel)
        elif have != _new_hash(text):
            outdated.append(rel)
    extra = [rel for rel in _marked_files(out) if rel not in files]
    return outdated, missing, extra


def render_all(root: Path, out: Path, check: bool) -> int:
    """``docs render --all --out DIR`` (``check``: ``--stale``, write nothing)."""
    files, problems = build(root)
    for p in problems:
        print(f"warning: {p}", file=sys.stderr)
    if not any(parse_relpath(rel) for rel in files):
        print("docs render --all: no docs found", file=sys.stderr)
        return 2
    if check:
        outdated, missing, extra = stale(out, files)
        for label, names in (("stale", outdated), ("missing", missing), ("extra", extra)):
            if names:
                print(f"{label}: " + ", ".join(names))
        if outdated or missing or extra:
            return 1
        print("arch renders fresh")
        return 0
    foreign = [rel for rel in sorted(files) if (out / rel).is_file() and marker_hash(out / rel) is None]
    if foreign:
        print("docs render --all: refusing to overwrite files without the pydacc-render marker: "
              + ", ".join(foreign), file=sys.stderr)
        return 2
    extra = [rel for rel in _marked_files(out) if rel not in files]
    for rel in extra:
        (out / rel).unlink()
        parent = (out / rel).parent
        if parent != out and not any(parent.iterdir()):
            parent.rmdir()
    for rel, text in files.items():
        path = out / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    n_docs = sum(1 for rel in files if parse_relpath(rel) is not None)
    n_modules = len({rel.split("/", 1)[0] for rel in files if "/" in rel})
    print(f"rendered {n_docs} documents of {n_modules} modules to {out}"
          + (f" (removed {len(extra)} obsolete files)" if extra else ""))
    return 0
