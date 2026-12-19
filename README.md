# pydacc

DACC methodology for Python: a gate, an append-only journal and an access layer
so that humans and agents share one interface and never re-introspect the tree.

This is the minimal core (first slice). It mirrors dacc's journal schema and
content-hash algorithm exactly, so a Python project is interchangeable with a
Rust one at the proof level.

## What works now

- `pydacc journal hash [rev]` — content hash of a tree without the journal
  (SHA-1 of the filtered `git ls-tree -r -z` listing).
- `pydacc journal show` — print journal events with strict validation.
- `pydacc map [--format json]` — static introspection of Python models.
- `pydacc model_fields <model>` / `pydacc xmlid <id>` / `pydacc tests <module>`
  (`--format text|json`) — static point queries: fields of a model with type
  and declaring module, where an XML id is defined and inherited, the test
  classes of a module. No Odoo runtime.
- `pydacc req_diff` / `coverage` / `stats` / `history` (`--format text|json`) —
  readiness and coherence: docs/code drift (PLANNED requirement whose models
  already exist), module → artifact matrix, LOC product-vs-tests + test counts,
  journal summary (works per day, tempo, recent). Static, no Odoo runtime.
- `pydacc gate` — run the check catalog and report a verdict.
- `pydacc measure <paths> [--format json]` — session-log analyzer: what agent
  tool results (Qwen Code / Claude Code) spend context on; the same analyzer
  measures the baseline before the machine channel and the state after it.
- `pydacc digest <run.log|reports-dir> [--format text|json|xml]` — essence
  of an Odoo test-run log (ported from the pilot's testkit): verdict, failures,
  demo-data root causes, env-skips; always names the path to the full log and
  the exact number of suppressed derivative lines. The runner stays in the
  project.
- `pydacc docs query [--module M] [--kind K] [--ident N] [--part P] [--req ID]`
  `[--format text|json|xml]` — point query over the docs registry: a decision
  card with the computed status (supersedes included), one requirement by
  ident, the scenarios/tests of a story, P0-not-implemented backlogs — the
  answer in hundreds of bytes instead of the 14–76 KB render or source file.
  `xml` is the self-describing view (≈ json in size, ~2.4× text) — for deep
  answers and weaker models; `text` stays the default. Requirements may declare
  `evidence=(model(...), xmlid(...))` and `tests=(...)`; `docs check` then
  computes the effective implementation from them and flags disagreement with
  the hand-written axis, and `--implementation` filters on the effective one.
- `pydacc docs access --write|--diff|--show ROLE|--model MODEL` and
  `docs query --kind role [--ident K] [--part card|groups|matrix|menus|contract]
  [--model M]` — the roles registry (see «Roles and access» below): what each
  role can do, computed from the groups, `ir.access.csv` and menus of the
  project, kept as per-role snapshots checked by `docs check`; `--part
  contract` is what the live decisions design for the role, `docs query --part
  access` the «Доступ» of a decision (see «Access contract»).
- `pydacc mcp` — MCP server over stdio (optional extra `pip install
  'pydacc[mcp]'`, official SDK): the read-only channel tools as MCP tools with
  schemas from the signatures — map, where, refs, docs_query, docs_check,
  digest, journal_show, model_fields, xmlid, tests, req_diff, coverage, stats,
  history, role_access. The base install stays
  dependency-free; mutating commands stay in the CLI. Text answers are capped
  at a channel budget with an explicit truncation marker (json/xml are the
  full-output formats); `refs` walks the project's own tree, pruning vendored
  code and virtualenvs.

### Project MCP tools (`[[mcp-tools]]`)

Project-specific read-only tools are declared in `pydacc.toml` — pydacc wires
them into the server, the project owns the command (the same trust boundary as
the gate catalog). `command` is an argv list with `{param}` placeholders, no
shell; stdout is the answer.

```toml
[[mcp-tools]]
name = "gate_status"
description = "Состояние последнего прогона гейта (read-only)."
command = ["python3", "scripts/gate_status.py"]

[[mcp-tools]]
name = "i18n_gaps"
description = "Непереведённые строки модуля (read-only)."
command = ["python3", "scripts/i18n_gaps.py", "--module", "{module}"]
params = { module = "имя модуля" }
```

## User stories (`pydacc docs`)

A module may carry user stories in `addons/<layer>/<module>/stories/NNNN.py`
(one `story(...)` per file, number = file name, ref: `ref(module, "story", "NNNN")`):

```python
from pydacc.spec import ref, scenario, step, story

STORY = story(
    module="hrm_core", title="Приём на работу",
    role="кадровик", goal="оформить приём", benefit="работник появился в штате",
    implements=(ref("hrm_core", "plan", "0001"),), requirements=("HRM-EFF-01",),
    steps=("Открыть «Сотрудники»", step("Открыть карточку", "static/description/stories/hire_1.png")),
    scenarios=(scenario("S1", "работник без назначения", "кадровик принимает",
                        "создано назначение", tests=("hrm_core.tests.test_hire.TestHire.test_hire",)),),
)
```

A story in a dependent module extends it (superposition): `extends=ref(...)`,
new `scenarios`, `replaces={"S1": scenario("S1", ...)}`,
`steps_after={"Открыть карточку": ["Заполнить СНИЛС"]}`, trailing `steps`.

- `pydacc docs check` — shape, unique scenario idents, `extends` only into the
  transitive `depends` (base never extends country, no cycles), `replaces` /
  `steps_after` against the composed base, `implements` / `requirements`
  against rfc/plan docs, test ids resolve to file/class/method, screenshots exist.
- `pydacc docs render --solution <module> [--format json]` — user guide of a
  solution: stories of its `depends` closure with extensions applied in
  dependency order. `docs list|status|render --module` include stories.

### Guide fields (all optional)

```python
STORY = story(
    module="hrm_core", title="Приём работника", role="кадровик", goal="…", benefit="…",
    section="Работники", order=10,                     # guide chapter / place in it
    menus=("hrm_core.menu_hrm_employees_list",),       # menu items the story belongs to
    notes="Приём — только с даты.",                     # user-facing «Важно»
    dev_notes="Мастер — hrm.employee.wizard.",         # developer guide only
    scenarios=(scenario("S1", "…", "…", "…", title="Приём с будущей даты"),),
)
```

- `section` / `order` (default 100) — base story only; an extension inherits them.
- `menus` — fully qualified xml ids `<module>.<menu id>`; an extension may add
  menus (merged after the base ones). `docs check`: menus need a `section`
  (in the base story); the module part must be the story module or in its
  `depends` closure; the id must be a `<menuitem id>` (nested ones too) or a
  `<record model="ir.ui.menu" id>` in that module's `*.xml` (id with or without
  the module prefix).
