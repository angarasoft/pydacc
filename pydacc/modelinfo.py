"""Static point queries over the project's own code: models, XML records, tests.

No Odoo runtime — the registry would be the authoritative source, but these
answer the agent's question ("where is a field declared, who inherits the
model, where is a menu defined, which tests cover a module") from the AST and
the XML data files, cheaply and without a database.
"""

from __future__ import annotations

import ast
import xml.etree.ElementTree as ET
from pathlib import Path


def _module_dir(root: Path, module: str) -> Path | None:
    addons = root / "addons"
    if not addons.is_dir():
        return None
    for layer in addons.iterdir():
        if not layer.is_dir():
            continue
        d = layer / module
        if d.is_dir():
            return d
    return None


def _module_of(root: Path, path: Path) -> str:
    """The Odoo module name of a file under ``addons/<layer>/<module>/…``."""
    parts = path.relative_to(root).parts
    return parts[2] if len(parts) >= 3 else ""


def _class_targets(node: ast.ClassDef) -> tuple[str | None, list[str]]:
    """(_name, _inherit list) of a class, from its literal assignments."""
    name = None
    inherit: list[str] = []
    for stmt in node.body:
        if not isinstance(stmt, ast.Assign) or len(stmt.targets) != 1:
            continue
        target = stmt.targets[0]
        if not isinstance(target, ast.Name):
            continue
        value = stmt.value
        if target.id == "_name" and isinstance(value, ast.Constant) and isinstance(value.value, str):
            name = value.value
        elif target.id == "_inherit":
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                inherit.append(value.value)
            elif isinstance(value, (ast.List, ast.Tuple)):
                for elt in value.elts:
                    if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                        inherit.append(elt.value)
    return name, inherit


def _field_decls(node: ast.ClassDef) -> list[tuple[str, str, int]]:
    """(name, type, lineno) of ``x = fields.Xxx(...)`` declarations."""
    out: list[tuple[str, str, int]] = []
    for stmt in node.body:
        if not isinstance(stmt, ast.Assign) or len(stmt.targets) != 1:
            continue
        target = stmt.targets[0]
        if not isinstance(target, ast.Name):
            continue
        value = stmt.value
        if (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Attribute)
            and isinstance(value.func.value, ast.Name)
            and value.func.value.id == "fields"
        ):
            out.append((target.id, value.func.attr, stmt.lineno))
    return out


