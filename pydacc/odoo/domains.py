"""Which records a domain of an access row reaches — the class of the domain.

A row of ``ir.access.csv`` limits the records of a permission by a domain
(``[('employee_id.partner_id', '=', user.partner_id.id)]``). The access contract
(:mod:`pydacc.contract`) speaks of *scopes*, not domains: ``own``,
``subordinates_today``, ``participant``, ``company``, ``all``. This module reads
a domain text (as the access builder keeps it) and says which scope it means:

- a leaf whose value is the current user (``user.id``, ``user.partner_id.id``,
  ``user.ids`` …) is ``own``; its value is the user's companies (``company_ids``,
  ``user.company_ids.ids``, also ``company_id = False``) is ``company``;
- a leaf whose FIELD PATH matches a project pattern is the class of the pattern
  (``[roles.domains]``: ``is_subordinate_today`` → ``subordinates_today`` by
  default; the project says which fields mean ``participant`` — approvers, the
  author, the log — and which ``own``);
- a leaf comparing a field with constants (``state = draft``, ``is_company =
  False``) says nothing of *whose* records: it narrows the data and is neutral
  for the scope. A domain of such leaves only is ``all``;
- the ``access`` operator (``('record_id', 'access', 'read')``) means «as readable as
  the parent record»: the leaf is an atom ``parent:<field path>`` that the access
  builder replaces by the role's own region on the comodel of the field, for the
  same operation (:meth:`AccessModel.scope_region`);
- anything else — a group-valued leaf, an operator the builder does not know, a
  call, a time expression — is UNKNOWN.

``&`` narrows, ``|`` widens. The result is a *region*: a union (OR) of
conjunctions (AND) of classes — ``{own} | {participant}``; the empty conjunction
is all records. An unknown leaf inside an AND only narrows (dropped when a known
class stays); inside an OR it makes the whole region unknown. The caller treats
an unknown region as a loud error — it never guesses.

Order of scopes (:func:`scope_le`): everything is within ``all``; ``own``,
``subordinates_today`` and ``participant`` are within ``company`` (the company
rules bind every record a user reaches) and incomparable with each other.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from fnmatch import fnmatchcase

from ..spec import SCOPES

PATTERN_CLASSES = ("own", "subordinates_today", "participant", "company")   # classes a pattern may name
DEFAULT_DOMAIN_PATTERNS: dict[str, tuple[str, ...]] = {"subordinates_today": ("is_subordinate_today",)}
UNKNOWN = "?"
PARENT = "parent:"       # the atom of an ``access`` leaf: the region of the parent record

_STD_OPS = frozenset({
    "=", "!=", "<", ">", "<=", ">=", "=?", "=like", "like", "not like", "ilike", "not ilike", "=ilike",
    "in", "not in", "child_of", "parent_of", "any", "not any", "any!", "not any!",
})
_COMPANY_FIELDS = frozenset({"company_id", "company_ids"})
_COMPANY_SEGMENTS = frozenset({"company_id", "company_ids"})
_GROUP_SEGMENTS = frozenset({"group_ids", "all_group_ids", "groups_id", "all_groups_id"})
_BELOW_COMPANY = frozenset({"own", "subordinates_today", "participant"})

Region = frozenset   # frozenset[frozenset[str]]: OR of ANDs of classes; frozenset() = no records

ALL: Region = frozenset({frozenset()})       # every record
NONE: Region = frozenset()                   # no record


def scope_le(a: str, b: str) -> bool:
    """Is scope ``a`` within scope ``b`` (``a`` reaches no record ``b`` does not)?"""
    return a == b or b == "all" or (b == "company" and a in _BELOW_COMPANY)


class _Unreadable(Exception):
    pass


def _simplify(terms: set[frozenset[str]]) -> Region:
    """«All records» swallows the rest of a union; an unknown atom beside known classes
    is dropped (an AND only narrows); a conjunction another one contains is dropped."""
    if frozenset() in terms:
        return ALL      # every record: whatever else the union holds is inside it
    cleaned = set()
    for term in terms:
        if UNKNOWN in term and len(term) > 1:
            term = term - {UNKNOWN}
        cleaned.add(term)
    keep = [t for t in cleaned if not any(o < t for o in cleaned if UNKNOWN not in o and UNKNOWN not in t)]
    return frozenset(keep)


def region_and(a: Region, b: Region) -> Region:
    return _simplify({x | y for x in a for y in b})


def region_or(a: Region, b: Region) -> Region:
    return _simplify(set(a) | set(b))


def region_not(a: Region) -> Region:
    """Only the complement of «everything» / «nothing» / a constant filter is known."""
    if a == NONE:
        return ALL
    if a == ALL:
        return ALL      # NOT of a constant filter is another constant filter
    return frozenset({frozenset({UNKNOWN})})


def is_unknown(region: Region) -> bool:
    return frozenset({UNKNOWN}) in region


def region_text(region: Region) -> str:
    """«own | participant+own | all» — conjunctions in scope order, sorted."""
    if not region:
        return "none"
    order = {s: i for i, s in enumerate(SCOPES)}

    def term(t: frozenset[str]) -> str:
        return "+".join(sorted(t, key=lambda c: order.get(c, 99))) if t else "all"

    return " | ".join(sorted((term(t) for t in region), key=lambda x: (x.count("+"), x)))


def widening(region: Region, allowed) -> list[frozenset[str]]:
    """The conjunctions of ``region`` that no scope of ``allowed`` contains: they
    reach records the contract does not give (a conjunction is within a scope as
    soon as one of its classes is — it is the intersection)."""
    allowed = set(allowed)
    if "all" in allowed:
        return []
    return sorted(
        (t for t in region if not (t and any(scope_le(c, s) for c in t for s in allowed))),
        key=sorted,
    )


def uncovered(region: Region, scope: str) -> bool:
    """Does no part of ``region`` reach all of ``scope``'s records (the contract
    gives ``scope``, the code gives less)?"""
    return not any(all(scope_le(scope, c) for c in t) for t in region)


# --------------------------------------------------------------------------
# Reading a domain


@dataclass(frozen=True)
class Classified:
    region: Region
    unknown: tuple[str, ...] = ()     # the leaves (or the problem) that could not be read


def _kinds(node: ast.AST) -> set[str]:
    """What a leaf's value is made of: constants, the user, the user's companies,
    a group of the user, or something else."""
    if isinstance(node, ast.Constant):
        return {"const"}
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return set().union(*(_kinds(e) for e in node.elts)) if node.elts else {"const"}
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub)):
        return _kinds(node.left) | _kinds(node.right)
    if isinstance(node, ast.UnaryOp):
        return _kinds(node.operand)
    if isinstance(node, (ast.Name, ast.Attribute)):
        segments: list[str] = []
        cur = node
        while isinstance(cur, ast.Attribute):
            segments.append(cur.attr)
            cur = cur.value
        if not isinstance(cur, ast.Name):
            return {"other"}
        segments.reverse()
        if cur.id in _COMPANY_FIELDS:
            return {"company"}
        if cur.id == "user":
            if any(s in _COMPANY_SEGMENTS for s in segments):
                return {"company"}
            if any(s in _GROUP_SEGMENTS for s in segments):
                return {"group"}
            return {"user"}
    return {"other"}


class _Reader:
    def __init__(self, patterns: dict[str, tuple[str, ...]]):
        self.patterns = patterns
        self.unknown: list[str] = []

    def read(self, text: str) -> Region:
        try:
            tree = ast.parse(text.strip(), mode="eval")
        except SyntaxError as exc:
            return self._unknown(f"{text!r}: not a domain ({exc.msg})")
        if not isinstance(tree.body, (ast.List, ast.Tuple)):
            return self._unknown(f"{text!r}: not a list")
        items = tree.body.elts
        region, i = ALL, 0
        try:
            while i < len(items):
                part, i = self._term(items, i)
                region = region_and(region, part)
        except _Unreadable as exc:
            return self._unknown(f"{text!r}: {exc}")
        return region

    def _unknown(self, what: str) -> Region:
        self.unknown.append(what)
        return frozenset({frozenset({UNKNOWN})})

    def _term(self, items: list[ast.AST], i: int) -> tuple[Region, int]:
        if i >= len(items):
            raise _Unreadable("an operator without its operands")
        node = items[i]
        if isinstance(node, ast.Constant) and node.value in ("&", "|"):
            left, i = self._term(items, i + 1)
            right, i = self._term(items, i)
            return (region_and if node.value == "&" else region_or)(left, right), i
        if isinstance(node, ast.Constant) and node.value == "!":
            inner, i = self._term(items, i + 1)
            out = region_not(inner)
            if is_unknown(out) and not is_unknown(inner):
                self.unknown.append(f"'!' over a condition on {region_text(inner)} records")
            return out, i
        return self._leaf(node), i + 1

    def _leaf(self, node: ast.AST) -> Region:
        if not isinstance(node, (ast.Tuple, ast.List)) or len(node.elts) != 3:
            return self._unknown(ast.unparse(node))
        field, op, value = node.elts
        if all(isinstance(x, ast.Constant) for x in node.elts) and isinstance(field.value, int) \
                and isinstance(value.value, int) and op.value == "=":
            return ALL if field.value == value.value else NONE      # (1, '=', 1) / (0, '=', 1)
        if not (isinstance(field, ast.Constant) and isinstance(field.value, str)
                and isinstance(op, ast.Constant) and isinstance(op.value, str)):
            return self._unknown(ast.unparse(node))
        path, operator = field.value, op.value
        for cls in PATTERN_CLASSES:
            if any(fnmatchcase(path, p) for p in self.patterns.get(cls, ())):
                return frozenset({frozenset({cls})})
        if operator == "access" and isinstance(value, ast.Constant):
            return frozenset({frozenset({PARENT + path})})
        if operator not in _STD_OPS:
            return self._unknown(ast.unparse(node))
        kinds = _kinds(value)
        last = path.rsplit(".", 1)[-1]
        if kinds == {"const"}:
            if last in _COMPANY_FIELDS and operator in ("=", "in"):
                return frozenset({frozenset({"company"})})        # company_id = False: shared records
            return ALL                                            # a filter on the data
        if kinds <= {"company", "const"} and "company" in kinds and operator in ("=", "in"):
            return frozenset({frozenset({"company"})})
        if kinds <= {"user", "const"} and "user" in kinds and operator in ("=", "in"):
            return frozenset({frozenset({"own"})})
        return self._unknown(ast.unparse(node))


def classify(text: str, patterns: dict[str, tuple[str, ...]] | None = None) -> Classified:
    """The region a domain text reaches. ``""`` / ``[]`` — all records."""
    if not text.strip() or text.replace(" ", "") == "[]":
        return Classified(ALL)
    reader = _Reader(DEFAULT_DOMAIN_PATTERNS if patterns is None else patterns)
    region = reader.read(text)
    return Classified(region, tuple(reader.unknown) if is_unknown(region) else ())