- `notes` / `dev_notes` — extensions append theirs.
- `scenario(..., title=…)` — short caption shown in the user guide instead of the ident.

### Audiences

`pydacc docs render --solution M [--audience dev|user] [--format md|json]`
(`--audience` only with `--solution`; default `dev`).

- `dev` — stories in module dependency order with scenarios (Дано/Когда/Тогда,
  tests), modules, section, menus, technical notes.
- `user` — end-user guide: `# Руководство пользователя`, a `##` chapter per
  section (sections by the minimal `order` of their stories, then name;
  stories without a section in the last chapter «Прочее»), a `###` story per
  story (by `order`, then title): «Роль: цель, чтобы польза.», `#### Как сделать`
  (numbered steps, screenshots), `#### Как это работает` (one rule per scenario:
  «**Заголовок.** Если <дано> и <когда>, то <тогда>.»), `> **Важно.** <notes>`.
  No tests, refs, modules or `dev_notes`.

### Guide JSON (for an in-app help center)

`--format json` prints one object; `format` is bumped on incompatible changes.

```text
{
  "format": 1, "audience": "user" | "dev", "solution": "<module>",
  "stories": [{
    "key": "<module>::story/NNNN",        # stable id: base story module + number
    "section": str,                       # "" = no section (md: «Прочее»)
    "order": int,
    "title": str, "role": str, "goal": str, "benefit": str,
    "menus": [str],                       # "<module>.<menu xml id>", base then extensions
    "steps": [{"text": str, "screenshot": str}],   # screenshot: path from the project
                                                   # root ("" = none); for Odoo the URL is
                                                   # /<module>/<path inside the module>
    "scenarios": [{"ident": str, "title": str, "given": str, "when": str, "then": str}],
    "notes": [str],                       # base first, then extensions
    "modules": [str]                      # base module, then extensions applied
  }]
}
```