def model_fields(root: Path, model: str) -> dict:
    """Fields of a model with their type and declaring module, plus who
    inherits the model — aggregated across modules, from the AST."""
    base: list[dict] = []
    inherited_by: list[dict] = []
    fields: list[dict] = []
    addons = root / "addons"
    if addons.is_dir():
        for path in sorted(addons.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            except (SyntaxError, UnicodeDecodeError, OSError):
                continue
            module = _module_of(root, path)
            rel = path.relative_to(root).as_posix()
            for node in tree.body:
                if not isinstance(node, ast.ClassDef):
                    continue
                name, inherit = _class_targets(node)
                is_base = name == model
                is_ext = model in inherit
                if not (is_base or is_ext):
                    continue
                entry = {"class": node.name, "module": module, "path": rel}
                if is_base:
                    entry["inherit"] = ",".join(inherit) if inherit else ""
                    base.append(entry)
                if is_ext:
                    entry["inherit"] = model
                    inherited_by.append(entry)
                for fname, ftype, lineno in _field_decls(node):
                    fields.append(
                        {"name": fname, "type": ftype, "module": module, "path": rel, "lineno": lineno}
                    )
    fields.sort(key=lambda f: f["name"])
    return {
        "model": model,
        "base": base,
        "inherited_by": inherited_by,
        "fields": fields,
    }


def _full_id(module: str, raw: str) -> str:
    return raw if "." in raw else f"{module}.{raw}"


def xmlid(root: Path, name: str) -> dict:
    """Where an XML id (record/menuitem/template/…) is defined and who inherits
    it. ``name`` is ``module.id`` or a bare id searched across every module."""
    full = name if "." in name else None

    def matches(raw: str, module: str) -> bool:
        f = _full_id(module, raw)
        return f == full if full is not None else f.rsplit(".", 1)[-1] == name

    definitions: list[dict] = []
    inherited_by: list[dict] = []
    addons = root / "addons"
    if addons.is_dir():
        for path in sorted(addons.rglob("*.xml")):
            if "__pycache__" in path.parts:
                continue
            try:
                tree = ET.parse(path)
            except ET.ParseError:
                continue
            module = _module_of(root, path)
            rel = path.relative_to(root).as_posix()
            for elem in tree.iter():
                eid = elem.get("id")
                if eid and matches(eid, module):
                    definitions.append(
                        {"element": elem.tag, "module": module, "path": rel,
                         "model": elem.get("model", "")}
                    )
                ih = elem.get("inherit_id")
                if ih and matches(ih, module):
                    inherited_by.append(
                        {"element": elem.tag, "module": module, "path": rel, "inherit_id": _full_id(module, ih)}
                    )
    definitions.sort(key=lambda d: d["path"])
    inherited_by.sort(key=lambda d: d["path"])
    return {"xmlid": name, "definitions": definitions, "inherited_by": inherited_by}


def module_tests(root: Path, module: str) -> dict:
    """Test files of a module: their classes and methods (flat ``tests/*.py``,
    the same shape `docs check` resolves test ids against)."""
    mod_dir = _module_dir(root, module)
    files: list[dict] = []
    if mod_dir is not None and (mod_dir / "tests").is_dir():
        for path in sorted((mod_dir / "tests").glob("*.py")):
            if "__pycache__" in path.parts:
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            except (SyntaxError, UnicodeDecodeError, OSError):
                continue
            classes = []
            for node in tree.body:
                if not isinstance(node, ast.ClassDef):
                    continue
                methods = sorted(
                    f.name for f in node.body
                    if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
                )
                classes.append({"name": node.name, "methods": methods})
            files.append(
                {"path": path.relative_to(root).as_posix(), "classes": classes}
            )
    return {"module": module, "files": files}


# --- text rendering ---------------------------------------------------------


def render_model_fields_text(d: dict) -> str:
    lines = [f"model {d['model']}"]
    for b in d["base"]:
        inh = f" (inherit {b['inherit']})" if b.get("inherit") else ""
        lines.append(f"  base: {b['module']}.{b['class']}{inh} — {b['path']}")
    for b in d["inherited_by"]:
        lines.append(f"  inherited by: {b['module']}.{b['class']} — {b['path']}")
    lines.append(f"  fields ({len(d['fields'])}):")
    for f in d["fields"]:
        lines.append(f"    {f['name']:<20} {f['type']:<12} {f['module']}  ({f['path']}:{f['lineno']})")
    return "\n".join(lines)


def render_xmlid_text(d: dict) -> str:
    lines = [f"xmlid {d['xmlid']}"]
    if not d["definitions"]:
        lines.append("  not defined")
    for x in d["definitions"]:
        model = f" (model {x['model']})" if x["model"] else ""
        lines.append(f"  defined: <{x['element']}>{model} {x['path']}")
    for x in d["inherited_by"]:
        lines.append(f"  inherited by: <{x['element']} inherit_id={x['inherit_id']}> {x['path']}")
    return "\n".join(lines)


def render_tests_text(d: dict) -> str:
    n_files = len(d["files"])
    n_classes = sum(len(f["classes"]) for f in d["files"])
    lines = [f"module {d['module']} — {n_files} test files, {n_classes} classes"]
    for f in d["files"]:
        lines.append(f"  {f['path']}:")
        for c in f["classes"]:
            methods = ", ".join(c["methods"]) if c["methods"] else "(no methods)"
            lines.append(f"    {c['name']}: {methods}")
    return "\n".join(lines)
