# CLI and executor guide

## Overview

ProjectWeave operates **Projects** (GitHub Projects whose Tasks are repository
Issues) and shares AI provider capacity between them. GitWeave carries out one
Task. The responsibilities are:

- **ProjectWeave:** discovers managed Projects, observes shared AI usage, admits
  work under each Project's resource policy, **claims** Tasks (select one and set
  it `In Progress`), runs each claimed Task's Project graph, and runs independent
  Tasks concurrently when resources permit.
- **GitWeave:** the workflow inside one Task (Issue readiness → implement → PR → review/fix →
  merge → close), defined by the Project's `gitweave.json`.

Canonical state stays where it already lives: GitHub Projects (Task state), Git
and GitWeave (execution and provenance), and the providers (usage). ProjectWeave
keeps only in-memory state (running Tasks, locks, reservations); there is no
database.

## Root workspace and Projects

```text
workspace/
├─ projectweave.json          (shared resource policy, per Project)
└─ projects/
   ├─ app/                    (a Project workspace; "app" is its key)
   │  ├─ project.json  graph.json  gitweave.json
   │  ├─ .gitweave/repos/OWNER/REPO.git   (GitWeave's shared store per repository)
   │  ├─ repos/OWNER/REPO/                (command executors: shared Git source, cloned on demand)
   │  └─ worktrees/RUN-NODE-STEP/         (command executors: one temporary worktree per invocation)
   └─ api/
```

Managed Projects are auto-discovered: every `projects/<name>/` holding a
`project.json`. The directory name is the Project key. External paths are not
supported. Run every command below from the root workspace.

| Command | What it does |
| --- | --- |
| `projectweave init` | Create (or verify) `projectweave.json` and `projects/`. Never overwrites. |
| `projectweave init-project NAME …` | Create (or verify) `projects/NAME/` for one GitHub Project (see below). |
| `projectweave claim NAME` | Under the Project's lock, select one runnable Task, set it `In Progress`, and print it (or `null`). |
| `projectweave run-task NAME --task FILE\|-` | Run the Project's `graph.json` for an already-claimed Task (JSON from a file or stdin) and print the Run receipt. |
| `projectweave run-graph NAME --graph PATH [--input TEXT]` | Run a selected Project graph without claiming a Task and print the Run receipt. PATH is relative to `projects/NAME/`. |
| `projectweave report --output DIR` | Update opted-in Projects and write a self-contained [visual report gallery](reports.md). |
| `projectweave complete NAME --task FILE\|-` | Explicitly set the claimed Task's Project item to `Done`. |
| `projectweave run NAME` | One Task, synchronously: resource admission → `claim` → `run-task` → wait. |
| `projectweave coordinate [--once] [--poll-seconds N] [--web]` | The multi-Project loop and optional local dashboard (below). |
| `projectweave validate --graph FILE` | Static graph validation; no external calls. |

## Task lifecycle

- **claim** selects one runnable Task (open, nonarchived repository Issue in the
  configured Project with Status `Todo`, matching any configured repository and
  label rules, ranked P0/P1/P2 then oldest) and
  sets its Status to `In Progress`, holding a local per-Project file lock
  (`projects/NAME/.projectweave.lock`) only around select → mark. Manual `claim`
  and `coordinate` share the lock, so concurrent claims on one machine never pick
  the same Task. Only `Todo` Tasks are claimed, even if `project.json` sets no
  `eligible_statuses`. The printed Task shows its new Status, `In Progress`.
  Another claim may start while an earlier Task is still running.
- **run-task** runs the Project graph with the claimed Task at `/task`. The graph
  does only what it says: no implicit selection, Status change or completion.
- **complete** sets `Done` explicitly. The default path to `Done` is GitHub's
  built-in Project workflow when the Issue closes (the default GitWeave graph
  closes it after a merge); a custom Project graph can call the `complete`
  action under its own condition.

