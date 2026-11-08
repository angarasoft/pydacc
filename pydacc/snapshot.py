"""Registry snapshot: load the docs registry once, reuse until the tree changes.

``loaded_docs``/``loaded_stories`` re-import every doc module on each call —
the same waste the old ``map`` scan had. A long-lived process (the MCP server)
holds one snapshot: the registry is imported on the first call and reused while
the doc sources keep the same content hash. This is the dacc invariant «снимок
пересобирается по хэшу», applied to the doc import.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from .docs import _load_all, _superseded_by, discover

# Text files the docs checks read by CONTENT; everything else (screenshots)
# affects them only by presence/size.
_TEXT_SUFFIXES = {".py", ".xml", ".md", ".json", ".toml", ".csv", ".txt"}


def tree_fingerprint(root: Path) -> str:
    """Hash of everything the checks and the role queries read: every file under
    ``addons/`` (text by content, the rest by size), the configuration and the
    access snapshots wherever the project keeps them."""
    h = hashlib.sha1()
    paths: list[Path] = []
    addons = root / "addons"
    if addons.is_dir():
        paths += sorted(p for p in addons.rglob("*") if p.is_file() and "__pycache__" not in p.parts)
    config = root / "pydacc.toml"
    if config.is_file():
        paths.append(config)
        from .config import load_roles_config

        try:
            snaps = load_roles_config(root).snapshots
        except ValueError:
            snaps = None
        if snaps and (root / snaps).is_dir() and not (root / snaps).resolve().is_relative_to(addons.resolve()):
            paths += sorted(p for p in (root / snaps).glob("*.txt"))
    for path in paths:
        h.update(path.relative_to(root).as_posix().encode("utf-8"))
        h.update(b"\0")
        if path.suffix in _TEXT_SUFFIXES:
            try:
                data = path.read_bytes()
            except OSError:
                data = b""
            h.update(data)
        else:
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
            h.update(str(size).encode("ascii"))
        h.update(b"\0")
    return h.hexdigest()


def run_check(root: Path) -> tuple[list[str], list[str]]:
    """The docs-check composition: (hard problems, soft warnings).

    ``validate`` + ``freshness`` + ``help_freshness`` (problems) and
    ``warnings`` (soft) — the single source both the CLI and the MCP tool use.
    """
    from .docs import freshness, validate, warnings
    from .evidence import evidence_check
    from .help import help_freshness
    from .roles import roles_check

    problems = validate(root) + freshness(root) + help_freshness(root)
    soft = warnings(root)
    ev_hard, ev_soft = evidence_check(root)
    role_hard, role_soft = roles_check(root)
    return problems + ev_hard + role_hard, soft + ev_soft + role_soft


class DocsSnapshot:
    """Cached docs registry, invalidated by the content of the doc sources."""

    def __init__(self, root: Path):
        self._root = root
        self._key: str | None = None
        self._loaded: tuple | None = None

    def _fingerprint(self) -> str:
        h = hashlib.sha1()
        for loc in discover(self._root):
            h.update(loc.rel.encode("utf-8"))
            h.update(b"\0")
            try:
                data = loc.path.read_bytes()
            except OSError:
                data = b""
            h.update(data)
            h.update(b"\0")
        return h.hexdigest()

    def load(self) -> tuple:
        """The ``_load_all`` tuple, recomputed only when the docs changed."""
        key = self._fingerprint()
        if self._loaded is None or key != self._key:
            self._loaded = _load_all(self._root)
            self._key = key
        return self._loaded

    def registry(self) -> tuple:
        """(docs, superseded_by, stories, problems) — the view consumers need."""
        _, _, docs, stories, problems = self.load()
        return docs, _superseded_by(docs), stories, problems


class CheckSnapshot:
    """Cached docs-check result, invalidated by everything the checks read.

    ``docs check`` spends its time in the derived indexes (menu XML, test AST,
    help-export freshness), not the import — so the whole result is cached, not
    just the registry. Text files are hashed by content; screenshots only by
    presence/size (the checks verify they exist, never read their bytes).
    """

    def __init__(self, root: Path):
        self._root = root
        self._key: str | None = None
        self._result: tuple[list[str], list[str]] | None = None

    def _fingerprint(self) -> str:
        return tree_fingerprint(self._root)

    def check(self) -> tuple[list[str], list[str]]:
        key = self._fingerprint()
        if self._result is None or key != self._key:
            self._result = run_check(self._root)
            self._key = key
        return self._result