`user` stories come in guide order (chapters, then order within them). `dev`
stories come in module dependency order and additionally carry `module`,
`ident`, `implements` (`[{module, kind, ident}]`), `requirements`, `dev_notes`
(`[str]`) and `tests` in every scenario.

### In-app help export (`static/help/stories.json`)

`pydacc docs help [--check] [--module M]` writes, for every module with
stories, `addons/<layer>/<module>/static/help/stories.json` with that module's
OWN stories — base stories and extensions as written, NOT composed: which
extensions apply depends on what is installed, so the help module (Odoo
`core_help`) composes them at runtime. A `static/help/stories.json` in a
module without stories is an orphan and is deleted. Only stale files are
rewritten; the command refuses (exit 2) when a story of an exported module
does not load or `--module` names no module.

- `--check` writes nothing, prints the stale files (missing, outdated,
  orphan), exits 1 if any.
- `pydacc docs check` reports the same files as
  `<path>: stale help export — run \`pydacc docs help\`` (like `docs/user.md`
  freshness); a module with no stories and no file is fine.

The file is deterministic (`json.dumps(..., ensure_ascii=False, indent=1)` +
newline, stories by number, keys in this order); `format` is bumped on
incompatible changes. End-user audience only: no tests, Дано/Когда/Тогда,
`implements`, `requirements` or `dev_notes`.

```text
{
  "format": 1, "module": "<module>",
  "stories": [{
    "key": "<module>::story/NNNN",
    "ident": "NNNN",
    "extends": "<module>::story/NNNN" | null,  # null = base story
    "section": str, "order": int,               # base only ("" / 100 in an extension)
    "title": str,
    "intro": str, "role": str, "goal": str, "benefit": str,   # base only
    "menus": [str],                             # "<module>.<menu xml id>"
    "steps": [{"text": str, "screenshot": str}],  # screenshot: URL "/<module>/<path inside
                                                  # the module>" ("" = none)
    "scenarios": [{"ident": str, "title": str, "text": str}],
    "replaces": {"<ident>": {"ident": str, "title": str, "text": str}},
    "steps_after": {"<anchor step text>": [{"text": str, "screenshot": str}]},
    "notes": [str]                              # the story's own «Важно» (0 or 1 item)
  }]
}
```

Composition a consumer must apply (mirrors `pydacc` `compose`):

1. Load the files of the installed modules; for every base story
   (`extends: null`) collect the stories whose `extends` chain leads to it,
   keeping only those whose whole chain is installed.
2. Apply the base, then the extensions in module dependency order (dependencies
   first, ties by module name; an extension of an extension after the one it
   extends). Applying one story:
   - `replaces`: swap the scenario with that `ident` in place;
   - `scenarios`: append;
   - `steps_after`: insert after the first step whose text equals the key
     exactly, and after the steps earlier stories already inserted there (a later
     extension reads after an earlier one); an unknown anchor is skipped;
   - `steps`: append;
   - `menus`: merge, keeping the first occurrence;
   - `notes`: append.
3. `key`, `section`, `order`, `title`, `intro`, `role`, `goal`, `benefit` come
   from the base story.

## Architecture renders (`docs render --all`)

`pydacc docs render --all --out DIR [--stale]` renders the whole registry for
people (rfc, plan, user docs and stories) — **one file per document**, so a
document id maps to exactly one place:

```text
DIR/index.md                      modules: link to their index, number of documents
DIR/<module>/index.md             documents of the module: id (link), title, type, status, implementation
DIR/<module>/<kind>-<ident>.md    hrm_core/rfc-0020.md, plan-0001.md, story-0003.md
DIR/<module>/<kind>.md            a document without a number: rfc.md (`__rfc__.py`), user.md
```

