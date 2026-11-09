"""Static access matrix of an Odoo 20 project — built without Odoo.

The project's access rules are data: ``res.groups`` records (``implied_ids``),
``security/ir.access.csv`` and menu items. This module reads them from the
files a module's manifest loads (``data``) and answers, for a set of groups:
what can they do on which model (and with which domain) and which menus do
they see. Nothing here knows the project's roles, its groups or its models —
those are data of the modules; pydacc only knows the platform:

- ``res.groups`` records in every form the data files use for ``implied_ids`` /
  ``implied_by_ids`` (``(4, ref)``, ``(6, 0, [...])``, ``Command.link`` …);
- ``ir.access.csv``: a row WITH a group is a permission (rows OR together, the
  domains too), a row WITHOUT a group is a restriction (ANDs with everything);
- a menu is visible when its groups (none = everyone) meet the user's, its action
  exists and, for a window/server/report action over a project model, the user
  may read the model; ancestors become visible with it and must themselves pass
  the group filter (``ir.ui.menu._visible_menu_ids`` + ``load_menus``);
- the groups of module ``base`` (the platform's own implications).

A form the builder does not know is reported as a problem (``unsupported form``)
— never silently ignored: a wrong matrix is worse than none.
"""

from __future__ import annotations

import ast
import csv
import io
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from xml.parsers import expat

from ..stories import ModuleInfo, dependency_order, modules
from .domains import ALL, NONE, PARENT, UNKNOWN, Classified, classify, is_unknown, region_and, region_or

OPS = "crud"
RESTRICTED_NAMES = ("res.groups", "ir.ui.menu", "ir.access")  # models a <function>/<delete> must not touch
DEBUG_ONLY_GROUPS = frozenset({"base.group_no_one"})  # without debug mode the menus ignore them

# Odoo 20 ``base/security/base_groups.xml``: who implies whom among the platform's
# own groups (the only groups a project may reference without declaring them).
BASE_GROUPS_IMPLIED: dict[str, tuple[str, ...]] = {
    "base.group_user": ("base.group_no_one", "base.group_everyone"),
    "base.group_user_regular": (),
    "base.group_erp_manager": ("base.group_user", "base.group_partner_manager"),
    "base.group_sanitize_override": (),
    "base.group_system": (
        "base.group_erp_manager", "base.group_sanitize_override",
        "base.group_no_one", "base.group_allow_export",
    ),
    "base.group_multi_company": (),
    "base.group_multi_currency": (),
    "base.group_no_one": (),
    "base.group_allow_export": (),
    "base.group_partner_manager": ("base.group_user",),
    "base.group_portal": ("base.group_everyone",),
    "base.group_public": ("base.group_everyone",),
    "base.group_everyone": (),
}

_MODEL_ACTIONS = {  # action model -> field with the model it works on
    "ir.actions.act_window": "res_model",
    "ir.actions.report": "model",
}
_OTHER_ACTIONS = {"ir.actions.server", "ir.actions.client", "ir.actions.act_url"}
_WATCHED_CSV = {"res.groups.csv", "ir.ui.menu.csv"}
_CSV_COLUMNS = {
    "id", "name", "model_id", "model_id:id", "group_id/id", "group_id:id",
    "operation", "domain", "active", "note",
}
_PRECHECK = ("res.groups", "ir.ui.menu", "menuitem", "ir.actions.", "<report", "ir.access")
_SKIP_DIRS = {"tests", "rfc", "plan", "stories", "docs", "static", "__pycache__", "migrations"}


# --------------------------------------------------------------------------
# XML with line numbers (ElementTree does not keep them)


class Node:
    """An XML element with the line it starts on."""

    __slots__ = ("tag", "attrib", "children", "line", "_text")

    def __init__(self, tag: str, attrib: dict[str, str], line: int):
        self.tag = tag
        self.attrib = attrib
        self.children: list[Node] = []
        self.line = line
        self._text: list[str] = []

    @property
    def text(self) -> str:
        return "".join(self._text).strip()

    def get(self, name: str, default: str | None = None) -> str | None:
        return self.attrib.get(name, default)


