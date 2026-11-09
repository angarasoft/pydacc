"""Point queries over the docs registry: the answer, not the document.

``docs render --format json`` gives a whole document (14–76 KB). ``docs query``
gives the part the agent asked for — a decision card, the effective status of
a superseded decision, one requirement, the scenarios of a story — in hundreds
of bytes. Selection flags mirror ``docs render`` (``--module/--kind/--ident``);
without them the query runs across every module: find a requirement ident
anywhere, or every P0 requirement not yet implemented.

Stories answer from their own file; the composed guide of a solution stays
``docs render --solution`` (composition depends on what is installed). Roles
(``--kind role``, parts card/groups/matrix/menus/contract, ``--model M``) answer
from the roles registry and the access data computed from the project's files;
``--part access`` of a decision is its «Доступ», ``--part contract`` of a role is
what the live decisions design for it.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from xml.sax.saxutils import escape

from .docs import Located, effective_status, loaded_docs, loaded_stories
from .evidence import EvidenceContext
from .snapshot import DocsSnapshot
from .spec import PRIORITIES, Doc, Implementation, Ref, Story

if TYPE_CHECKING:
    from .roles import RoleCache

DOC_PARTS = ("card", "status", "summary", "invariants", "open-questions", "requirements", "sections", "access")
STORY_PARTS = ("card", "scenarios", "steps", "implements")
ROLE_PARTS = ("card", "groups", "matrix", "menus", "contract")
PARTS = DOC_PARTS + STORY_PARTS + ("groups", "matrix", "menus", "contract")
ROLE_ONLY_PARTS = ("groups", "matrix", "menus", "contract")

Key = tuple[str, str, str]


def fmt_key(key: Key) -> str:
    module, kind, ident = key
    return f"{module}::{kind}" + (f"/{ident}" if ident else "")


def fmt_ref(r: Ref) -> str:
    return f"{r.module}::{r.kind}" + (f"/{r.ident}" if r.ident else "")


def _trunc(text: str, limit: int = 200) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"… (+{len(text) - limit} chars, truncated)"


def _impl(value: Implementation | None) -> str | None:
    return value.value if value is not None else None


def _matches(key: Key, module: str | None, kind: str | None, ident: str | None) -> bool:
    m, k, i = key
    return (
        (module is None or m == module)
        and (kind is None or k == kind)
        and (ident is None or i == ident)
    )


class QueryError(Exception):
    """Bad query: unknown part/filter value or nothing matched."""


# --- docs -------------------------------------------------------------------


def _doc_card(key: Key, loc: Located, doc: Doc, sb: dict[Key, list[Key]]) -> dict:
    return {
        "key": fmt_key(key),
        "path": loc.rel,
        "title": doc.title,
        "status": doc.status.value,
        "effective_status": effective_status(doc, key in sb).value,
        "implementation": _impl(doc.implementation),
        "summary": _trunc(doc.summary),
        "sections": len(doc.sections),
        "requirements": len(doc.requirements),
        "invariants": len(doc.invariants),
        "open_questions": len(doc.open_questions),
        "supersedes": [fmt_ref(r) for r in doc.supersedes],
        "superseded_by": [fmt_key(k) for k in sb.get(key, [])],
    }


def _doc_part(key: Key, loc: Located, doc: Doc, sb: dict[Key, list[Key]], part: str,
              evidence: "EvidenceContext | None" = None) -> dict:
    if part == "card":
        return _doc_card(key, loc, doc, sb)
    if part == "status":
        return {
            "key": fmt_key(key),
            "declared": doc.status.value,
            "effective": effective_status(doc, key in sb).value,
            "implementation": _impl(doc.implementation),
            "supersedes": [fmt_ref(r) for r in doc.supersedes],
            "superseded_by": [fmt_key(k) for k in sb.get(key, [])],
        }
    if part == "summary":
        return {"key": fmt_key(key), "summary": doc.summary}
    if part == "invariants":
        return {"key": fmt_key(key), "invariants": list(doc.invariants)}
    if part == "open-questions":
        return {"key": fmt_key(key), "open_questions": list(doc.open_questions)}
    if part == "sections":
        return {
            "key": fmt_key(key),
            "sections": [{"title": s.title, "chars": len(s.body)} for s in doc.sections],
        }
    if part == "access":
        from .contract import doc_access_payload

        return doc_access_payload(key, loc, doc, sb)
    # requirements
    return {
        "key": fmt_key(key),
        "requirements": [
            {
                "ident": q.ident, "priority": q.priority, "target": q.target,
                "implementation": q.implementation.value, "what": q.what,
                "effective_implementation": (
                    evidence.effective(q).value if evidence else q.implementation.value
                ),
            }
            for q in doc.requirements
        ],
    }


# --- stories ----------------------------------------------------------------


def _story_card(key: Key, loc: Located, story: Story) -> dict:
    return {
        "key": fmt_key(key),
        "path": loc.rel,
        "title": story.title,
        "role": story.role,
        "goal": story.goal,
        "benefit": story.benefit,
        "extends": fmt_ref(story.extends) if story.extends else None,
        "section": story.section,
        "order": story.order,
        "scenarios": len(story.scenarios),
        "steps": len(story.steps),
        "implements": [fmt_ref(r) for r in story.implements],
        "requirements": list(story.requirements),
    }


def _story_part(key: Key, loc: Located, story: Story, part: str) -> dict:
    if part == "card":
        return _story_card(key, loc, story)
    if part == "scenarios":
        return {
            "key": fmt_key(key),
            "title": story.title,
            "scenarios": [
                {
                    "ident": s.ident, "title": s.title,
                    "given": s.given, "when": s.when, "then": s.then,
                    "tests": list(s.tests),
                }
                for s in story.scenarios
            ],
        }
    if part == "steps":
        return {
            "key": fmt_key(key),
            "steps": [{"text": s.text, "screenshot": s.screenshot} for s in story.steps],
        }
    return {
        "key": fmt_key(key),
        "implements": [fmt_ref(r) for r in story.implements],
        "requirements": list(story.requirements),
    }


# --- requirements search ----------------------------------------------------


def _find_requirements(
    docs: dict[Key, tuple[Located, Doc]],
    req: str,
    module: str | None,
    evidence: "EvidenceContext | None" = None,
) -> list[dict]:
    matches: list[dict] = []
    for key in sorted(docs):
        if not _matches(key, module, None, None):
            continue
        _, doc = docs[key]
        for q in doc.requirements:
            if q.ident == req:
                matches.append(
                    {
                        "doc": fmt_key(key),
                        "ident": q.ident, "what": q.what, "why": q.why,
                        "affects": q.affects, "used_in": list(q.used_in),
                        "priority": q.priority, "target": q.target,
                        "implementation": q.implementation.value,
                        "effective_implementation": (
                            evidence.effective(q).value if evidence else q.implementation.value
                        ),
                        "refs": [fmt_ref(r) for r in q.refs],
                    }
                )
    return matches


def run_query(
    root: Path,
    *,
    module: str | None = None,
    kind: str | None = None,
    ident: str | None = None,
    part: str = "card",
    req: str | None = None,
    priority: str | None = None,
    implementation: str | None = None,
    snapshot: DocsSnapshot | None = None,
    evidence: "EvidenceContext | None" = None,
    model: str | None = None,
    role_cache: "RoleCache | None" = None,
) -> list[dict]:
    """Payload for ``docs query``; raises :class:`QueryError` on a bad query."""
    if part not in PARTS:
        raise QueryError(f"unknown part {part!r}; use one of {', '.join(PARTS)}")
    if priority is not None and priority not in PRIORITIES:
        raise QueryError(f"unknown priority {priority!r}; use one of {', '.join(PRIORITIES)}")
    if implementation is not None and implementation not in (i.value for i in Implementation):
        raise QueryError(
            f"unknown implementation {implementation!r}; "
            f"use one of {', '.join(i.value for i in Implementation)}"
        )

    if req is None:
        if model is not None and kind is None:
            kind = "role"
        if part in ROLE_ONLY_PARTS and kind is None:
            kind = "role"
        if kind == "role":
            if part not in ROLE_PARTS:
                raise QueryError(f"part {part!r} is not for roles; use one of {', '.join(ROLE_PARTS)}")
            return _role_query(root, module, ident, part, model, role_cache, snapshot)
        if model is not None:
            raise QueryError("--model asks who can do what on a model: use it with --kind role")
        if part in ROLE_ONLY_PARTS:
            raise QueryError(f"part {part!r} is for roles (--kind role)")

    if snapshot is not None:
        docs, sb, stories, _ = snapshot.registry()
    else:
        docs, sb, _ = loaded_docs(root)
        stories, _ = loaded_stories(root)

    # Lazy: scans models/xml/tests only when a requirement's effective status is
    # actually computed (part=requirements or --req), then caches per instance.
    ctx = evidence if evidence is not None else EvidenceContext(root)

    if req is not None:
        matches = _find_requirements(docs, req, module, ctx)
        if not matches:
            raise QueryError(f"requirement {req!r} not found")
        return matches

    if part in STORY_PARTS and part != "card" and kind is None:
        kind = "story"
    if kind == "story" and part in DOC_PARTS and part != "card":
        raise QueryError(f"part {part!r} is for rfc/plan/user docs, not stories")

    # kind=None with a story-capable part → cards of both docs and stories.
    story_part_ok = part == "card" or part in STORY_PARTS
    entries: list[tuple[Key, dict]] = []
    if (kind is None or kind == "story") and story_part_ok:
        for k in sorted(stories):
            if _matches(k, module, "story", ident):
                entries.append((k, _story_part(k, *stories[k], part)))
    if kind != "story":
        for k in sorted(docs):
            if _matches(k, module, kind, ident):
                entries.append((k, _doc_part(k, docs[k][0], docs[k][1], sb, part, ctx)))
    if not entries:
        have = sorted({k[0] for k in docs} | {k[0] for k in stories})
        hint = f"; modules with docs: {', '.join(have)}" if have else "; no modules have docs"
        raise QueryError(
            ("no stories match the query" if kind == "story" else "no docs match the query") + hint
        )
    entries.sort(key=lambda e: e[0])
    out = [payload for _, payload in entries]
    if part == "access" and ident is None:
        from .contract import has_access

        out = [b for b in out if has_access(b)]      # a query across documents lists those that say something
        if not out:
            raise QueryError("no docs with an «Доступ» section match the query")
    if part == "access" and any(b.get("goal") for b in out):
        _attach_target(root, out, docs, sb, role_cache)
    if part == "requirements" and (priority is not None or implementation is not None):
        for block in out:
            block["requirements"] = [
                q
                for q in block["requirements"]
                if (priority is None or q["priority"] == priority)
                and (implementation is None or q["effective_implementation"] == implementation)
            ]
        out = [b for b in out if b["requirements"]]
        if not out:
            raise QueryError("no requirements match the filter")
    return out


def _attach_target(root: Path, out: list[dict], docs, sb, cache: "RoleCache | None") -> None:
    """The decisions that are PLANNED carry their ``target``: what the code lacks of the «Доступ»
    and what it gives beyond it — a list of lines, ``None`` when it cannot be computed."""
    from .contract import target_lines
    from .roles import load_role_model

    model = cache.get() if cache is not None else load_role_model(root)
    lines = target_lines(root, model, docs, sb)
    for b in out:
        if b.get("goal"):
            b["target"] = None if lines is None else lines.get(b["key"], [])


# --- roles ------------------------------------------------------------------


def _role_query(
    root: Path, module: str | None, ident: str | None, part: str, model: str | None,
    cache: "RoleCache | None", snapshot: DocsSnapshot | None = None,
) -> list[dict]:
    from .roles import load_role_model, model_payload, role_payload, select_roles

    rm = cache.get() if cache is not None else load_role_model(root)
    if rm is None:
        raise QueryError("no roles declared (addons/<layer>/<module>/security/roles.py)")
    keys = select_roles(rm, module, ident)
    if not keys:
        raise QueryError("no roles match the query; roles: " + ", ".join(sorted(rm.rs.roles)))
    if part == "contract":
        # the contract is what the documents say: the registry must be sound, the access data is not read
        if rm.rs.problems:
            raise QueryError(
                f"the roles registry has {len(rm.rs.problems)} problem(s) — run `pydacc docs check`; "
                "first: " + rm.rs.problems[0]
            )
        from .contract import role_contract_payload

        docs, sb = (snapshot.registry()[:2]) if snapshot is not None else loaded_docs(root)[:2]
        blocks = [role_contract_payload(rm.rs, docs, sb, k) for k in keys]
        if model is not None:
            for b in blocks:
                b["grants"] = [g for g in b["grants"] if g["model"] == model]
                b["sees"] = [x for x in b["sees"] if x["model"] == model]
        return blocks
    if model is not None or part != "card":
        problems = rm.problems
        if problems:
            raise QueryError(
                f"the roles or access data have {len(problems)} problem(s), the answer would be wrong — "
                "run `pydacc docs check`; first: " + problems[0]
            )
    if model is not None:
        payload = model_payload(rm, model, keys)
        if not payload:
            raise QueryError(f"no role has access to {model}")
        return payload
    return [role_payload(rm, k, part) for k in keys]


# --- text rendering ---------------------------------------------------------


def _is_role(payload: list[dict]) -> bool:
    return bool(payload) and payload[0].get("type") in ("role", "restrictions")


def _cards_text(payload: list[dict]) -> str:
    lines: list[str] = []
    for card in payload:
        if "role" in card:  # story card
            lines.append(f"{card['key']} «{card['title']}»")
            who = f"как {card['role']} я хочу {card['goal']}, чтобы {card['benefit']}"
            lines.append(f"  {who}")
            lines.append(
                f"  {card['path']} · {card['scenarios']} scenarios · {card['steps']} steps"
                + (f" · extends {card['extends']}" if card["extends"] else "")
                + (f" · implements {', '.join(card['implements'])}" if card["implements"] else "")
            )
        else:
            status = card["status"]
            if card["effective_status"] != status:
                status = f"{status}→{card['effective_status']}"
            impl = f" · impl={card['implementation']}" if card["implementation"] else ""
            lines.append(f"{card['key']} [{status}]{impl}")
            if card["summary"]:
                lines.append(f"  {_trunc(card['summary'], 160)}")
            counts = f"{card['sections']} sections · {card['requirements']} reqs · {card['invariants']} inv"
            if card["open_questions"]:
                counts += f" · {card['open_questions']} open"
            if card["supersedes"]:
                counts += " · supersedes " + ", ".join(r.rsplit("/", 1)[-1] for r in card["supersedes"])
            if card["superseded_by"]:
                counts += " · superseded by " + ", ".join(card["superseded_by"])
            lines.append(f"  {card['path']} · {counts}")
    return "\n".join(lines)


def render_text(payload: list[dict], part: str) -> str:
    if _is_role(payload):
        from .roles import render_role_text

        return render_role_text(payload)
    if part == "access":
        from .contract import render_access_text

        return render_access_text(payload)
    if part == "card":
        return _cards_text(payload)
    lines: list[str] = []
    for block in payload:
        if "doc" in block:  # --req match
            target = f" · target={block['target']}" if block["target"] else ""
            impl = block["implementation"]
            if block.get("effective_implementation") != block["implementation"]:
                impl = f"{block['implementation']}→{block['effective_implementation']}"
            lines.append(f"{block['ident']} · {block['doc']} · {block['priority']} · {impl}{target}")
            lines.append(f"  what: {block['what']}")
            lines.append(f"  why: {block['why']}")
            lines.append(f"  affects: {block['affects']}")
            if block["used_in"]:
                lines.append(f"  used_in: {', '.join(block['used_in'])}")
            if block["refs"]:
                lines.append(f"  refs: {', '.join(block['refs'])}")
            continue
        key = block["key"]
        if part == "status":
            eff = block["declared"]
            if block["effective"] != eff:
                eff = f"{eff}→{block['effective']}"
            impl = f" · impl={block['implementation']}" if block["implementation"] else ""
            by = f" · superseded by {', '.join(block['superseded_by'])}" if block["superseded_by"] else ""
            lines.append(f"{key} {eff}{impl}{by}")
            if block["supersedes"]:
                lines.append(f"  supersedes {', '.join(block['supersedes'])}")
        elif part == "summary":
            lines.append(f"{key}: {block['summary']}")
        elif part == "invariants":
            lines.append(f"{key}:")
            lines += [f"  - {i}" for i in block["invariants"]]
        elif part == "open-questions":
            lines.append(f"{key}:")
            lines += [f"  ? {q}" for q in block["open_questions"]]
        elif part == "sections":
            lines.append(f"{key}:")
            lines += [f"  {s['title']} ({s['chars']} chars)" for s in block["sections"]]
        elif part == "requirements":
            lines.append(f"{key} · {len(block['requirements'])} requirements")
            for q in block["requirements"]:
                target = f" target={q['target']}" if q["target"] else ""
                impl = q["effective_implementation"]
                if q["implementation"] != q["effective_implementation"]:
                    impl = f"{q['implementation']}→{q['effective_implementation']}"
                lines.append(f"  {q['ident']} {q['priority']} {impl}{target} — {q['what']}")
        elif part == "scenarios":
            lines.append(f"{key} · «{block['title']}» · {len(block['scenarios'])} scenarios")
            for s in block["scenarios"]:
                title = f" «{s['title']}»" if s["title"] else ""
                lines.append(f"  {s['ident']}{title}: {s['given']} / {s['when']} / {s['then']}")
                if s["tests"]:
                    lines.append(f"    tests: {', '.join(s['tests'])}")
        elif part == "steps":
            lines.append(f"{key} · {len(block['steps'])} steps")
            lines += [f"  {i+1}. {s['text']}" + (f" [{s['screenshot']}]" if s["screenshot"] else "")
                      for i, s in enumerate(block["steps"])]
        elif part == "implements":
            lines.append(f"{key}:")
            lines += [f"  implements {r}" for r in block["implements"]]
            if block["requirements"]:
                lines.append(f"  requirements {', '.join(block['requirements'])}")
    return "\n".join(lines)


# --- XML rendering ----------------------------------------------------------


def _xml_item_name(block: dict, part: str) -> str:
    if block.get("type") in ("role", "restrictions"):
        return block["type"]
    if "doc" in block:
        return "requirement"      # --req match
    if "role" in block:
        return "story"            # story card
    if part in ("scenarios", "steps", "implements"):
        return "story"
    if part == "status":
        return "status"
    return "doc"


def _xml_field(name: str, value) -> str:
    """Deterministic dict/scalar/list → XML; payload keys are our own field
    names, so they are always legal element names."""
    if value is None:
        return ""
    if isinstance(value, bool):  # before str/int: bool is an int subclass
        value = "true" if value else "false"
    if isinstance(value, (str, int, float)):
        return f"<{name}>{escape(str(value))}</{name}>"
    if isinstance(value, list):
        if not value:
            return f"<{name}/>"
        item = name[:-1] if name.endswith("s") and len(name) > 1 else "item"
        return f"<{name}>" + "".join(_xml_field(item, v) for v in value) + f"</{name}>"
    children = "".join(_xml_field(k, v) for k, v in value.items())
    return f"<{name}>{children}</{name}>" if children else f"<{name}/>"


def render_xml(payload: list[dict], part: str) -> str:
    items = "\n".join("  " + _xml_field(_xml_item_name(b, part), b) for b in payload)
    inner = f"\n{items}\n" if items else ""
    return f'<answer part="{escape(part)}" count="{len(payload)}">{inner}</answer>'