A Task that fails, or whose PR is left open, stays `In Progress`: it is not
retried automatically and never moved back to `Todo`. Set its Status to `Todo`
yourself to retry after reviewing the failure and existing artifacts. See
[Issue onboarding](#onboard-issues) for eligibility rules.

## Shared AI resources

Resource constraints are **opt-in** per Project and provider, in the root
`projectweave.json`:

```json
{
  "projects": {
    "app": {"weight": 2, "resources": {"codex": {"min_remaining_percent": 20, "estimated_usage_percent_per_task": 15}}},
    "api": {"resources": {"codex": {"min_remaining_percent": 20, "estimated_usage_percent_per_task": 5}}}
  },
  "poll_seconds": 300
}
```

- Only listed providers are observed and constrained. **A Project or provider
  that is not listed is not limited**: `coordinate` may start all of that
  Project's eligible Tasks at once. Omission does not forbid a provider.
- Usage is observed read-only, without a model call: Claude via the experimental
  `get_usage` stream-json control request (session, weekly all-models and reported
  model-specific weekly windows; see [Claude prerequisites](#claude-subscription-observation)), Codex via `codex app-server`
  `account/rateLimits/read` (the `primary` window).
- A candidate Task is admitted only if, for every listed provider and **every**
  observed window: `remaining − reservations of running Tasks −
  estimated_usage_percent_per_task ≥ min_remaining_percent`. Reservations are
  shared across Projects, since the provider allowance is shared.
- Starting a Task reserves its estimates in memory; when it ends the reservation
  is released and usage is observed again. Estimates are conservative safety
  margins that you tune by experience, not accounting.
- An observation failure (not installed, not signed in, timeout, unexpected
  output) makes that provider unknown and blocks Projects that list it.
- ProjectWeave never chooses a provider for a GitWeave node; the Task graph
  declares its own.

## Claude subscription observation

ProjectWeave uses Claude Code's experimental `get_usage` control request, the
interface behind the Agent SDK's
`usage_EXPERIMENTAL_MAY_CHANGE_DO_NOT_RELY_ON_THIS_API_YET()` method. This was
introduced in [Agent SDK 0.3.169](https://github.com/anthropics/claude-agent-sdk-typescript/releases/tag/v0.3.169).
The implementation and read-only smoke check were verified against Claude Code
**2.1.312 on macOS** on 2026-10-30. Other versions must support this control
request and the safety flags below; unsupported versions return unknown with an
upgrade/check-authentication message. No JavaScript SDK dependency is required.

The observer starts:

```sh
claude -p --safe-mode --no-session-persistence --input-format stream-json --output-format stream-json --verbose
```

It sends only `initialize`, waits for success, then sends `get_usage` with
`skip_behaviors: true`. It never sends a user message, `/usage` prompt, or model
request. Safe mode disables customizations including hooks and MCP servers;
`--no-session-persistence` avoids saving a conversation. Skipping behaviors
avoids scanning local transcripts. The subprocess and its process group are
terminated after the response or a timeout (60 seconds by default).

Use an existing Claude.ai subscription login that can retrieve plan usage
(typically Pro, Max, Team or Enterprise, with OAuth `user:profile` scope).
The installed CLI handles its own account, credential storage and configured
profile; ProjectWeave never extracts bearer tokens or reads the Keychain.
API keys, Bedrock/Vertex and other third-party providers do not supply these
subscription windows. A `claude setup-token` token without profile scope also
cannot supply them. A subscription plan alone does not guarantee that the
account exposes both session and weekly windows. See the official
[authentication guide](https://code.claude.com/docs/en/authentication).

`rate_limits_available` must be `true`, and `rate_limits` must be an object.
Eligibility does not guarantee any particular window. The supported current
schema is:

| Source | Meaning and normalized key |
| --- | --- |
| `limits[]`: `kind=session`, `group=session`, no scope | Current session, `session` |
| `limits[]`: `kind=weekly_all`, `group=weekly`, no scope | Current week (all models), `week` |
| `limits[]`: `kind=weekly_scoped`, `group=weekly`, `scope.model.display_name` | Current week (model label), normalized model name |
| `limits[]`: `kind=weekly_scoped`, `group=weekly`, `scope.surface.display_name` | Current week (surface label), `surface_` plus normalized name |
| `five_hour`, `seven_day` | Legacy projections of `session`, `week` |
| `seven_day_oauth_apps`, `seven_day_opus`, `seven_day_sonnet` | Optional weekly `oauth_apps`, `opus`, `sonnet` projections |
| `model_scoped[]` with `display_name` | Optional per-model weekly projections; may be filtered by the CLI's allowlist |

Structured rows use `percent`; legacy/model projections use `utilization`.
Both mean **used** percentage, so remaining is `100 - value`. Only finite
numbers in 0–100 count; booleans, nulls and numeric strings do not. A reset is
optional/null, otherwise it must be an ISO timestamp with a timezone. Known
equivalent rows/projections are deduplicated by window identity and must agree
on percentage and any supplied reset time. Conflicts, malformed measurements,
ambiguous scopes/names or unsupported kinds/groups remain unknown and block
admission, while independent valid measurements remain visible. Scoped names
cannot replace the reserved `session` or `week` base windows.

A non-null `limits` array enumerates the server's applicable meters for that
response. A session absent from this enumeration and its legacy projection is
recorded as **not reported as applicable**, without a percentage. This says
nothing about why it is absent, future plan rules, or unlimited allowance.
`is_active` must be a boolean: it chooses the server's headline meter, **not**
whether a row applies. An inactive scoped row still displays and constrains
work, including a reported 0% used (100% remaining). ProjectWeave considers all
supported model/surface rows, including rows a native display's model allowlist
might hide; it cannot assume that a Task will avoid a particular model/surface.

If `limits` is absent or null, applicability cannot be learned from an
enumeration. Legacy `five_hour` and `seven_day` remain required: a missing/null
base window is unknown, not inapplicable. Missing/null optional legacy windows
are omitted; malformed non-null windows are unknown. A malformed `limits` field
or row never proves absence. An empty enumeration without usable measurements
also cannot admit work. No empty set is treated as unlimited capacity.

Spending, extra-usage credits, activity breakdowns, and session costs/tokens are
not subscription quota windows and are never used to infer allowance.

The [interactive command reference](https://code.claude.com/docs/en/commands)
describes `/usage`, but [programmatic mode](https://code.claude.com/docs/en/headless)
has different command support. In 2.1.312, successful print-mode `/usage` can
return only session costs and token counts. Even zero cost/tokens say nothing
about subscription allowance. Interactive terminal scraping, status-line hooks
that need an existing active session, and local transcript cost estimates are
therefore not the observation source.

This API is experimental: schema and account support can change. The CLI owns
the upstream usage fetch/cache; this interface does not expose a source-age
field, so the dashboard timestamp is the time ProjectWeave received the reading,
not a guarantee of the upstream sample's age. A control error, unavailable flag,
null limits (including a failed network fetch), invalid JSON, missing data,
CLI exit or timeout is unknown. ProjectWeave does not retry within an observation
or fall back to costs or a model call. If unavailable, check `claude --version`,
`claude auth status`, network access and whether
`CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` disables the usage fetch. An operator
must resolve authentication or access problems; observation never logs in,
resets limits, buys credits, or changes providers/models.

Errors identify known schema paths and types without echoing account values or
raw control/authentication errors. Availability/fetch/control errors fail the
retrieval; nonempty top-level `error`, `errors`, or `rate_limits_error` indicators
also fail it. An incomplete parse returns its genuine measurements plus
`unknown` reasons. Both retrieval errors and unknown applicable measurements
block configured admission, even with a zero minimum; the graph `usage` action
likewise reports `partial` and `available: false` for incomplete readings.
No cached percentages are used for admission. Compare upstream omissions with
interactive `/usage`; never send a model turn to populate a missing window.

### Issue #117 investigation (2026-11-01)

A read-only reproduction of [#117](https://github.com/takahirox/projectweave/issues/117)
used the observer's exact safety flags and only `initialize` followed by
`get_usage` with `skip_behaviors: true`. Both control requests succeeded on
Claude Code **2.1.314 on macOS**. A filtered `claude auth status` check reported
a logged-in, first-party Claude.ai Max subscription. Credentials, account
identifiers, raw initialization/authentication output, and session statistics
were not recorded. No user prompt or model turn was sent.

The worktree checkpoint was `447fa023fc705ba53be5e9c02e098f3995655340`.
The installed `projectweave` entrypoint, inspected with its own Python
interpreter outside checkout import resolution, resolved to revision
`f37df93a98b894f2764bf37a1b261d36424a1b7d`; its unmodified `usage.py` was
byte-identical to the worktree observer. No active `projectweave coordinate`
process was found, so this check establishes the installed source, not the
revision of the earlier dashboard process.

The relevant sanitized response schema and indicators were:

| Field | Observed value or type |
| --- | --- |
| `rate_limits_available` | `true` |
| `rate_limits` | object |
| `rate_limits.five_hour` | explicit `null` |
| `rate_limits.seven_day.utilization` | integer |
| `rate_limits.limits[]` | two weekly entries: `weekly_all` (active), `weekly_scoped` (inactive) |
| `rate_limits.limits[].percent` | integer; no session entry was present |
| `rate_limits.model_scoped[]` | one entry with a string label and integer utilization |
| `rate_limits.seven_day_opus`, `seven_day_sonnet`, `seven_day_oauth_apps` | `null` |
| Top-level `error`, `errors`, `rate_limits_error` | absent |

The immediate cause of the unavailable state was an explicitly null session
window; the previous error described it only as invalid or missing utilization.
The response had no session measurement to recover, even in the structured
`limits` list. This evidence does **not** establish an
upstream format change, a weekly-only plan, or why the server omitted the
session window. Alternate fields containing dollar amounts or spending are
not a supported replacement for subscription windows.

The historical #117 fix reported `Required Claude session window rate_limits.five_hour is null`
with recovery guidance, and kept the entire observation unknown. It retained
support for valid numeric session, weekly and optional model windows; it did
not infer a session percentage from the available weekly data. #119 supersedes
that all-or-nothing policy using the schema rules above. The
[regression fixture](../tests/fixtures/claude-usage-null-session.json) preserves
this relevant structure as a reduced reproduction: percentages, timestamps,
model label and session statistics are synthetic, and unrelated fields are
omitted. Tests cover the control-only protocol, missing/null/malformed fields,
valid percentages including 0 and 100, errors, stale/unavailable dashboard
states and admission blocking with a zero minimum.

### Issue #119 schema and native-display comparison (2026-11-01)

[#119](https://github.com/takahirox/projectweave/issues/119) supplied a successful,
sanitized control-only response and native `claude --safe-mode --ax-screen-reader /usage`
comparison on **2.1.314**: session null, weekly utilization 30, `weekly_all`
active, `weekly_scoped` inactive, one `model_scoped` entry, and no top-level
usage errors. Native `/usage` showed **Current week (all models)** and
**Current week (Fable)** with reset times, and no **Current session**.
A fresh control-only check during #119 implementation also returned **70%
remaining weekly** and a reported **100% remaining Fable**, with no session
measurement. It sent only initialize/get_usage, without a model turn. This
matches the supplied native window set; it does not explain the upstream
session omission. A separate bounded native launch during implementation did
not reach a usage display, so the native comparison uses the Issue's confirmed
read-only evidence, not a new successful screen capture. Regression fixtures
retain the schema with synthetic percentages/timestamps (the reduced fixture uses 25% weekly utilization).

Interpretation was checked read-only against the installed **2.1.314** package's
embedded schema descriptions and render/projection code in
`@anthropic-ai/claude-code/bin/claude.exe`. Its structured usage-row schema says
that the server rows enumerate applicable meters, distinguishes empty arrays
from absent/null rows, and describes `is_active` as a headline selection. Its
native renderer skips null legacy session/week windows and projects model
weekly rows without filtering on `is_active`; the model projection uses an
allowlist. This directly rules out treating inactive scoped rows as
not-applicable. These are version-specific implementation facts, not a stable
public API guarantee. The
[official usage documentation](https://code.claude.com/docs/en/costs#using-the-usage-command)
distinguishes subscription plan bars from local session token/cost statistics;
it does not promise that every subscription always exposes a session window.
Neither that documentation nor the observed omission establishes a universal
plan change. Unsupported future schema remains unknown rather than silently
relaxing constraints.

Required **post-merge verification remains pending**: when the managed instance
can safely update, compare its deployed Dashboard with a fresh control-only
reading and native interactive `/usage`. Record actual displayed windows,
percentages, reset times and any unresolved upstream omission. Do not interrupt
active Tasks. Local parser/browser checks do not establish deployed behavior.

## Coordinator

`projectweave coordinate` runs in the foreground:

```text
observe listed providers → next admitted Project (weighted round-robin): claim and launch a Task
        ↑                        (repeat until no Project can take another Task)    │
        └──────────── a Task ends (release, re-observe) or poll_seconds pass ───────┘
```

Independent Projects progress concurrently, and one Project can run several
Tasks at once while admission allows. **Which Project gets the next launch
opportunity** follows a smooth weighted round-robin over the Projects that are
admitted and still have work: each gets credit equal to its optional `weight`
(default 1, a positive integer) per opportunity, and the one with the most
credit goes next. Credit persists across passes, so a Project that sorts first
cannot take all newly available capacity, every runnable Project gets recurring
turns, and a weight-2 Project gets about twice as many as a weight-1 Project
when capacity is scarce. This only orders launches: admission still decides
whether a Task may start, and no capacity is partitioned per Project. Fairness
applies among Projects admitted right now: a Project whose estimate is larger
than the remaining headroom waits while Projects with smaller estimates keep
fitting, so choose estimates with that in mind. Task selection within a Project
stays Project-local; there is no cross-Project Issue ranking. Each finished Task
is reported on stderr as one JSON line; on exit a summary (last observations,
reservations, runs) is printed. SIGINT or SIGTERM stops launching new work and
waits for running Tasks. `--once` makes a single pass, waits for what it
launched, and exits (useful for tests or cron). Exit status 1 means a Task, a
claim, or a Project's setup check failed; a Project whose
`project.json`/`graph.json` is invalid is skipped before claiming, so no Task is
left `In Progress` by a broken setup. The root config and the set of Projects
are read at start: restart `coordinate` after editing `projectweave.json` or
adding a Project. Any unexpected error also waits for the Tasks already running
before `coordinate` exits.

Add `--web` to serve the current process's execution dashboard at
`http://127.0.0.1:8765/`; the URL is announced on stderr. `--web-port PORT`
changes the port (`0` selects an available one), and `--long-running-seconds N`
sets the duration threshold (default 3600). The dashboard lists Project counts,
Tasks, execution details, available logs, and GitWeave graph progress. State is
held in memory and disappears when the process exits. The server stays available
while graceful shutdown waits for launched Tasks, then closes with the
coordinator. See [dashboard details](runtime.md#local-execution-dashboard) for
progress/event support and API endpoints.

Subscription usage on the top page is opt-in in the root `projectweave.json`:

```json
{
  "projects": {},
  "dashboard": {"usage_providers": ["codex", "claude"]}
}
```

Choose `codex`, `claude`, or both. Omit `dashboard.usage_providers` or use an
empty list to hide the section and perform no dashboard usage checks. These
checks run only with `coordinate --web`; resource admission rules remain
independent. Provider names are validated against the built-in usage observers.
Repeated names are observed and displayed once.

The coordinator uses the existing read-only usage observers at startup, after
each Task finishes (including failed Tasks and Tasks awaited during shutdown),
and every five minutes. Admission observations update the same process-local
cache and replace any dashboard request for that provider at that refresh.
Browser polling reads the cache only. The section shows each available window's
remaining percentage, native-style window label, reset time when supplied,
and measurement update time. `current` means a complete fresh reading; `partial`
means fresh valid measurements plus unresolved windows shown as Unknown. Partial
readings replace the displayed measurement set, so old values never masquerade
as fresh values for missing windows. The last complete-success time is tracked
separately and never advanced by a partial reading. A failed retrieval retains
the last measurement set and its timestamp as `stale`, shows the failure and
latest attempt time; expiration after five minutes also makes values stale.
With no usable measurements the provider is `unavailable`. Failures do not stop
coordination, and retained display values never substitute for current admission
observations. See the [cache data contract](runtime.md#local-execution-dashboard).

## Default Project workflow

A Project workspace holds two packaged templates:

| File | Layer |
| --- | --- |
| [`graph.json`](../projectweave/templates/graph.json) | Project graph, required: here just `execute` (GitWeave in Issue mode for `/task`) |
| [`gitweave.json`](../projectweave/templates/gitweave.json) | GitWeave Task graph: implement, review and merge one Issue |

The GitWeave Task graph runs, entirely inside GitWeave:

```text
readiness ─┬─ missing information → comment → wait for Issue update → readiness
           ├─ closed → finish without implementation or a PR
           └─ ready → check Issue is still open → implement
implement → publish PR → review ─┬─ findings → fix → publish PR → review (again)
                                 └─ approved → check source Issue → merge if open
                                                ├─ merged → close_issue
                                                ├─ open + merge failed → review (again)
                                                └─ closed → close_issue (no merge or retry)
```

- `issue_snapshot` reads the Issue identified by `github_repository` and
  `run_input.number`, including all external comments. `readiness` reviews
  that snapshot for clear behavior, scope and acceptance criteria, returning
  `status: "ready"` or `"needs_information"`, concrete `questions`, and the
  unchanged `snapshot`. Routine implementation choices use repository conventions.
- `ask_information` posts only the missing questions, with an automation marker
  keyed to the reviewed content to prevent duplicate comments for unchanged
  content. It rechecks for closure or changes before posting. Replies by the
  authenticated account count as external comments unless marked by automation.
- `wait_for_issue_update` is a resident command, with no AI invocation during
  polling. It compares title/body and external comment IDs/content, including
  edits and deletions, rather than `updated_at`. Automation comments and label
  or other metadata-only changes do not trigger another review. The reviewed
  snapshot survives the comment/wait handoff, including replies arriving during
  review. Polls run every 60 seconds for the first hour, every 300 seconds until
  24 hours, and every 3600 seconds thereafter, without a cutoff. Each wait
  invocation uses one graph step regardless of its number of polls.
- `check_issue_open` checks closure immediately before implementation and
  returns to readiness if content changed since approval. If closed initially,
  while waiting, or at this guard, the graph finishes without implementation,
  publishing, merging or commenting an outcome. Its terminal data is
  `{status: "closed", questions: [], snapshot: {title, body, comments}}`;
  there is no PR identity. Graph completion still produces a completed Run receipt.
- The generated Project executor has `timeout: null`, allowing unlimited
  waiting. GitWeave command/graph timeouts are omitted. Waiting holds the Task's
  resource reservation and its In Progress status. `coordinate --once` and
  coordinator shutdown wait for launched Tasks, including these waiting Runs.
  Process/host restart recovery is out of scope; inspect checkpoints before
  manually retrying an interrupted Task.
- `implement` implements the Issue and commits with a human-readable message.
- `publish` opens (or updates) a PR that says `Closes #N`.
- `review` checks the PR against the Issue for missing and unnecessary scope,
  correctness and tests, and treats a PR that cannot be merged cleanly into the
  current default branch as a blocking finding.
- `fix` addresses the findings, and the PR is updated again. For a conflict with
  the default branch, the fix agent fetches the current default branch itself
  and brings the PR up to date.
- `merge` reads the source Issue from `github_repository` and `run_input.number`
  immediately before each merge attempt. If closed, it skips the merge and
  returns `merged: false`, `retry: false`, and `merge_commit: ""`. If the Issue
  cannot be read or confirmed open, execution stops without merging. When open,
  it merges only the reviewed head, **with a merge commit** so GitWeave's
  checkpoint notes stay in the branch history, and never bypasses required
  checks or reviews. Success returns `retry: false`; a failed or blocked merge
  (for example because another PR changed the default branch meanwhile) returns
  `retry: true`. Only `retry: true` returns to review and the review/fix loop,
  then tries `merge` again with a fresh Issue read.
- `close_issue` runs after success or a merge skipped due to Issue closure.
  On success it makes sure the Issue is closed; otherwise it preserves the
  Issue's current state and never reopens it. It comments the outcome and
  forwards `pr`, `merged`, and `merge_commit` unchanged. Closure therefore ends
  with `merged: false`, `merge_commit: ""`, and `closed: true`, keeping the PR.
- `max_steps: 30` is shared by readiness, review/fix and merge iterations.
  Only meaningful updates invoke readiness again and consume additional steps.
  With `retries: 0`, a Run that cannot
  converge (for example a merge that keeps failing for another reason, such as
  pending required checks, after repeated review/merge attempts) or fails at
  runtime stops without merging. No failure comment is added; any earlier
  readiness questions or published PR remain, and the Task stays In Progress
  for a human.

**This merges into the default branch without a human review** once the review
agent approves. Agents push, open PRs and merge with your `gh` and Git
credentials. Edit `gitweave.json` (for example the `merge` instruction) if you
want a human to merge. The Project graph can be extended with explicit
Project-level steps (for example a `complete` action);
[`examples/`](../examples/) contains specialized feature examples such as the
[review/fix loop](#reviewfix-loop).

## Initialize

Install ProjectWeave, `gh`, and GitWeave on PATH first.

```sh
mkdir workspace && cd workspace
projectweave init
projectweave init-project app --project-owner my-team --project-number 7
projectweave init-project api --project-owner my-team --create-project "API" \
  --resource codex:20:5
```

`init-project NAME` works like a Project-level init in `projects/NAME/`:

- `--project-number N` or `--create-project TITLE` (mutually exclusive) selects
  the GitHub Project; `--project-owner` is required unless `project.json`
  already names the owner. User and organization Projects v2 work; enterprise
  hosts do not. No candidate is chosen when selection is missing.
- `--resource PROVIDER:MIN:ESTIMATE` (repeatable) opts the Project in to shared
  resource admission by adding `projects.NAME.resources.PROVIDER` to the root
  `projectweave.json`. Only missing entries are added; a different existing
  entry is reported as a conflict and never rewritten. Without it the Project is
  unconstrained, and init never invents a policy.
- `--link-repository OWNER/REPO` (repeatable) links same-owner repositories to
  the GitHub Project (see below).
- `--repository OWNER/REPO` restricts runtime Task selection to that repository;
  it does not link the repository or add Issues.
- `--required-label LABEL` and `--excluded-label LABEL` (repeatable) set runtime
  label rules. All required labels must be present; any excluded label prevents
  selection. No label names are required by default.
- `--provider codex|claude` and `--model MODEL` shape a new `gitweave.json`
  (below).

It writes three files into `projects/NAME/`:

| File | Purpose / human input |
| --- | --- |
| `project.json` | Project owner/type/number, standard Priority order `P0`, `P1`, `P2`, `eligible_statuses: ["Todo"]`, plus any explicit repository/label rules |
| `graph.json` | The Project graph: `execute` GitWeave in Issue mode for the claimed Task; only the GitWeave graph path is made absolute |
| `gitweave.json` | The Task graph (Issue readiness → implement → PR → review/fix → merge, retried only for an open Issue's merge failure → close_issue); every agent node uses Codex with its native default model, or the `--provider`/`--model` choices (Claude adds `bypassPermissions`) |

### Provider and model

Without flags, every agent node uses **Codex with its native default model** (no
`model` entry), so the first Run needs no provider/model/graph/instruction edits.
These choices apply to **every agent node** of the GitWeave Task graph.

- `--provider codex|claude` selects the GitWeave provider (default `codex`).
- `--model MODEL` writes an explicit model; without it no model is written and
  the provider's native default applies.
- **`--provider claude` also writes `"permission_mode": "bypassPermissions"`.**
  Non-interactive Claude otherwise cannot edit files or run commands, so the Run
  could not implement the Issue. With it, the agent edits files and runs commands
  in its GitWeave worktree without asking; init's output repeats this. Remove the
  setting from `gitweave.json` if you want to restrict Claude. Codex runs with
  GitWeave's default Codex sandbox (`danger-full-access`).

Install and authenticate the chosen provider CLI yourself. Flags only shape a new
`gitweave.json`: if one exists with a different provider or model, init reports
the conflict and leaves it unchanged. Without flags, an existing file's provider,
model and permission edits are reused.

### Project fields

The default workflow retains the standard Priority order **P0, P1, P2**.
Init reads every page of Project fields before deciding Priority is missing. It
reuses a `Priority` single-select field containing each required option name
exactly once (additional options and any display order are allowed), or creates
that field with P0/P1/P2 options when absent. An incompatible type, missing or
ambiguous required options, or ambiguous field name is reported without repair.
Init also verifies that the Project's `Status` field (GitHub's built-in one) is a
single-select with `Todo`, `In Progress` and `Done` options (claim sets
`In Progress`; `complete` sets `Done`). It never creates or repairs
Status: a missing field or option is reported for you to add in the Project.
Init never creates or requires an `AI execution` field and ignores any existing
one, including incompatible types or options. It does not configure Project
workflows, create labels, select Issues, add Project items, assign priorities,
run AI, install tools, change auth, or push. Unknown or unset Priority values
sort below P0/P1/P2; setting an Issue priority remains a human choice. Draft
Project items are not Tasks. Repository and label scope rules are optional and
stored in `project.json`; setup accepts human edits to these rules on reruns.
Explicit flags must match saved settings; conflicts are reported without
rewriting files. Repository linking is independent of runtime scope.

### Optionally link repositories

Linking shows the Project in a repository's Projects tab and makes adding its
Issues easy. It is not required by the runtime. Only the named repositories are
linked (nothing is inferred from the current directory or Project items). Init
reads every page of the Project's linked repositories first; an already-linked
repository (compared case-insensitively) is reported under `existing`, and init
never unlinks. A repository with a different owner is rejected before any GitHub
change. Linking does not affect Task selection, add Issues, or write anything
to the workspace files. A failed link is an init
failure (exit 2): completed pieces stay in the report, and rerunning init with
the same option reuses them.

### Report, reruns and failures

Both graphs receive static validation, including the public `gitweave validate`
command, which runs no agents. Static validity is not live execution readiness.
Workspaces created before the quick-start defaults may still contain
`CONFIGURE_PROVIDER`/`CONFIGURE_MODEL`; init reports them in `missing` until you
set a provider and either a model or no `model` entry.

Init prints JSON with `initialized`, `ready`, `created`, `existing`, `missing`,
`failure`, `human_actions`, and `next_commands`. Exit 0 means mechanical setup
completed; exit 2 means incomplete setup. `ready` stays false: shallow checks
cannot certify provider credentials, Issue comment permission, future Issue
eligibility, or provenance publication access. Init requires working `gh` and
GitWeave commands, `gh` authentication and Project read access. Project or
missing field creation needs Project write access. Failure reports give the
current check and a concrete recovery action; argument errors name the argument.
After a field creation failure (including a lost response), rerun init to
inspect all fields and reuse any compatible field already created.

Rerun `projectweave init-project NAME` to reuse the saved Project selection.
Files are never overwritten; missing files are generated. The small
compatibility check accepts this fixed scaffold with an edited GitWeave
provider/instruction plus optional `model`, `effort`, `sandbox`,
`permission_mode`, per agent node. Other graph or policy edits are reported as
incompatible with this initializer, not repaired or treated as invalid for the
runtime; continue managing a customized setup manually. Symlinked setup files are
rejected. Partial failures leave ordinary files and GitHub state in place, with
completed pieces in the report; the Project identity is saved first, before
field creation, so a rerun can reuse it. If Project creation succeeds remotely
but its response or local save fails, inspect
`GH_HOST=github.com gh project list --owner OWNER` and rerun with
`--project-number NUMBER` before considering another creation. Avoid concurrent
init invocations.

For earlier layouts (a single workspace with `resources.json` or a Project
graph that selected and marked Tasks itself), create a separate root workspace
and run `init-project`, then deliberately reapply provider/model edits. Do not
replace a customized workspace with generated files. Existing root workspaces
can use the eligibility migration below without regenerating their graphs.

## Onboard Issues

Choose manual onboarding or GitHub's built-in auto-add before starting
`coordinate`. Runtime eligibility requires an open repository Issue that is a
nonarchived member of the intended Project with Status `Todo`, matching any
configured repository and label criteria. No additional permission field or
`Pending` Status is needed. GitWeave remains independent of Project state.

### Configure runtime eligibility

For a Project scoped to one repository with `task` required and `draft` excluded,
initialize it with:

```sh
projectweave init-project app --project-owner my-team --project-number 7 \
  --repository my-team/app --required-label task --excluded-label draft
```

Or deliberately edit the scope settings in an existing `projects/app/project.json`
while keeping its owner, number, graph and provider/model choices:

```json
{
  "owner": "my-team",
  "owner_type": "organization",
  "number": 7,
  "priority_order": ["P0", "P1", "P2"],
  "eligible_statuses": ["Todo"],
  "repository": "my-team/app",
  "required_labels": ["task"],
  "excluded_labels": ["draft"]
}
```

These labels are examples, not universal defaults. Both label arrays default to
empty, and an omitted repository filter allows Issues from any repository in
the Project. Repository and label comparisons are case-insensitive. Every
required label must be present and none of the excluded labels may be present;
other labels do not matter. `eligible_statuses` can further restrict `Todo`,
but cannot make `In Progress`, `Done` or an unset Status runnable.

For **manual onboarding**, add an open Issue to the Project and set Status to
`Todo` (see [Running a Task](#running-a-task)). The same runtime label and
repository rules apply to manually added items.

For **built-in auto-add**, use one GitHub Project per repository and configure
one auto-add workflow in each Project for that repository. In the Project's
menu → **Workflows**, edit **Auto-add to project**, select the repository and a
filter such as `is:issue is:open label:task -label:draft`, then choose
**Save and turn on workflow**. Here `draft` means a repository label, not a draft
Project item. Auto-add supplies membership only; set Status to `Todo` afterward.
Existing matching Issues are not backfilled when the workflow is enabled; add
them manually. See
[GitHub's auto-add documentation](https://docs.github.com/en/issues/planning-and-tracking-with-projects/automating-your-project/adding-items-automatically).
Init does not configure Project workflows.

Auto-add filtering does not recheck labels on an item already in a Project.
ProjectWeave separately loads current labels and applies the configured runtime
rules at every selection. With the example settings, removing `task` or adding
`draft` prevents future selection even when the Issue remains in the Project.
If you configure only Auto-add and omit runtime label rules, existing members
are eligible regardless of their labels.

### Lifecycle and completion

Claim sets eligible Tasks to `In Progress` before execution; failed Tasks stay
there and are never automatically reset to `Todo` or retried. Closed Issues and
archived Project items are excluded. To prevent future selection, change the
Issue's labels under the configured rules, move its Status out of `Todo`, or
archive/remove its Project item. Changing eligibility does **not** cancel an
already-running Task. The generated Task graph separately checks source Issue
closure immediately before each merge attempt; closure skips merging and stops
retries. Other eligibility changes are not rechecked before merge. Cancellation
and human-approval Pause/Resume are outside this Issue's scope.

In the Project's menu → **Workflows**, verify **Item closed** is enabled and
sets Status to `Done`; edit and choose **Save and turn on workflow** if needed.
GitHub enables closure automation by default, but verify reused Projects too.
See [GitHub's built-in automations](https://docs.github.com/en/issues/planning-and-tracking-with-projects/automating-your-project/using-the-built-in-automations).
The Issue close reason (`Completed` or `Not planned`) distinguishes the outcome.
`projectweave complete` (or a graph complete action) also sets `Done` explicitly.
A reopened Issue needs deliberate review of Status and eligibility before
another run; an item with Status `Done` is not selected.

### Migrate existing Projects

Before upgrading a continuously running coordinator, stop new launches and
review every Project's open `Todo` items: existing `AI execution = Not ready`
values will no longer exclude them. In each `projects/NAME/project.json`,
deliberately set the desired `repository`, `required_labels` and
`excluded_labels`, and move any other items out of `Todo` or archive/remove them.
For the example onboarding filter, use `required_labels: ["task"]` and
`excluded_labels: ["draft"]`. An older singular `label` setting must be manually
replaced with `required_labels: ["YOUR_LABEL"]`; validation reports this rather
than silently converting it.

Existing root workspace configuration without label rules remains valid, but
selects all open, nonarchived `Todo` Issues in the Project subject to its optional
repository filter. The old `AI execution` field may stay in GitHub or be manually
removed after review; its values are ignored. Init never deletes existing
GitHub fields, converts permissions into labels, or overwrites workspace files.
Rerunning init without scope flags preserves manually edited label/repository
settings; passing conflicting flags fails with instructions to edit manually.
Graphs, resource admission and explicit provider/model choices are unchanged.
ProjectWeave never resets usage limits, buys allowance, or switches models or
providers to bypass a limit. Restart the coordinator after verifying the rules.
Eligibility changes do not cancel Tasks already running; inspect their state
and artifacts before any deliberate retry.

### Verify onboarding before continuous operation

Keep `coordinate` stopped while checking membership and settings:

1. Add an intended open Issue manually or through the configured auto-add
   filter. Confirm it appears once in the intended repository's Project.
2. Set Status to `Todo`. Verify the Project also has `In Progress` and `Done`
   options, and that the Issue matches the runtime repository and label rules.
3. Verify **Item closed** sets `Done`, or plan to use explicit `complete`.
4. Review the resource policy (limits are opt-in) and authenticate the executor
   as above. From the root workspace, start `projectweave coordinate`; the
   coordinator polls and admits eligible work.

## Running a Task

After installing/authenticating your provider CLI, use either onboarding path
above. For manual onboarding, add an eligible Issue to the GitHub Project and
set its Status:

```sh
# From the root workspace; replace 7, my-team, app, and the Issue URL.
ISSUE_URL=https://github.com/owner/repo/issues/123
GH_HOST=github.com gh project item-add 7 --owner my-team --url "$ISSUE_URL"
# Then set the item's Status to "Todo" and verify configured repository/label rules.
projectweave run app          # or: projectweave coordinate
```

`run` prints `{"status", "project", "task", "record", "observations"}`: `status`
is `not_admitted` (with `reason`), `no_work`, or the Run's `completed`/`failed`.
`run-task` prints the Run receipt: Run ID, status, failure (or null), executed
steps, per-node results, ordered events, last result, resources, and
`cleanup_failures` (worktree removals that failed). Exit 0 means
normal completion (including no work or not admitted); exit 1 is a Runtime
Failure; exit 2 is invalid input/setup or a failed claim. Receipts contain
selected Issue content and bounded executor error text, so handle them like
project data. Adding an Issue to the Project and setting fields require Project
write access.

The GitWeave executor runs `gitweave run --graph gitweave.json --repo OWNER/REPO
--issue N` for the claimed Task, with the Project workspace as its working
directory. In this Issue mode GitWeave fetches the repository's default branch
HEAD itself into one shared bare repository per GitHub repository,
`.gitweave/repos/OWNER/REPO.git` (lowercased). Runs reuse it, so only new objects
are fetched, and each Run's records stay in its own refs and notes there (see
GitWeave's runtime docs). Its nodes receive `run_input`
(`{"kind":"issue","number":N}`) and `github_repository`, and read the Issue
themselves. ProjectWeave clones nothing for GitWeave; push the changes you want
included to the default branch. GitWeave's Git transport and the agents' pushes
use your Git credentials, so for HTTPS run `gh auth setup-git` or use SSH. The
default GitWeave agents are instructed to commit their changes with a concise,
human-readable message referencing the Issue; GitWeave then adds its
`GitWeave RUN_ID …` checkpoint commit on top, so the history shows both what
changed and the execution record. If the agent leaves changes uncommitted, the
checkpoint still captures them; only the readable message is missing. GitWeave
pushes provenance refs/notes to the Task's repository during a live Run. If the
workspace is itself a Git repository, ignore `.gitweave/`, `repos/`,
`worktrees/` and `*.lock`.

**Command executors with a Task are repository-aware and get one isolated worktree per
invocation.** This is an invariant: concurrent Tasks never share a mutable working
tree (GitWeave already guarantees the same with its own per-Task worktrees). The
Run keeps a shared checkout of the claimed Task's repository (`task.repository`)
at `<Project workspace>/repos/OWNER/REPO` only as the Git object source; executors
never receive it. The first Task
from a repository clones it with `gh repo clone`; later Runs reuse the directory
only if it is itself a Git checkout (not merely inside another repository) whose
`origin` is that repository on github.com (HTTPS or SSH form, case-insensitive).
An existing directory that is not such a checkout is never overwritten or
repurposed: the Run fails. Every invocation then runs `git fetch origin` and
creates a detached worktree at the **remote default branch tip (`origin/HEAD`)**
under `<Project workspace>/worktrees/<run_id>-<node>-<step>/`; that path is the
request's `checkout`. If `origin/HEAD` is missing or the default branch was
renamed, run `git remote set-head origin --auto` in the shared checkout. Clone,
fetch, origin and worktree-creation failures are `checkout` Runtime Failures
before the executor launches. Operations on the shared checkout are serialized
per repository with a lock file beside it. **The worktree is a temporary
sandbox:** it is removed (`git worktree remove --force`, then `prune`) when the
executor exits, whether it succeeded or failed, so anything that must outlive the
Run has to be published by the executor itself (commit/push/PR or another
external result). A removal failure is listed in the receipt's
`cleanup_failures` and does not change the Task's outcome. A Run that is killed
hard (SIGKILL, a crash) cannot clean up: remove leftovers under `worktrees/` with
`git -C repos/OWNER/REPO worktree remove --force PATH` and `git worktree prune`.

Authenticate `gh` with Project read access (claim), Project write access (Status
updates) and Issue comment permission (the GitWeave graph's `close_issue`
comments the outcome; a custom writeback node also comments). The runtime
targets github.com, including user and organization Projects v2; classic
Projects and enterprise hosts are not supported. A Project workspace can also be
written by hand from the templates and `examples/project.json`; init manages
only files it generated. The GitWeave adapter reads stdout JSON only and does not
import GitWeave; `provenance_remote` optionally maps to GitWeave's
`--provenance-remote`.

## Node reference

All nodes have `kind` and optional `inputs`, an object mapping names to JSON
pointers into the Run context `{project, task, resources, results, last, run_id, input}`,
where `task` is the claimed Task given to `run-task`, or null for `run-graph`.
`input` is operator text from `run-graph --input`, or null. No templating or shell
evaluation occurs. A graph runs only what it lists; the canonical graph is just
`execute` with `inputs.task = "/task"`.

| Node | Required configuration/inputs | Output data |
| --- | --- | --- |
| `action: load` | none | `items`: nonarchived open Issues and their metadata (custom graphs; `claim` does selection by default) |
| `action: select` | `inputs.items` | `task`: highest ranked eligible Issue or null |
| `action: resources` | optional `config.requires` allocation | `resources` snapshot and `available` admission boolean |
| `action: usage` | `config.providers`: nonempty unique list of supported providers; optional `config.min_remaining_percent` (0–100) | `status`, per-provider `usage` windows/errors, and `available` when a threshold is supplied |
| `action: execute` | `executor`; `inputs.task` required for GitWeave, optional for commands; optional nonempty `requires`, `inputs.context` | executor's Result data |
| `kind: agent` | same as execute plus `instruction`; omit action | executor's Result data |
| `action: status` | `inputs.task`, `config.status` (an existing Status option) | the Status name set; no comment |
| `action: complete` | `inputs.task`; no config | sets the Task's Status to `Done`; no comment |
| `action: writeback` | `inputs.task`, `inputs.result`; optional `config.status` | updated Status name or null; comment URL in references |
| `action: result` | `config` containing a complete Result | literal Result, useful for terminal no-work branches |

Agent instructions describe project-level thinking such as evaluation, planning,
or review. The runtime simply delivers them to the executor. A command wrapper
must honor the instruction; a GitWeave graph must make use of the supplied request.
There are no specialized planner/reviewer node kinds. Execution nodes accept no
configuration options; omit `config` or use an empty object. Executor Runtime
Failures are preserved in the Run receipt and stop the Run without automatic
GitHub mutations. A valid executor Result is retained in failure details if
accounting fails. GitHub writeback is an explicit graph action. Failure routing
is not supported, so downstream actions do not run after a Runtime Failure.

`resources.config.requires` tests whether an entire allocation can be admitted
without charging it. Actual execution checks again and charges before launching.
An unavailable allocation returns `data.status: "resource_exhausted"`; it is not a
launch failure. `run-task` supplies no metered envelope, so these metered checks
apply only when a graph is run through the `Runtime` API with one; `run-graph`
also supplies no metered envelope. Shared AI
usage is admitted by the coordinator instead (see Shared AI resources). No task
returns null from select; graphs that select should branch before executing.
Missing pointer targets are Runtime Failures.

To change Project Status after execution, add a writeback node with
`"config":{"status":"Done"}`.
Use a conditional branch to select that node only when the executor's structured
outcome warrants it. A GitWeave task verdict can be selected at
`/results/execute/data/outputs/0/data/approved` if its graph returns that field.
The runtime does not equate GitWeave completion with task approval. The canonical
Project graph only executes (the Task was already marked `In Progress` by
`claim`) and has **no writeback or complete node**: the GitWeave Task graph's `close_issue` node comments
the outcome on the Issue, and Status needs no final update (a merged PR closes
the Issue and GitHub sets `Done`; otherwise the Task stays `In Progress`). A custom
graph can still add a writeback node after `execute`; with the default Task graph
the terminal output's data carries `pr` (number, URL, head), `merged`,
`merge_commit` when merged, and `closed`. Writeback posts the full JSON Result,
which can include local paths such as GitWeave's store, so consider that before
using it on public Issues.

## Observing provider usage in a graph

Use `action: usage` to read current subscription allowance for explicitly named
providers (`claude`, `codex`). Each invocation reuses the existing read-only
observers: Claude's `get_usage` control request and Codex's `account/rateLimits/read` app-server
request. No AI model is called to inspect usage. The corresponding provider CLI
must be installed and authenticated. Unsupported provider names fail graph
validation before any observation or work starts.

The ordinary Result contains, for example:

```json
{
  "message": "Provider usage observed",
  "data": {
    "status": "ok",
    "usage": {
      "claude": {"windows": {"session": 72, "week": 48, "fable": 85}},
      "codex": {"windows": {"primary": 63}}
    },
    "available": true
  },
  "references": [],
  "usage": {}
}
```

Window values are **remaining percentages**, from 0 to 100. `data.usage` is
subscription observation data; the top-level `usage` field is reserved for
metered executor accounting. Read an individual window with a pointer such as
`/results/usage/data/usage/codex/windows/primary`. Provider failures appear as
`{"error":"reason"}` instead of `windows`, with `data.status: "error"`; other
providers' successful observations remain in the result. Incomplete parsing
retains genuine `windows` with `unknown` reasons and `data.status: "partial"`
when no retrieval failed. Optional `window_details` carries labels/reset times,
and `absent` records base windows omitted from an applicable-meter enumeration.
Failed observations do not reuse old readings. Unexpected observer exceptions
stop the Run with a `usage` Runtime Failure.

Because `if` and `loop` compare equality, you may explicitly configure
`min_remaining_percent` to obtain `data.available`: true only when **every
applicable window of every requested provider** is known and meets or exceeds
that threshold. Any retrieval error or unknown measurement makes it false.
Without this option, `available` is absent; the action chooses no threshold. Claude's optional `fable` window participates
when reported. This action accepts no executor or resource allocation.

A minimal loop observes before each work step and stops below 20% remaining:

```json
{
  "version": 1,
  "max_steps": 100,
  "nodes": {
    "usage": {
      "kind": "action", "action": "usage",
      "config": {"providers": ["claude", "codex"], "min_remaining_percent": 20}
    },
    "work": {
      "kind": "agent",
      "instruction": "Perform one bounded unit of Project work and return a Result",
      "executor": {"type": "command", "argv": ["./work-once"]},
      "inputs": {"context": "/results/usage/data"}
    }
  },
  "flow": [{"loop": {
    "flow": ["usage", {"if": {
      "path": "/results/usage/data/available", "equals": true,
      "then": ["work"], "else": []
    }}],
    "while": {"path": "/results/usage/data/available", "equals": true}
  }}]
}
```

Copy [examples/usage-loop.json](../examples/usage-loop.json) to
`projects/app/usage-loop.json`, supply an executable `projects/app/work-once`
wrapper following the command Result contract, and run
`projectweave run-graph app --graph usage-loop.json`. Choose the providers and
threshold for your graph explicitly. The loop checks the named observation
result even after `work` replaces `/last`. Although loops run their body at
least once, the `if` skips the first work step when allowance is already low or
unknown. Each new iteration observes again before launching more AI work.
Continued sufficient allowance is bounded by `max_steps`.

This works with Taskless `run-graph` and Task-backed graphs. It observes a current
snapshot and does not reserve allowance or interrupt work already running.
Coordinator Task admission and metered resource accounting remain unchanged.
No monitoring, provider switching, purchases or allowance resets are added.

## Review/fix loop

[examples/review-fix.json](../examples/review-fix.json) is a Project graph for a
claimed Task (both agents take `inputs.task = "/task"`) whose whole flow is this
loop:

```json
{
  "loop": {
    "flow": [
      "review",
      {"if": {
        "path": "/results/review/data/approved",
        "equals": false,
        "then": ["fix"],
        "else": []
      }}
    ],
    "while": {"path": "/results/review/data/approved", "equals": false}
  }
}
```

The first review always runs; fixes run only after rejection. The loop checks
the named review result after the conditional fix, so a fix cannot overwrite the
approval being tested through `last`. A rejection leads to another review; an
approval exits without a fix. Configure both wrapper paths before live use.
Review must return a boolean `data.approved`; wrappers receive the claimed Task
and the preceding result as context. This example
performs no writeback.

Validate without invoking wrappers:
`python3 -m projectweave validate --graph examples/review-fix.json`.
The body must be nonempty. Each loop entry consumes one step, each iteration
start (including the first) consumes another, and body nodes/controls consume
their usual steps. All nested controls share `max_steps`; no body executes after
the limit is exhausted. State and resource balances carry forward, with latest
per-node results and all completed invocations in events. Missing condition data
or any body Runtime Failure stops the Run without retries or continuation.

## Command executor contract

An executor object is either:

```json
{"type":"command","argv":["/path/to/wrapper","--option"],"timeout":3600}
```

or:

```json
{"type":"gitweave","graph":"/path/to/graph.json","timeout":3600}
```

GitWeave receives the selected Task's `OWNER/REPO` as `--repo` and its Issue
number as `--issue`, and runs from the workspace; `repo` is not configurable.

The timeout is positive seconds or explicit `null` for no timeout; default
3600 when omitted. The generated GitWeave executor uses `null` for resident
readiness waits. `projectweave issue-readiness snapshot|comment|wait|guard`
is the deterministic GitWeave command helper: it reads the GitWeave context
from stdin and emits one `{message, data}` envelope. It requires ProjectWeave
on PATH in GitWeave worktrees; provider/model flags apply only to agent nodes.
GitHub requests each have a 120-second timeout. Timeout terminates the direct
process group; descendants
that deliberately detach are outside that control. No requests are retried.

Command stdin is one JSON object:

```json
{
  "task": {"title":"Example", "body":"Task description", "repository":"owner/repo"},
  "checkout": "/path/to/workspace/projects/app/worktrees/RUN-execute-1",
  "context": {},
  "resources": {"api":{"unit":"USD","available":8,"accounting":"reported","charged":2}},
  "allocation": {"api":2},
  "instruction":"Evaluate the selected task",
  "run_id":"opaque-run-id"
}
```

The resources snapshot is after reservation. Action execute sets instruction to
null; agent supplies its declared instruction. The wrapper must emit exactly
one JSON Result to stdout and use stderr for logs. Exit nonzero means Runtime
Failure; ordinary task failure is an exit-zero Result with appropriate data.
For example:

```json
{"message":"Needs revision","data":{"approved":false},"references":[],"usage":{"api":0.7}}
```

Reported usage uses the declared resource unit and is required for every reserved
resource in `reported` mode. All required reports must be valid before any
settlement. Each is settled once with `available += reserved - reported` and
`charged += reported - reserved`. In the example above, reserving 2 and reporting
0.7 leaves 9.3 available and 0.7 charged. Reporting 12 instead leaves -2 available
and 12 charged without a Runtime Failure; later executions requiring `api` cannot
launch. Admission reserves all `requires` atomically or launches nothing.

Usage is optional in `reservation` mode and never adjusts the reserved charge,
even when reported above the reservation. Unreserved usage is ignored for
settlement, whether or not the resource appears in the envelope. All supplied
usage still undergoes common Result validation: an object mapping nonblank
resource names to finite, nonnegative numbers (not booleans). Missing required
reports, invalid Results, or executor Runtime Failures stop the Run and retain
all reservations without partial settlement or inferred refunds.

Units need not be universal: use one GitWeave Run, one request, tokens, or USD as
appropriate. For exact fractional accounting, use integer units such as
microdollars. The runtime uses JSON numbers, not a monetary ledger. GitWeave
supports reservation mode only because aggregate usage is absent from its public
CLI response.

A wrapper can enforce native budgets when its provider offers them. ProjectWeave
reflects reported consumption and constrains subsequent admission; it cannot
prove native consumption or enforce an in-flight spending limit. It performs no
allowance discovery or reset. Graph/resource configuration is trusted and must
declare the resources an executor may consume in `requires`.

## Running a Project graph without a Task

Save an explicit Project graph under `projects/app/`, then start it from the root
workspace:

```sh
projectweave run-graph app --graph analysis.json --input "Inspect the Project"
```

The command validates `project.json` and the selected graph, and prints the same
Run receipt as `run-task`. Exit 0 means completion, 1 a Runtime Failure, and 2
invalid input/setup. It does not need `graph.json`, a Task, or root coordinator
configuration. Starting the Run neither claims an Issue nor changes Project
Status. Only explicit graph actions or commands can perform external operations.
This command does not use the coordinator's shared provider admission policy.

Graph paths are relative to the Project workspace, including subdirectories;
absolute paths and paths escaping it (also through symlinks) are rejected.
The usual sequential flow, `if`, `loop`, structured results and `max_steps` apply.
The CLI starts the graph once; loops belong in the graph.

A minimal graph can run a command without `inputs.task`:

```json
{
  "version": 1,
  "nodes": {
    "analyze": {
      "kind": "agent",
      "instruction": "Analyze the Project and return findings",
      "executor": {"type": "command", "argv": ["./analyze-project"]},
      "inputs": {"context": "/project"}
    }
  },
  "flow": ["analyze"]
}
```

Supply an executable `projects/app/analyze-project` wrapper that follows the
command Result contract above. For a runnable example requiring only Python,
copy [examples/project-context.json](../examples/project-context.json) to
`projects/app/analysis.json`: it returns the Project configuration and operator
input without contacting GitHub or an AI provider.

Taskless command nodes run in the Project workspace and receive `task: null`,
`project` (validated `project.json`) and `input` (text or null), plus the normal
`context`, `resources`, `allocation`, `instruction` and `run_id` fields. They
receive no `checkout`, and files they create in the workspace persist. `/project`,
`/resources`, `/results`, `/last`, `/run_id` and `/input` are available to graph
input pointers; `/task` is null. Agents and execute actions share this behavior.
Nodes that explicitly supply `inputs.task` still require a Task object and use
the existing isolated repository worktree. GitWeave Issue mode still requires
a valid Issue-backed Task. Status, complete and writeback actions still require
a valid Task from this Project; no Task is fabricated for them.

## Failures and operational limits

Claims are serialized per Project by a local file lock, so claims on one machine
never select the same Task. The lock and the coordinator's reservations are
single-machine and in-memory: do not run coordinators on several machines (or
several coordinators with separate resource budgets) against the same Projects. A crash after an external effect may leave GitHub
updated without a receipt; there is no resume or idempotency database.

Writeback preflights the requested Status option, posts the comment, then updates
Status. If the second operation fails, the receipt reports the completed comment
reference and preserves the executor result. If a response is lost, remote effects
are unknown. A new Run can duplicate comments, or execute the same task if its
Status is back to `Todo` (for example after a lost In Progress response or a manual
reset); inspect
GitHub and the receipt before rerunning. Failures do not trigger fallback executors.

## Verification

Run `python3 -m unittest discover -s tests -v`. The suite exercises the real CLI
and subprocess boundary with deterministic fake `gh`, `gitweave`, and command
executables (including fake `claude`/`codex` usage observers), covering
pagination, claiming, both execution paths, writeback, failures, resource
admission, and the coordinator's concurrency and reservations.
No live executor or GitHub mutation is part of this suite. It verifies the public
contracts against fixtures, not installed GitWeave behavior, actual permissions,
provider accounting, or network behavior. Real GitWeave execution can consume AI
allowance and publish provenance; live validation remains an operator action.

Init tests use strict external-command fixtures for Git/GitHub/GitWeave, including
first use, reruns, incompatible files, failures and partial recovery. Readiness
tests cover pagination, question deduplication, meaningful updates, closure,
handoff races and simulated long-wait cadence. To additionally validate the
generated template with a local GitWeave checkout's public CLI and exercise its
actual control-flow code with mocked node results, run
`GITWEAVE_SOURCE=/path/to/gitweave python3 -m unittest discover -s tests -v`.
These optional checks cover ready, not-ready/update/review, closed, successful
merge, open-Issue merge failure/retry, closure before merge (including after a
failed merge), and step-budget routes. They perform no AI execution or GitHub
mutation. Existing workspace configs are never rewritten by init; see the
[workspace migration guide](../README.md#repairing-existing-workspace-graphs)
to apply the guard to an older config.