class XmlError(Exception):
    pass


def parse_xml(data: bytes | str) -> Node:
    """Parse a data file into a :class:`Node` tree; raises :class:`XmlError`."""
    parser = expat.ParserCreate()
    parser.buffer_text = True
    stack: list[Node] = []
    top: list[Node] = []

    def start(tag, attrs):
        node = Node(tag, dict(attrs), parser.CurrentLineNumber)
        (stack[-1].children if stack else top).append(node)
        stack.append(node)

    def end(_tag):
        stack.pop()

    def chars(text):
        if stack:
            stack[-1]._text.append(text)

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = chars
    try:
        parser.Parse(data, True)
    except expat.ExpatError as exc:
        raise XmlError(str(exc)) from exc
    if not top:
        raise XmlError("no root element")
    return top[0]


# --------------------------------------------------------------------------
# Result


class _Unsupported(Exception):
    """A form of data the builder does not know."""


@dataclass(frozen=True)
class GroupDef:
    id: str                    # "module.group_x"
    module: str                # defining module ("" for the platform's own)
    where: str                 # "path:line" ("" for the platform's own)

    @property
    def external(self) -> bool:
        return not self.module


@dataclass(frozen=True)
class AccessRow:
    id: str
    model: str
    group: str | None          # full id; None = restriction
    ops: str                   # subset of "crud", canonical order
    domain: str                # normalised text; "" = no domain
    where: str


@dataclass
class Menu:
    id: str
    parent: str | None = None
    action: str | None = None
    groups: set[str] = field(default_factory=set)
    active: bool = True
    where: str = ""


@dataclass(frozen=True)
class Action:
    id: str
    model: str | None          # model the action works on, when known


@dataclass(frozen=True)
class ProjectModel:
    name: str
    module: str
    where: str
    abstract: bool = False
    transient: bool = False


def normalize_domain(text: str) -> str:
    """One-line domain text; ``[]`` and blank mean «no domain» (TRUE)."""
    norm = " ".join((text or "").split())
    return "" if norm.replace(" ", "") in ("", "[]") else norm


