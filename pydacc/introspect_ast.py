"""Static introspection: the cheap catalog for agents (no Odoo runtime).

Finds Odoo models (classes with `_name` or `_inherit`) in Python sources. The
authoritative catalog for the gate comes from runtime introspection (a later
slice); this one answers agent queries fast.
"""

from __future__ import annotations

import ast
import os
import warnings
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Model:
    name: str            # Odoo `_name`, or the class name when only `_inherit`
    klass: str           # Python class name
    module: str          # nearest package dir name
    path: str            # path relative to the scan root
    inherit: tuple[str, ...]
    fields: tuple[str, ...]


def _str_constant(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _target(stmt: ast.stmt) -> str | None:
    if isinstance(stmt, ast.Assign):
        targets = stmt.targets
    elif isinstance(stmt, ast.AnnAssign):
        targets = [stmt.target]
    else:
        return None
    for target in targets:
        if isinstance(target, ast.Name):
            return target.id
    return None


def _parse_source(source: str) -> ast.AST | None:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        try:
            return ast.parse(source)
        except SyntaxError:
            return None


def _is_venv(path: Path) -> bool:
    return (path / "pyvenv.cfg").is_file()


def _py_files(root: Path, addons_only: bool) -> list[Path]:
    """Python sources worth introspecting, sorted.

    Virtualenvs (detected by ``pyvenv.cfg`` — they sit at arbitrary paths such
    as ``run/env``, not only ``.venv``), caches and VCS data never carry the
    project's models and are pruned before parsing. ``addons_only`` walks only
    ``root/addons``: vendored code (``build/odoo``) is parsed only for the
    explicit ``--all`` view.
    """
    top = root / "addons" if addons_only else root
    if not top.is_dir():
        return []
    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(top):
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in ("__pycache__", ".git", ".venv") and not _is_venv(Path(dirpath) / d)
        )
        files += [Path(dirpath) / name for name in filenames if name.endswith(".py")]
    return sorted(files)


def scan(root: Path, addons_only: bool = False) -> list[Model]:
    """Static model catalog. ``addons_only`` limits the walk to ``root/addons``
    (the default view of ``map``); the full tree keeps vendored code but never
    virtualenvs or caches."""
    models: list[Model] = []
    for path in _py_files(root, addons_only):
        try:
            source = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        tree = _parse_source(source)
        if tree is None:
            continue
        module = path.parent.name
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            name = None
            inherit: list[str] = []
            fields: list[str] = []
            for stmt in node.body:
                target = _target(stmt)
                if target is None or not isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                    continue
                value = getattr(stmt, "value", None)
                if target == "_name":
                    name = _str_constant(value)
                elif target == "_inherit":
                    if isinstance(value, (ast.List, ast.Tuple)):
                        inherit += [v for v in map(_str_constant, value.elts) if v is not None]
                    else:
                        v = _str_constant(value)
                        if v is not None:
                            inherit.append(v)
                elif target == "_fields" and isinstance(value, ast.Dict):
                    fields = [
                        key.value
                        for key in value.keys
                        if isinstance(key, ast.Constant) and isinstance(key.value, str)
                    ]
            if name or inherit:
                models.append(
                    Model(
                        name=name or node.name,
                        klass=node.name,
                        module=module,
                        path=str(path.relative_to(root)),
                        inherit=tuple(inherit),
                        fields=tuple(fields),
                    )
                )
    return models
