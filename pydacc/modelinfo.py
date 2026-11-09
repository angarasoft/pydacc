"""Static point queries over the project's own code: models, XML records, tests.

No Odoo runtime — the registry would be the authoritative source, but these
answer the agent's question ("where is a field declared, who inherits the
model, where is a menu defined, which tests cover a module") from the AST and
the XML data files, cheaply and without a database.
"""

from __future__ import annotations

import ast
import os
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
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


_FRAMEWORK_FIELDS = frozenset({"id", "display_name", "create_uid", "create_date", "write_uid", "write_date"})
_INDEX_SKIP_DIRS = {"tests", "rfc", "plan", "stories", "docs", "static", "__pycache__", "migrations", "i18n"}


@dataclass
class ModelIndex:
    """Which models and fields the project's own code declares (one AST pass).

    ``declared`` — models with a ``_name`` of the project; ``extended`` — models
    the project only extends (``_inherit`` without ``_name``: platform models);
    ``fields`` — the fields of the classes of a model, extensions included;
    ``parents`` — what a model inherits (``_inherit`` mixins, ``_inherits``).
    """

    declared: set[str] = field(default_factory=set)
    extended: set[str] = field(default_factory=set)
    fields: dict[str, set[str]] = field(default_factory=dict)
    parents: dict[str, set[str]] = field(default_factory=dict)
    comodels: dict[str, dict[str, str]] = field(default_factory=dict)     # model -> Many2one field -> comodel

    def comodel(self, model: str, path: str) -> str | None:
        """The model a field path ends in, following its Many2one fields through the
        model and its project-declared parents (``None`` when a step is not found)."""
        for segment in path.split("."):
            found = None
            seen: set[str] = set()
            stack = [model]
            while stack and found is None:
                name = stack.pop()
                if name in seen:
                    continue
                seen.add(name)
                found = self.comodels.get(name, {}).get(segment)
                stack.extend(self.parents.get(name, ()))
            if found is None:
                return None
            model = found
        return model

    def known(self, model: str) -> bool:
        return model in self.declared or model in self.extended

    def fields_of(self, model: str) -> tuple[set[str], bool] | None:
        """``(fields, complete)`` of a known model, ``None`` for an unknown one. The
        fields are the project's own, those of its project-declared parents and the
        framework's; ``complete`` is False when a parent comes from outside the
        project (a mixin, a delegate): a field not found may be that parent's."""
        if not self.known(model):
            return None
        seen: set[str] = set()
        stack = [model]
        out = set(_FRAMEWORK_FIELDS)
        complete = True
        while stack:
            name = stack.pop()
            if name in seen:
                continue
            seen.add(name)
            if name not in self.declared and name != model:
                complete = False
                continue
            out |= self.fields.get(name, set())
            stack.extend(self.parents.get(name, ()))
        if model not in self.declared:
            complete = False      # a platform model the project extends: most fields are not ours
        return out, complete


def _dict_keys(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Dict):
        return [k.value for k in node.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)]
    return []


def model_index(root: Path, modules, skip_layers=()) -> ModelIndex:
    """Scan the product code of ``modules`` (``{name: ModuleInfo}`` of
    :func:`pydacc.stories.modules`), leaving out ``skip_layers`` and non-code dirs."""
    index = ModelIndex()
    for info in sorted(modules.values(), key=lambda m: m.name):
        if info.layer in skip_layers:
            continue
        for dirpath, dirnames, filenames in os.walk(info.path):
            dirnames[:] = sorted(d for d in dirnames if d not in _INDEX_SKIP_DIRS)
            for fname in sorted(filenames):
                if not fname.endswith(".py"):
                    continue
                try:
                    text = (Path(dirpath) / fname).read_text(encoding="utf-8")
                    if "_name" not in text and "_inherit" not in text:
                        continue
                    tree = ast.parse(text)
                except (SyntaxError, UnicodeDecodeError, OSError):
                    continue
                for node in tree.body:
                    if isinstance(node, ast.ClassDef):
                        _index_class(index, node)
    return index


def _index_class(index: ModelIndex, node: ast.ClassDef) -> None:
    name, inherit = _class_targets(node)
    delegates: list[str] = []
    for stmt in node.body:
        if (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
                and isinstance(stmt.targets[0], ast.Name) and stmt.targets[0].id == "_inherits"):
            delegates = _dict_keys(stmt.value)
    if name:
        target, mixins = name, [i for i in inherit if i != name]
        index.declared.add(name)
    elif inherit:
        target, mixins = inherit[0], inherit[1:]
        index.extended.add(target)
    else:
        return
    index.parents.setdefault(target, set()).update(mixins, delegates)
    index.fields.setdefault(target, set()).update(f[0] for f in _field_decls(node))
    index.comodels.setdefault(target, {}).update(_many2one_targets(node))


def _many2one_targets(node: ast.ClassDef) -> dict[str, str]:
    """``x = fields.Many2one('model', …)`` / ``comodel_name='model'`` → {x: 'model'}."""
    out: dict[str, str] = {}
    for stmt in node.body:
        if not (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name)
                and isinstance(stmt.value, ast.Call) and isinstance(stmt.value.func, ast.Attribute)
                and stmt.value.func.attr == "Many2one" and isinstance(stmt.value.func.value, ast.Name)
                and stmt.value.func.value.id == "fields"):
            continue
        call = stmt.value
        args = list(call.args[:1]) + [k.value for k in call.keywords if k.arg == "comodel_name"]
        if args and isinstance(args[0], ast.Constant) and isinstance(args[0].value, str):
            out[stmt.targets[0].id] = args[0].value
    return out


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
