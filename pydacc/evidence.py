"""Effective implementation: computed from declared evidence, not hand-written.

A requirement's ``evidence`` (models, XML ids) and ``tests`` (dotted test ids)
declare what its implementation claims to have produced. This module resolves
them against the static registry and computes the effective status:

- ``planned`` — nothing declared;
- ``implemented`` — everything declared resolves (models/xml ids exist, tests
  resolve to a file/class/method);
- ``in_progress`` — declared, but some of it does not resolve.

``docs check`` then flags a requirement whose hand-written ``implementation``
disagrees with the computed one, and warns when a PLANNED requirement's text
names a model that exists but is not declared in evidence (the reverse drift).
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

from .docs import loaded_docs
from .introspect_ast import scan
from .spec import Implementation, Requirement
from .stories import _TestIndex, modules

_MODEL_RE = re.compile(r"\b[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*){1,2}\b")


def model_registry(root: Path) -> set[str]:
    """``_name`` of every project model (addons only, no vendored code)."""
    return {m.name for m in scan(root, addons_only=True)}


def xmlid_registry(root: Path) -> set[str]:
    """Every ``module.id`` defined by the project's XML data files."""
    ids: set[str] = set()
    addons = root / "addons"
    if addons.is_dir():
        for path in addons.rglob("*.xml"):
            if "__pycache__" in path.parts:
                continue
            rel = path.relative_to(root).parts
            module = rel[2] if len(rel) >= 3 else ""
            try:
                tree = ET.parse(path)
            except ET.ParseError:
                continue
            for elem in tree.iter():
                eid = elem.get("id")
                if eid:
                    ids.add(eid if "." in eid else f"{module}.{eid}")
    return ids


def effective_implementation(
    req: Requirement,
    models: set[str],
    xmlids: set[str],
    test_index: _TestIndex,
) -> Implementation:
    """The status the declared evidence computes to.

    No evidence/tests declared → the author's hand-written value (legacy: the
    migration is gradual, nothing to compute). Otherwise: implemented when
    everything declared resolves, in_progress when some of it does not.
    """
    if not req.evidence and not req.tests:
        return req.implementation or Implementation.PLANNED
    for ev in req.evidence:
        if ev.kind == "model" and ev.name not in models:
            return Implementation.IN_PROGRESS
        if ev.kind == "xmlid" and ev.name not in xmlids:
            return Implementation.IN_PROGRESS
    for test_id in req.tests:
        if test_index.problem(test_id) is not None:
            return Implementation.IN_PROGRESS
    return Implementation.IMPLEMENTED


class EvidenceContext:
    """Lazily built model/xmlid/test registries, cached per process.

    The point-query path (``docs query``) needs the same effective status the
    check enforces, without rescanning on every call — so a long-lived process
    (the MCP server) holds one context.
    """

    def __init__(self, root: Path):
        self._root = root
        self._ready = False

    def _ensure(self) -> None:
        if not self._ready:
            mods, _ = modules(self._root)
            self._mods = mods
            self._models = model_registry(self._root)
            self._xmlids = xmlid_registry(self._root)
            self._index = _TestIndex(self._root, mods)
            self._ready = True

    def effective(self, req: Requirement) -> Implementation:
        self._ensure()
        return effective_implementation(req, self._models, self._xmlids, self._index)


def evidence_check(root: Path) -> tuple[list[str], list[str]]:
    """(hard problems, soft warnings) of evidence-based implementation.

    Hard (only for requirements that declared evidence/tests — opt-in, so the
    migration is gradual): the hand-written axis disagrees with the computed
    one. Soft (always): a PLANNED requirement whose text names an existing
    model not declared in evidence.
    """
    docs, _, _ = loaded_docs(root)
    if not docs:
        return [], []
    mods, _ = modules(root)
    models = model_registry(root)
    xmlids = xmlid_registry(root)
    index = _TestIndex(root, mods)

    hard: list[str] = []
    soft: list[str] = []
    for key, (loc, doc) in docs.items():
        for q in doc.requirements:
            declared = bool(q.evidence or q.tests)
            if declared and q.implementation is not None:
                eff = effective_implementation(q, models, xmlids, index)
                if q.implementation is not eff:
                    hard.append(
                        f"{loc.rel}: requirement {q.ident}: implementation "
                        f"{q.implementation.value} but evidence computes {eff.value}"
                    )
            if q.implementation is Implementation.PLANNED:
                text = " ".join([q.what, q.affects, *q.used_in, q.target])
                mentioned = {t for t in _MODEL_RE.findall(text) if t in models}
                declared_models = {e.name for e in q.evidence if e.kind == "model"}
                missing = sorted(mentioned - declared_models)
                if missing:
                    soft.append(
                        f"{loc.rel}: requirement {q.ident}: PLANNED but model(s) "
                        f"{', '.join(missing)} exist — add to evidence"
                    )
    return hard, soft