class AccessModel:
    """Groups, access rows, menus and actions of a project, plus the queries."""

    def __init__(self) -> None:
        self.groups: dict[str, GroupDef] = {}
        self.implied: dict[str, set[str]] = {}
        self.rows: list[AccessRow] = []
        self.menus: dict[str, Menu] = {}
        self.actions: dict[str, Action] = {}
        self.models: dict[str, ProjectModel] = {}   # models the project declares (by _name)
        self.zone_codes: set[str] = set()
        self.modules: dict[str, ModuleInfo] = {}
        self.problems: list[str] = []
        self._by_group: dict[str, list[AccessRow]] | None = None
        self._restrictions: dict[str, dict[str, list[str]]] | None = None

    # -- queries ----------------------------------------------------------

    def closure(self, groups) -> frozenset[str]:
        """Groups plus everything they imply, transitively."""
        seen: set[str] = set()
        stack = list(groups)
        while stack:
            g = stack.pop()
            if g in seen:
                continue
            seen.add(g)
            stack.extend(self.implied.get(g, ()))
        return frozenset(seen)

    def _rows_by_group(self) -> dict[str, list[AccessRow]]:
        if self._by_group is None:
            by: dict[str, list[AccessRow]] = {}
            for row in self.rows:
                if row.group:
                    by.setdefault(row.group, []).append(row)
            self._by_group = by
        return self._by_group

    def matrix(self, closure) -> dict[str, dict[str, frozenset[str] | None]]:
        """model -> op -> domains. A permission row with the group in ``closure``
        grants its ops; rows OR together, so one row without a domain frees the
        op (``None``), otherwise the value is the set of alternative domains."""
        acc: dict[tuple[str, str], set[str] | None] = {}
        by = self._rows_by_group()
        for g in closure:
            for row in by.get(g, ()):
                for op in row.ops:
                    key = (row.model, op)
                    if key in acc and acc[key] is None:
                        continue
                    if not row.domain:
                        acc[key] = None
                    else:
                        acc.setdefault(key, set()).add(row.domain)  # type: ignore[union-attr]
        out: dict[str, dict[str, frozenset[str] | None]] = {}
        for (model, op), doms in acc.items():
            out.setdefault(model, {})[op] = None if doms is None else frozenset(doms)
        return out

    def restrictions(self) -> dict[str, dict[str, list[str]]]:
        """Rows without a group: model -> domain -> ops, for everyone, ANDed."""
        out: dict[str, dict[str, set[str]]] = {}
        for row in self.rows:
            if row.group is None:
                out.setdefault(row.model, {}).setdefault(row.domain, set()).update(row.ops)
        return {
            model: {dom: sorted(ops, key=OPS.index) for dom, ops in sorted(doms.items())}
            for model, doms in sorted(out.items())
        }

    def scope_region(
        self, matrix, model: str, op: str, patterns: dict[str, tuple[str, ...]] | None = None,
        parent_of=None, _seen: frozenset = frozenset(),
    ) -> Classified:
        """The records a permission on ``(model, op)`` reaches, as classes of domains
        (:mod:`pydacc.odoo.domains`): the rows' domains OR together, the restrictions
        that bind everyone AND on top. No permission — no records. An unreadable
        domain makes the region unknown (``unknown`` names its leaves).

        A row that inherits from a parent record (``('record_id', 'access', 'read')``)
        reaches what the same ``matrix`` gives on the comodel of the field for the same
        operation — recursively; ``parent_of(model, field path)`` names the comodel
        (``None``: unknown). A parent the role has no access to makes the row give
        nothing; a cycle of parents adds nothing."""
        per_op = matrix.get(model, {})
        if op not in per_op or (model, op) in _seen:
            return Classified(NONE)
        unknown: list[str] = []
        if per_op[op] is None:
            region = ALL
        else:
            region = NONE
            for dom in sorted(per_op[op]):
                part = classify(dom, patterns)
                region = region_or(region, part.region)
                unknown += part.unknown
        if self._restrictions is None:
            self._restrictions = self.restrictions()
        for dom, ops in self._restrictions.get(model, {}).items():
            if op in ops:
                part = classify(dom, patterns)
                region = region_and(region, part.region)
                unknown += part.unknown
        region = self._inherit_parents(region, matrix, model, op, patterns, parent_of, _seen | {(model, op)}, unknown)
        return Classified(region, tuple(unknown) if is_unknown(region) else ())

    def _inherit_parents(self, region, matrix, model, op, patterns, parent_of, seen, unknown):
        """Replace the ``parent:<field>`` atoms of a region by the region of the parent."""
        if not any(c.startswith(PARENT) for term in region for c in term):
            return region
        out = NONE
        for term in region:
            part = frozenset({frozenset(c for c in term if not c.startswith(PARENT))})
            for atom in sorted(c for c in term if c.startswith(PARENT)):
                path = atom[len(PARENT):]
                comodel = parent_of(model, path) if parent_of else None
                if comodel is None:
                    unknown.append(f"('{path}', 'access', …): the comodel of {model}.{path} is not found in the project's code")
                    parent = frozenset({frozenset({UNKNOWN})})
                else:
                    got = self.scope_region(matrix, comodel, op, patterns, parent_of, seen)
                    parent = got.region
                    unknown += got.unknown
                part = region_and(part, parent)
            out = region_or(out, part)
        return out

    def visible_menus(self, closure, matrix=None, debug: bool = False) -> list[str]:
        """Menus a user with ``closure`` sees in ``load_menus`` (sorted ids)."""
        if matrix is None:
            matrix = self.matrix(closure)
        groups = set(closure)
        if not debug:
            groups -= DEBUG_ONLY_GROUPS
        passing = {
            mid for mid, m in self.menus.items()
            if m.active and (not m.groups or m.groups & groups)
        }
        visible: set[str] = set()
        for mid in passing:
            if not self._action_visible(self.menus[mid], matrix):
                continue
            cur: str | None = mid
            while cur is not None and cur not in visible and cur in passing:
                visible.add(cur)
                cur = self.menus[cur].parent
        out = []
        for mid in visible:
            cur = mid
            while True:
                parent = self.menus[cur].parent
                if parent is None:
                    out.append(mid)
                    break
                if parent not in self.menus:   # a foreign parent: assumed visible root
                    out.append(mid)
                    break
                if parent not in visible:
                    break
                cur = parent
        return sorted(out)

    def _action_visible(self, menu: Menu, matrix) -> bool:
        if menu.action is None:
            return False
        action = self.actions.get(menu.action)
        if action is None:
            # a project action that is not defined does not exist; a foreign one is assumed to
            return menu.action.partition(".")[0] not in self.modules
        if action.model is None or action.model not in self.models:
            return True   # no model to check, or a platform model whose rights are not ours to know
        return "r" in matrix.get(action.model, {})