- The path follows from the id `module::kind/ident` and back (`hrm_core::rfc/0020` ↔
  `hrm_core/rfc-0020.md`; `rfc` and `plan` of the same number are different files).
- The title is the id: `# hrm_core::rfc/0020 — <title>` (also in the single render
  `docs render --module M --kind K --ident N`, where references stay plain text).
- References to other documents (`Связано`, `Пересматривает`, `Ссылки`, a story's
  `Расширяет` and `Реализует`) are relative links ``[`hrm_core::rfc/0020`](../hrm_core/rfc-0020.md)``;
  a reference to a document that does not exist stays plain text. Section bodies are
  free text and are not touched.
- The first line of every file is a marker
  `<!-- pydacc-render doc=<module>::<kind>[/<ident>] hash=<H> -->` (`index=<module>` /
  `index` for the contents). `H` is the last git commit that touched the document's source
  (and the sources of documents superseding it — they decide its status); an untracked file or a
  tree outside git gets a hash of the contents. The index hash covers the set of its documents.
- `--stale` writes nothing: it compares the markers with the sources per document and prints
  `stale:` (outdated), `missing:` and `extra:` (a marked file no document corresponds to any more)
  lists, exit 1; all fresh — `arch renders fresh`, exit 0.
- Rendering removes only files **with the marker** that the new set does not contain — also the
  flat `DIR/<module>.md` of the former one-file-per-module layout — and a directory it emptied. A file
  without the marker is never removed or overwritten (a clash on a path to write is an error, exit 2);
  foreign directories stay.

## Roles and access (`security/roles.py`)

A role is a kind of document next to rfc/plan/story: a job (`profile`) or an
add-on duty (`duty`) with the groups that give it its rights. A module declares
its roles in `addons/<layer>/<module>/security/roles.py` (Odoo never imports
it); a module that depends on the declaring one supplements a role with
`extends=True`, the same superposition as stories.

```python
from pydacc.spec import role, technical, zone

ROLES = (
    role("hr_head", title="Руководитель кадровой службы", who="Отвечает за кадры предприятия",
         groups=("hrm_core.group_hr_manager",), includes=("hr_senior",),
         zones=(zone("hr_head", level="company"),), companies="many", kind="profile"),
)
TECHNICAL = (technical("bpm_core.group_bpm_user", "входит через sm_employee"),)

# in sm_core (depends on hrm_core):
ROLES = (role("hr_head", extends=True, groups=("sm_core.group_sm_hr_manager",)),)
```

