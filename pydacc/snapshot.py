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