# --------------------------------------------------------------------------
# Building


def _manifest_data(path: Path) -> tuple[list[str], str | None]:
    """``data`` of a manifest (literal dict, read by ``ast``); (files, error)."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (SyntaxError, OSError, UnicodeDecodeError) as exc:
        return [], f"cannot read: {exc}"
    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Dict):
            try:
                data = ast.literal_eval(node.value)
            except ValueError as exc:
                return [], f"not a literal dict: {exc}"
            return [str(f) for f in data.get("data", ())], None
    return [], "no dict literal"


def _ref_call(node: ast.AST) -> str | None:
    if (
        isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "ref"
        and len(node.args) == 1 and not node.keywords
        and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)
    ):
        return node.args[0].value
    return None


def _ref_list(node: ast.AST) -> list[str]:
    if not isinstance(node, (ast.List, ast.Tuple)):
        raise _Unsupported("expected a list of ref('…')")
    out = []
    for elt in node.elts:
        r = _ref_call(elt)
        if r is None:
            raise _Unsupported("expected ref('…')")
        out.append(r)
    return out


def parse_commands(expr: str) -> list[tuple[str, list[str]]]:
    """``eval`` of a many2many field: ``[(4, ref('x')), (6, 0, [ref('y')]), Command.link(ref('z'))]``
    as ``[("link", ["x"]), ("set", ["y"]), …]`` (link/unlink/set/clear). Anything else
    raises :class:`_Unsupported`."""
    try:
        tree = ast.parse(expr.strip(), mode="eval").body
    except SyntaxError as exc:
        raise _Unsupported(f"cannot parse eval {expr.strip()!r}") from exc
    if not isinstance(tree, (ast.List, ast.Tuple)):
        raise _Unsupported(f"eval {expr.strip()!r} is not a list of commands")
    out: list[tuple[str, list[str]]] = []
    for elt in tree.elts:
        if isinstance(elt, ast.Tuple) and elt.elts and isinstance(elt.elts[0], ast.Constant):
            code, args = elt.elts[0].value, elt.elts[1:]
            if code in (3, 4) and len(args) == 1 and _ref_call(args[0]) is not None:
                out.append(("link" if code == 4 else "unlink", [_ref_call(args[0])]))
                continue
            if code == 5:
                out.append(("clear", []))
                continue
            if code == 6 and len(args) == 2:
                out.append(("set", _ref_list(args[1])))
                continue
        elif (
            isinstance(elt, ast.Call) and isinstance(elt.func, ast.Attribute)
            and isinstance(elt.func.value, ast.Name) and elt.func.value.id == "Command"
            and not elt.keywords
        ):
            name = elt.func.attr
            if name in ("link", "unlink") and len(elt.args) == 1 and _ref_call(elt.args[0]) is not None:
                out.append((name, [_ref_call(elt.args[0])]))
                continue
            if name == "set" and len(elt.args) == 1:
                out.append(("set", _ref_list(elt.args[0])))
                continue
            if name == "clear" and not elt.args:
                out.append(("clear", []))
                continue
        raise _Unsupported(f"command {ast.unparse(elt)!r} in eval {expr.strip()!r}")
    return out


def _apply(current: set[str], commands: list[tuple[str, list[str]]], full) -> set[str]:
    cur = set(current)
    for kind, ids in commands:
        ids = [full(i) for i in ids]
        if kind == "link":
            cur.update(ids)
        elif kind == "unlink":
            cur.difference_update(ids)
        elif kind == "set":
            cur = set(ids)
        else:
            cur = set()
    return cur


_ACTION_EVAL = re.compile(r"""^['"](ir\.actions\.[a-z_.]+),%d['"]\s*%\s*ref\(['"]([^'"]+)['"]\)$""")


class _Builder:
    def __init__(
        self,
        root: Path,
        mods: dict[str, ModuleInfo],
        external_groups: dict[str, list[str]],
        zone_model: str | None,
        zone_field: str,
    ):
        self.root = root
        self.mods = mods
        self.model = AccessModel()
        self.model.modules = mods
        self.zone_model = zone_model
        self.zone_field = zone_field
        self.problems = self.model.problems
        # the platform's own groups and the ones the project declared as external
        for gid, implied in {**BASE_GROUPS_IMPLIED, **{g: tuple(v) for g, v in external_groups.items()}}.items():
            self.model.groups[gid] = GroupDef(gid, "", "")
            self.model.implied[gid] = set(implied)
        for gid, implied in external_groups.items():
            for target in implied:
                self.model.groups.setdefault(target, GroupDef(target, "", ""))
        self.module = ""
        self.rel = ""
        self.model_by_xmlid: dict[str, str] = {}

    # -- plumbing ---------------------------------------------------------

    def fail(self, line: int, msg: str) -> None:
        self.problems.append(f"{self.rel}:{line}: {msg}")

    def full(self, ref: str) -> str:
        return ref if "." in ref else f"{self.module}.{ref}"

    def known_group(self, gid: str) -> bool:
        return gid in self.model.groups

    # -- driver -----------------------------------------------------------

    def run(self) -> AccessModel:
        self._scan_models()
        for name in dependency_order(self.mods, set(self.mods)):
            info = self.mods[name]
            manifest = info.path / "__manifest__.py"
            self.module = name
            if not manifest.is_file():
                continue
            files, error = _manifest_data(manifest)
            self.rel = manifest.relative_to(self.root).as_posix()
            if error:
                self.problems.append(f"{self.rel}: {error}")
                continue
            for data_file in files:
                self._load_file(info, data_file)
        self._validate()
        return self.model

    def _load_file(self, info: ModuleInfo, data_file: str) -> None:
        path = info.path / data_file
        self.rel = path.relative_to(self.root).as_posix()
        if not path.is_file():
            self.problems.append(f"{self.rel}: listed in the manifest of {info.name} but missing")
            return
        if path.name == "ir.access.csv":
            self._load_csv(path)
        elif path.name in _WATCHED_CSV:
            self.fail(1, f"unsupported form: {path.name} (declare it in XML)")
        elif path.suffix == ".xml":
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                self.problems.append(f"{self.rel}: cannot read: {exc}")
                return
            watched = _PRECHECK + ((self.zone_model,) if self.zone_model else ())
            if not any(token in text for token in watched):
                return
            try:
                tree = parse_xml(text.encode("utf-8"))
            except XmlError as exc:
                self.problems.append(f"{self.rel}: cannot parse: {exc}")
                return
            self._walk(tree)

    # -- project models (for menus and the «model without ACL» check) ------

    def _scan_models(self) -> None:
        for name, info in sorted(self.mods.items()):
            for dirpath, dirnames, filenames in os.walk(info.path):
                dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
                for fname in sorted(filenames):
                    if not fname.endswith(".py") or fname.startswith("__"):
                        continue
                    path = Path(dirpath) / fname
                    try:
                        text = path.read_text(encoding="utf-8")
                    except (OSError, UnicodeDecodeError):
                        continue
                    if "_name" not in text:
                        continue
                    try:
                        tree = ast.parse(text)
                    except SyntaxError:
                        continue
                    for node in ast.walk(tree):
                        if isinstance(node, ast.ClassDef):
                            self._class(node, name, path)

    def _class(self, node: ast.ClassDef, module: str, path: Path) -> None:
        mname: str | None = None
        inherit: list[str] = []
        for stmt in node.body:
            if not (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
                    and isinstance(stmt.targets[0], ast.Name)):
                continue
            target, value = stmt.targets[0].id, stmt.value
            if target == "_name" and isinstance(value, ast.Constant) and isinstance(value.value, str):
                mname = value.value
            elif target == "_inherit":
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    inherit.append(value.value)
                elif isinstance(value, (ast.List, ast.Tuple)):
                    inherit += [e.value for e in value.elts
                                if isinstance(e, ast.Constant) and isinstance(e.value, str)]
        if not mname or mname in inherit:
            return   # no _name, or an extension of an existing model
        bases = {b.attr if isinstance(b, ast.Attribute) else getattr(b, "id", "") for b in node.bases}
        self.model.models.setdefault(
            mname,
            ProjectModel(
                mname, module, f"{path.relative_to(self.root).as_posix()}:{node.lineno}",
                abstract="AbstractModel" in bases, transient="TransientModel" in bases,
            ),
        )
        self.model_by_xmlid["model_" + mname.replace(".", "_")] = mname

    # -- csv --------------------------------------------------------------

    def _load_csv(self, path: Path) -> None:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            self.problems.append(f"{self.rel}: cannot read: {exc}")
            return
        reader = csv.DictReader(io.StringIO(text))
        header = reader.fieldnames or []
        unknown = [c for c in header if c not in _CSV_COLUMNS]
        if unknown:
            self.fail(1, f"unsupported form: column(s) {', '.join(unknown)}")
            return
        model_col = "model_id" if "model_id" in header else "model_id:id" if "model_id:id" in header else None
        if model_col is None or "operation" not in header:
            self.fail(1, "unsupported form: need columns model_id (or model_id:id) and operation")
            return
        group_col = next((c for c in ("group_id/id", "group_id:id") if c in header), None)
        for row in reader:
            line = reader.line_num
            rid = (row.get("id") or "").strip()
            if (row.get("active") or "").strip().lower() in ("0", "false", "no"):
                continue
            model = (row.get(model_col) or "").strip()
            if model_col == "model_id:id":
                resolved = self.model_by_xmlid.get(model.rpartition(".")[2])
                if resolved is None:
                    self.fail(line, f"ir.access {rid!r}: cannot resolve model xml id {model!r}")
                    continue
                model = resolved
            if not model:
                self.fail(line, f"ir.access {rid!r}: empty model_id")
                continue
            ops = (row.get("operation") or "").strip()
            if not ops or any(c not in OPS for c in ops) or ops != "".join(c for c in OPS if c in ops):
                self.fail(line, f"ir.access {rid!r}: operation {ops!r} is not a subset of 'crud' in crud order")
                continue
            group = (row.get(group_col) or "").strip() if group_col else ""
            self.model.rows.append(
                AccessRow(rid, model, self.full(group) if group else None, ops,
                          normalize_domain(row.get("domain") or ""), f"{self.rel}:{line}")
            )

    # -- xml --------------------------------------------------------------

    def _walk(self, node: Node) -> None:
        for child in node.children:
            tag = child.tag
            if tag in ("odoo", "data", "openerp"):
                self._walk(child)
            elif tag == "record":
                self._record(child)
            elif tag == "menuitem":
                self._menuitem(child, None)
            elif tag in ("function", "delete"):
                target = child.get("model", "")
                if target in RESTRICTED_NAMES:
                    self.fail(child.line, f"unsupported form: <{tag} model={target!r}>")
            # templates, assets, … carry no access data

    def _field(self, node: Node, name: str) -> Node | None:
        return next((c for c in node.children if c.tag == "field" and c.get("name") == name), None)

    def _record(self, node: Node) -> None:
        model = node.get("model", "")
        try:
            if model == "res.groups":
                self._group(node)
            elif model == "ir.ui.menu":
                self._menu_record(node)
            elif model in _MODEL_ACTIONS or model in _OTHER_ACTIONS:
                self._action(node, model)
            elif model == "ir.access":
                raise _Unsupported("<record model='ir.access'> (declare access in security/ir.access.csv)")
            elif self.zone_model and model == self.zone_model:
                code = self._field(node, self.zone_field)
                if code is not None and code.text:
                    self.model.zone_codes.add(code.text)
        except _Unsupported as exc:
            self.fail(node.line, f"unsupported form: {exc}")

    # groups

    def _group(self, node: Node) -> None:
        rid = node.get("id")
        if not rid:
            raise _Unsupported("res.groups record without id")
        gid = self.full(rid)
        prefix = gid.partition(".")[0]
        groups = self.model.groups
        if gid not in groups:
            if prefix == self.module:
                groups[gid] = GroupDef(gid, self.module, f"{self.rel}:{node.line}")
                self.model.implied.setdefault(gid, set())
            else:
                self.fail(node.line, f"res.groups record overrides unknown group {gid}")
                return
        for name in ("implied_ids", "implied_by_ids"):
            fnode = self._field(node, name)
            if fnode is None:
                continue
            if fnode.get("eval") is None:
                raise _Unsupported(f"field {name} without eval (expected a list of commands)")
            commands = parse_commands(fnode.get("eval"))
            if name == "implied_ids":
                self.model.implied[gid] = _apply(self.model.implied.get(gid, set()), commands, self.full)
            else:
                self._implied_by(gid, commands)

    def _implied_by(self, gid: str, commands) -> None:
        """``implied_by_ids`` is the inverse side: the listed groups imply ``gid``."""
        implied = self.model.implied
        current = {g for g, targets in implied.items() if gid in targets}
        for g in current ^ _apply(current, commands, self.full):
            implied.setdefault(g, set())
            if g in current:
                implied[g].discard(gid)
            else:
                implied[g].add(gid)

    # menus

    def _menuitem(self, node: Node, parent: str | None) -> None:
        try:
            mid = node.get("id")
            if not mid:
                raise _Unsupported("menuitem without id")
            full = self.full(mid)
            menu = self.model.menus.setdefault(full, Menu(full))
            if node.get("parent") is not None:
                menu.parent = self.full(node.get("parent"))
            elif parent is not None:
                menu.parent = parent
            if node.get("action") is not None:
                menu.action = self.full(node.get("action"))
            if node.get("active") is not None:
                menu.active = node.get("active", "").strip().lower() not in ("false", "0")
            if node.get("groups"):
                for item in node.get("groups", "").split(","):
                    item = item.strip()
                    if not item:
                        continue
                    if item.startswith("-"):
                        menu.groups.discard(self.full(item[1:].strip()))
                    else:
                        menu.groups.add(self.full(item))
            menu.where = f"{self.rel}:{node.line}"
        except _Unsupported as exc:
            self.fail(node.line, f"unsupported form: {exc}")
            return
        for child in node.children:
            if child.tag == "menuitem":
                self._menuitem(child, full)

    def _menu_record(self, node: Node) -> None:
        rid = node.get("id")
        if not rid:
            raise _Unsupported("ir.ui.menu record without id")
        full = self.full(rid)
        menu = self.model.menus.setdefault(full, Menu(full))
        menu.where = f"{self.rel}:{node.line}"
        parent = self._field(node, "parent_id")
        if parent is not None:
            ref = parent.get("ref")
            if ref is None:
                raise _Unsupported("parent_id without ref")
            menu.parent = self.full(ref)
        action = self._field(node, "action")
        if action is not None:
            if action.get("ref") is not None:
                menu.action = self.full(action.get("ref"))
            else:
                match = _ACTION_EVAL.match((action.get("eval") or "").strip())
                if match is None:
                    raise _Unsupported(f"menu action eval {action.get('eval')!r}")
                menu.action = self.full(match.group(2))
        active = self._field(node, "active")
        if active is not None:
            menu.active = (active.get("eval") or active.text).strip().lower() not in ("false", "0")
        for name in ("group_ids", "groups_id"):
            fnode = self._field(node, name)
            if fnode is not None:
                if fnode.get("eval") is None:
                    raise _Unsupported(f"field {name} without eval (expected a list of commands)")
                menu.groups = _apply(menu.groups, parse_commands(fnode.get("eval")), self.full)

    # actions

    def _action(self, node: Node, model: str) -> None:
        rid = node.get("id")
        if not rid:
            raise _Unsupported(f"{model} record without id")
        target: str | None = None
        if model in _MODEL_ACTIONS:
            fnode = self._field(node, _MODEL_ACTIONS[model])
            target = fnode.text if fnode is not None and fnode.text else None
        elif model == "ir.actions.server":
            fnode = self._field(node, "model_id")
            if fnode is not None and fnode.get("ref"):
                target = self.model_by_xmlid.get(fnode.get("ref").rpartition(".")[2])
        self.model.actions[self.full(rid)] = Action(self.full(rid), target)

    # -- final validation -------------------------------------------------

    def _validate(self) -> None:
        m = self.model
        for gid, targets in sorted(m.implied.items()):
            for target in sorted(targets):
                if target not in m.groups:
                    where = m.groups[gid].where or gid
                    self.problems.append(f"{where}: group {gid} implies unknown group {target}")
        for row in m.rows:
            if row.group is not None and row.group not in m.groups:
                self.problems.append(f"{row.where}: ir.access {row.id!r}: unknown group {row.group}")
        for menu in m.menus.values():
            for gid in sorted(menu.groups):
                if gid not in m.groups:
                    self.problems.append(f"{menu.where}: menu {menu.id}: unknown group {gid}")
            prefix = menu.parent.partition(".")[0] if menu.parent else ""
            if menu.parent and prefix in m.modules and menu.parent not in m.menus:
                self.problems.append(f"{menu.where}: menu {menu.id}: unknown parent {menu.parent}")
            if menu.action:
                aprefix = menu.action.partition(".")[0]
                if aprefix in m.modules and menu.action not in m.actions:
                    self.problems.append(f"{menu.where}: menu {menu.id}: unknown action {menu.action}")


def build(
    root: Path,
    *,
    skip_layers: tuple[str, ...] | list[str] = (),
    external_groups: dict[str, list[str]] | None = None,
    zone_model: str | None = None,
    zone_field: str = "code",
) -> AccessModel:
    """Read the access data of every module under ``addons/`` (except ``skip_layers``).

    ``external_groups`` declares groups of modules outside ``addons/`` the project
    may reference (``{"mail.group_x": ["base.group_user"]}`` — id → what it implies);
    the groups of ``base`` are built in. With ``zone_model`` the ``zone_field``
    values of its records are collected as ``zone_codes``.
    """
    mods, mod_problems = modules(root)
    mods = {n: m for n, m in mods.items() if m.layer not in set(skip_layers)}
    built = _Builder(root, mods, dict(external_groups or {}), zone_model, zone_field).run()
    built.problems[:0] = mod_problems
    return built