- `groups` are full `module.group_id` of the declaring module, its dependencies
  or `base`; `includes` are keys of roles of the same reach whose rights come
  with the role; `zones` are posts (a record of the project's zone model), not
  rights; `companies` is `one` or `many`; `kind` is `profile` (default) or
  `duty`. A supplement sets none of title/who/kind/companies.
- `TECHNICAL` lists groups no role grants directly (implied only, used by
  code, demo) with the reason.

**Access builder** (`pydacc.odoo.access`, no Odoo): reads what a module's
manifest loads — `res.groups` records (`implied_ids` / `implied_by_ids` as
`(4, ref)`, `(6, 0, [...])`, `Command.link`…), `security/ir.access.csv` (a row
with a group is a permission and ORs with the others, a row without one is a
restriction that ANDs; domains as text) and menus (`groups`, parents, action,
the read access to the action's model) — plus the groups of `base`. A form it
does not know is a problem, never ignored.

**Snapshots**: `docs access --write` writes `<snapshots>/<role>.txt` (groups
with what they imply, models with operations and domains, visible menus) and
`_restrictions.txt` (rules that bind everyone, once). `docs check` fails when a
file differs from the computed access, printing the diff — changes that grow
access first, marked `WIDEN`. `docs access --diff` shows the same without failing
the build (exit 1 on a difference), then — information only, not in the exit
code — the **target** of the PLANNED decisions (see «Access contract»);
`--show ROLE` prints a computed snapshot; `--model M` lists who can do what on a model.

**`docs check`** — errors: a project group in no role and not `TECHNICAL`; a
role naming an unknown group or zone; duplicate key, includes cycle, includes of
an unknown role or of a module it does not depend on, a supplement without its
base or from a module that does not depend on it; snapshot missing / orphan /
different; any unsupported form in the access data. Warnings: a group with no
access rows and no use in code, views or data; a project model (not abstract or
transient) with no access rows; a group both `TECHNICAL` and in a role.

**Queries**: `docs query --kind role` answers the card, the groups with what
they imply (`--part groups`), models with operations and domains (`--part
matrix`) and visible menus (`--part menus`); `--model M` answers who can do
what on a model. MCP: `role_access(role, model)` and `docs_query` with the same
parts.

Configuration — `[roles]` in `pydacc.toml`:

```toml
[roles]
snapshots = "addons/solution/app/tests/access"   # without it snapshots are not checked
zone_model = "hrm.responsibility.role"           # without it zone codes are not checked
zone_field = "code"
skip_layers = ["test"]                           # layers that are not the product
story_role = "off"                               # off | warn | error: a story's `role` must be a role key

[roles.external_groups]                          # groups of modules outside addons/ (base is built in)
"mail.group_mail_user" = ["base.group_user"]
```

## Access contract («Доступ» of a decision)

Access is designed before the code. An rfc/plan document carries a structured
«Доступ» (`access=`, a field like `requirements`):

```python
from pydacc.spec import grant, no_access, rfc, sees

doc = rfc("hrm_absents", "Заявка на отпуск", "accepted", ..., access=(
    grant("hr_head", "hrm.leave", "cru", scope="company"),
    grant("manager", "hrm.leave", "r", scope="subordinates_today"),
    grant("hr_head", "hrm.leave", "action:approve", test="hrm_absents.tests.test_leave.LeaveCase.test_approve"),
    grant("employee", "hrm.leave", "u", scope="own", when="только черновик",
          test="hrm_absents.tests.test_leave.LeaveCase.test_edit_draft"),
    sees("hr_head", "hrm.employee", ("general", "pdn"), note="..."),
))
# a decision that touches no access says so: access=(no_access("только подпись"),)
```

- `grant(role, model, ops, *, scope, when, test, note)`: `role` is a key of the
  roles registry; `ops` ⊆ `crud` plus named actions (`"action:approve"`, a string
  or a list); `scope` is one of `own`, `subordinates_today`, `participant`,
  `company`, `all` — required with `crud` letters and never defaulted; `when` is a
  condition in words. A grant with `when` or an action must name its `test`
  (`module.tests.file.Class.method`, resolved like the tests of a scenario). Actions
  are not computed from the code: their only check is the test. A test that does
  not exist (no module, file, class or method) is an error — except for a decision
  that is `PLANNED`, or a DRAFT that is not `IN_PROGRESS` / `IMPLEMENTED`: there it is the
  warning `test not written yet`, so the goal names the real test to be written. A
  malformed id or a test file that does not parse is an error always, and so is a
  grant with `when` or an action that names no test.
- `sees(role, model, data, *, note)`: the classes of data the role sees on the model.
  The classes of fields are declared by modules in `security/data.py` (Odoo never
  imports it): `DATA = (data_class("hrm.employee", "pdn", fields=("birthday", "inn")),)`.
  A field no class names is `general`. Declarations of several modules add up; a
  class outside the vocabulary, an unknown model, a field in two classes or a field
  the model does not have is an error (a field that may come from a parent outside
  the project — a mixin, a delegate — only a warning).
- The *live* decisions (DRAFT or ACCEPTED, not superseded) add up to the contract of
  a role; a role also has the contract of the roles it `includes`. How far the
  decision is (`implementation`) says what the code is held to:
  - `IN_PROGRESS` / `IMPLEMENTED` (and unset or `OBSOLETE`, checked strictly as before) —
    the «Доступ» is the **contract**: the comparison below, errors and warnings;
  - `PLANNED` — the «Доступ» is the **goal**, the code is yet to change. It puts no
    model under contract, and its differences from the code are not errors and not
    warnings of `docs check` but the **target** (below). `implementation="planned"`
    must be written: a decision that does not say is a contract.

**What `docs check` compares** (when the project declares roles): the access the
files compute for a role — groups with `implied`, `ir.access.csv`, with the
restrictions that bind everyone ANDed in — against the contract, per model that
some live grant or sees names (that model is *under contract*: every role with
access to it must be covered).

- A domain of a row is classified into scopes (`pydacc.odoo.domains`): a leaf on
  the current user (`user.id`, `user.partner_id.id`…) is `own`; on the user's
  companies (`company_ids`, `company_id = False`) `company`; the project says which
  fields mean `participant` / `subordinates_today` / `own` in `[roles.domains]`
  (`is_subordinate_today` is built in); a leaf comparing a field with constants is a
  filter on the data and says nothing of whose records; `&` narrows, `|` widens.
  Scopes: everything is within `all`; `own`, `subordinates_today` and `participant`
  are within `company` (the company rules bind every record) and not within each
  other. The `access` operator (`('record_id', 'access', 'read')`, «as readable as
  the parent record») is the role's own scope on the comodel of the field for the
  same operation, followed recursively (a cycle adds nothing); a parent the role
  cannot reach makes the row give nothing. A domain the builder cannot read (a
  group of the user, an operator it does not know, an expression, a comodel the
  code does not declare) is an **error naming the leaf**, never a guess.
- The code gives MORE than the contract — an operation no live grant gives, a scope
  not within the granted ones, a class of data no `sees` gives a role that can read
  the model — is an error `WIDEN`. The code gives LESS — a grant whose operation or
  scope the code does not reach, a `sees` of a role that cannot read the model —
  is the warning `not implemented`. Only the entries of the decisions that are not
  `PLANNED` count: a model is under contract as soon as such an entry names it. When
  a model is named by a contract decision and by a `PLANNED` one, the contract decides.
- **Target** (the `PLANNED` decisions): the same comparison against the goal, as
  information. For each `PLANNED` decision that has grants or sees: `not implemented: …`
  — what the code does not give yet; and, for the models only `PLANNED` decisions
  name: `code is wider than the goal: …` — what the code gives beyond the goal (an
  operation, a scope, a class of data), `cannot compare with the goal: …` — a domain
  the builder cannot read; `model … is not in the project's code or access rows yet`. `docs check` neither fails nor warns on the target. It is
  shown by `docs access --diff` (a block after the snapshot diff, not in the exit
  code) and `docs query --part access` (`target`: a list of lines, empty when the
  code already gives the goal, `null` when it cannot be computed — no roles or broken
  access data; `goal`: true for a live `PLANNED` decision with entries). When the
  decision moves to `IN_PROGRESS` the same lines become errors and warnings.
- Also errors: an unknown role (with a hint), a `when` or an action without a test,
  a test id that does not resolve, a class of data outside the vocabulary, an
  «Доступ» section in a project without roles. An unknown model is a warning (the
  contract may come before the code) and an error for a decision that is
  `IMPLEMENTED`; for a `PLANNED` one it is a line of the target, not a warning.
- `[roles] require_access = "off" | "warn" | "error"`: whether a decision that is
  not `IMPLEMENTED`/`OBSOLETE` (rfc/plan, not the module contract) must have an
  «Доступ» or `no_access(reason)`.

Queries: `docs query [--module M --kind rfc --ident N] --part access` (without
`--ident`, only the decisions that have a section; a `PLANNED` one with its target),
`docs query --kind role --ident K --part contract [--model M]` (the grants and sees
of the role and of the roles it includes, each with the decision it comes from and
`goal` when that decision is `PLANNED`); MCP: the same through `docs_query`.
`docs render` shows the section as «Доступ».

```toml
[roles]
require_access = "off"                      # off | warn | error
data_classes = ["general", "pdn", "pay", "medical"]   # the vocabulary of sees / data_class

[roles.domains]                             # field-path patterns (fnmatch) of a leaf -> its scope
participant = ["current_approver_ids", "log_ids.user_id"]
```

## Not done yet (next slices)

- Runtime Odoo-registry introspection (the authoritative gate catalog).
- The compiled git-hook (Rust launcher) enforcing the invariants.
- `emit` (generated AGENTS.md / QWEN.md) and `where`/`refs` resolvers.

## Tests

```bash
python3 -m unittest discover -s tests -t .
```
