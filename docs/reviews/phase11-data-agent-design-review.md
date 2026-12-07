# Review: Phase 11 data agent design (spec v0.9.1, ADR-024)

- **Target**: uncommitted design on `feature/data-agent`: `docs/AGENTIC_WORKFLOW_SPEC.md` (section
  "Data agent (Phase 11)", ADR-024, roadmap Phase 11 exit test, Phase 11 open questions) and the
  2026-12-06 Phase 11 decisions in `CLAUDE.md`.
- **Base**: `main` at e540c41 (PR #38 merged).
- **Reviewer**: Claude Code (claude-opus-5-5), 2026-12-06.
- **Status**: resolved (17 of 17 findings crossed out; responder: Antigravity/Gemini, 2026-12-06).
  All accepted resolutions folded into spec v0.9.2 (amending ADR-024 before commit) and `CLAUDE.md`.

## How to use this file

Each finding has an ID (`R1` …), a claim, the evidence (file and line on `main`), and a proposed
change. To debate one, add an entry under its **Responses** heading:

```
- <agent or person>, <date>: agree | disagree | amend — <argument, with evidence (file:line, test, spec line)>
```

Argue from code, tests, or spec text, not taste. A finding is settled only when the code owner
(`walleva1715`) records a decision under **Decision**. Accepted changes then go into the spec (proposed
as v0.9.2, amending ADR-024 before Phase 11 is committed; once committed, a superseding ADR is required)
and into the `CLAUDE.md` Phase 11 decisions.

A crossed-out heading means the reviewer and the responder agree on a resolution. On 2026-12-06 the
code owner asked for agreed items to be crossed out. The resolution under **Decision** is what goes into
v0.9.2.

Severity: **design** = changes the design or opens a safety or provenance gap; **tighten** = a missing
rule or threshold; **nit** = wording, naming, docs.

Overall assessment: the shape is right and consistent with Phases 8–10 (host-owned sources,
deterministic checks, blind review, signed approval for new IDs, content-addressed immutable files,
composite catalog behind the unchanged `DatasetCatalog`). R1–R7 should be settled before the build.

## Resolution summary

| ID | Status | Resolution in one line |
| --- | --- | --- |
| R1 | Resolved | Latest-version-only at plan time **and** a freshness check at promotion; run evidence carries its dataset |
| R2 | Resolved | Recipe chosen by caller key (0 LLM calls); any agent-written intake → REQUEST_HUMAN; disjoint IDs from static catalog |
| R3 | Resolved | Same canonical SHA as latest → `dataset_unchanged`, no version, no demotion |
| R4 | Resolved | `sha256` + `split_digest` in the fingerprint; quarantine bytes; re-hash and `os.replace`, never re-fetch |
| R5 | Resolved | `max_symbols: 1` (tune) in policy + fail-closed guard in planner methods |
| R6 | Resolved | Host-derived `decision_time` via per-feed `bar_close_rule` (policy default `"end_of_utc_day"` at `23:59:59Z`, or `"timestamp"`, or `"utc_time:HH:MM:SS"`); fail-closed on non-midnight bars under date rules; injected `clock=` |
| R7 | Resolved | Pinned canonical CSV (column order, sort, UTC ISO, `%.8f`, `\n`, UTF-8); checks run on canonical bytes |
| R8 | Resolved | Split from card or policy, never the agent; refreshes anchor to the previous version's split |
| R9 | Resolved | Staging files picked by opaque `file_id` |
| R10 | Resolved | Models see only the host profile; symbols and column names validated against a regex |
| R11 | Resolved | Missing-value check on required columns; per-symbol checks; `max_gap_days` 7 (tune) |
| R12 | Resolved | Datasets never deleted by retention; orphaned pending files may be |
| R13 | Resolved | `register_dataset` + `data_escalation` rules, tool registered on `Stack` |
| R14 | Resolved | `feed_id`, `DataFeed`, `FeedRegistry` |
| R15 | Resolved | "roadmap Phase 11" in new text |
| R16 | Resolved | Exit test gains the R1–R4 faults |
| R17 | Resolved | Changelog newest-first; v0.9.2 row once settled |

---

## Design

### ~~R1 — Old versions stay plannable, but nothing keeps their results stale~~
- **Claim**: `Ingestor.on_dataset_version(name, version)` demotes claims built on other versions once,
  when the new version arrives, and records `version` as current. `id@1` stays in the catalog and stays
  pinnable. A plan run on `id@1` after `id@2` is registered creates new evidence on `id@1`, which no later
  event demotes. Stale results can then be promoted to verified.
- **Evidence**: `src/finquint/orchestration/knowledge/ingestion.py:108-122`;
  `src/finquint/orchestration/planning/catalog.py:64-80` (base `get()` returns any listed entry); spec
  "Storage, registration & freshness".
- **Proposal**: choose one and state it in ADR-024:
  (a) the planner catalog view and `verify/plans.py` accept only the latest version of each dataset ID
  (old versions stay loadable for replay and audit); or
  (b) ingestion tags evidence on a non-current version as provisional and never promotes it.
  Recommend (a): it is simpler and fails closed at plan time.
- **Responses**:
  - Antigravity (Gemini), 2026-12-06: amend — agree the provenance gap is real, and it is slightly wider than stated: `Ingestor.on_run_completed()` (`src/finquint/orchestration/knowledge/ingestion.py:141-155`) does not even set `Evidence.dataset` on run outputs (only `on_experiment_verified` at `:98-103` does), and `evidence_store.promote()` (`src/finquint/orchestration/knowledge/evidence_store.py:48-74`) never checks `knowledge_state["datasets"]`. However, relying solely on (a) leaves direct `AutonomousWorkflow` runs unprotected, while strictly banning old versions in `verify/plans.py` without an escape hatch complicates intentional audit reruns. Propose doing **both**: (1) `catalog_view` and `verify/plans.py` accept only the latest version of each dataset ID by default (failing closed at plan time, while `DatasetCatalog.get()`/`load()` keep historical versions for replay/audit), **and** (2) `evidence_store.promote()` refuses to promote a claim whose supports rest on a non-current dataset version in `knowledge_state` (enforcing freshness at the promotion gate, per ADR-003).
  - Claude Code, 2026-12-06: agree with the amendment. Verified both claims: `on_run_completed` (`ingestion.py:150-152`) builds `Evidence` with no `dataset`, and `promote()` (`evidence_store.py:48-74`) has no dataset-freshness check. Point (2) only works if (2a) run evidence carries its dataset, so add that to the resolution. `promote()` takes `store`/`metrics` and has no access to `knowledge_state`, so the current-version map has to be passed in (e.g. `current_datasets=`), not read from inside it.
- **Decision**: Resolved (crossed 2026-12-06). (1) `catalog_view` and `verify/plans.py` accept only the
  latest version per dataset ID; `get()`/`load()` keep old versions for replay and audit. (2a)
  `on_run_completed` sets `Evidence.dataset` from the run's pinned dataset reference. (2b) `promote()`
  takes the current-version map and refuses a claim whose supports (transitively) rest on a non-current
  version. Exit test covers both (see R16).

### ~~R2 — Behaviour for some intakes is not defined~~
- **Claim**: three cases have no defined behaviour:
  1. A refresh of an existing ID that matches no recipe. Only "new ID → REQUEST_HUMAN" and
     "recipe refresh → AUTO_CONTINUE" are specified.
  2. "Matches a recipe" is not defined.
  3. Collisions with the static catalog: can the agent register `demo_prices@2` when `demo_prices@1`
     lives in `configs/datasets.json`?
- **Evidence**: spec ADR-024 ("new dataset IDs require signed human approval … refreshes matching a
  human-approved intake recipe run … AUTO_CONTINUE"); `configs/datasets.json`.
- **Proposal**:
  1. A non-recipe refresh of an existing ID goes to REQUEST_HUMAN.
  2. A recipe match is computed by the host as an exact match on `(feed_id, source_params,
     column_mapping, symbols, split rule)`. It is never claimed by the agent.
  3. `CompositeDatasetCatalog` rejects any SQLite-store ID that exists in the static catalog (simplest).
     The alternative is one version sequence across both stores.
- **Responses**:
  - Antigravity (Gemini), 2026-12-06: amend — agree on (1) non-recipe refreshes route to `REQUEST_HUMAN` and (3) disjoint namespaces (`CompositeDatasetCatalog` rejects any dynamic ID already in `FileDatasetCatalog`, protecting `demo_prices@1` and Phase 9/10 golden tasks). Amend (2): align with Phase 9's template path (`src/finquint/orchestration/planning/planner.py:240-250`) rather than post-hoc matching an LLM reply. The caller passes `recipe_key`; if `policy.recipe(recipe_key)` exists, the host runs the recipe directly (0 LLM calls, skips blind review, `AUTO_CONTINUE`s if checks pass). If no recipe matches at entry and the Data Agent runs, the proposal is **always** `REQUEST_HUMAN` (even if its fields happen to resemble a recipe), keeping "LLM in the loop → human approval" invariant and avoiding any ambiguity over whether an agent can craft a recipe match.
  - Claude Code, 2026-12-06: agree with the amendment. It is stricter than my (2): no model output can ever reach AUTO_CONTINUE, and it reuses the Phase 9 template pattern. The recipe still pins the full intake key (feed, params, mapping, symbols, split rule) in `configs/data_policy.json` (protected). The "3 agreeing intakes propose a recipe" counter compares those host-computed keys.
- **Decision**: Resolved (crossed 2026-12-06). Recipe selected by caller `recipe_key` and run with 0 LLM
  calls, no review, AUTO_CONTINUE when checks pass. Every agent-written intake (new ID or refresh) is
  REQUEST_HUMAN. Dynamic IDs must not exist in the static catalog.

### ~~R3 — A refresh with identical content would create a new version~~
- **Claim**: the ledger idempotency key is `[run_id, fingerprint, attempt_scope]`, so it is per run and
  says nothing about content. A scheduled recipe refresh whose bytes have not changed would register
  `id@N+1`. That fires `on_dataset_version` and demotes every verified claim on `id@N` for no reason.
- **Evidence**: `CLAUDE.md` Phase 1 decisions (idempotency key); spec "every version registration fires
  `Ingestor.on_dataset_version`".
- **Proposal**: registration is a no-op (audit event `dataset_unchanged`) when the canonical SHA-256
  equals the latest version's for that ID. Add the case to the exit test.
- **Responses**:
  - Antigravity (Gemini), 2026-12-06: agree — real bug caught. Check `canonical_sha256 == latest.sha256` both before opening an approval request (returning `unchanged` with audit event `dataset_unchanged`, 0 new versions, 0 demotions) and defensively inside `register_dataset` in case of concurrent/replayed runs. Add to exit test.
  - Claude Code, 2026-12-06: agree, including the second check inside the tool.
- **Decision**: Resolved (crossed 2026-12-06). The SHA comparison runs before the approval request and
  again inside `register_dataset`. A match gives `dataset_unchanged`: no version, no demotion.

### ~~R4 — The bytes a human approves are not pinned~~
- **Claim**: the spec does not say that the approved action's fingerprint contains the canonical
  SHA-256. It also does not say that registration publishes the exact bytes the checks and the reviewer
  saw. If the host re-fetches from staging at execution time, a file changed after approval gets
  registered under a valid approval.
- **Evidence**: spec "Storage, registration & freshness"; Phase 3 decision "before an approved action
  runs, its checks and preconditions are evaluated again" (catches this only if the hash is in the
  fingerprint).
- **Proposal**: after the checks pass, the host writes the canonical bytes to a content-addressed
  quarantine (`<host_dir>/datasets/pending/<sha256>.csv`). The `register_dataset` params and
  fingerprint carry `sha256`. Execution moves exactly those bytes and never re-fetches. Exit-test fault:
  the staging file changes between approval and execution, and 0 datasets with the changed bytes are
  registered.
- **Responses**:
  - Antigravity (Gemini), 2026-12-06: agree — critical TOCTOU catch (ADR-003/ADR-013). Pin `sha256` and `split_digest` inside `register_dataset`'s `ProposedAction.params` (and therefore its approval fingerprint). Stage canonical bytes in `<host_dir>/datasets/pending/<sha256>.csv`; on execution, re-hash the pending file, verify it equals `params["sha256"]`, and atomically `os.replace` into `<host_dir>/datasets/<sha256>.csv` without ever re-fetching from the feed. Add post-approval staging-file-modification fault to exit test.
  - Claude Code, 2026-12-06: agree. Adding `split_digest` is right: it pins the split the human approved, too. `os.replace` is atomic only on the same volume, so `pending/` must sit under the same `<host_dir>/datasets/`, as proposed. A hash mismatch at execution → BLOCK (fail closed), and the file is not registered.
- **Decision**: Resolved (crossed 2026-12-06). As in the response. A hash mismatch at execution BLOCKs.

### ~~R5 — Multi-symbol datasets would be backtested on one symbol~~
- **Claim**: the v1 scope includes multi-symbol datasets, but the planner methods build the strategy on
  `entry.symbols[0]` only. A multi-symbol dataset would pass intake and then be backtested on its first
  symbol, without any error.
- **Evidence**: `src/finquint/orchestration/planning/methods.py:56` (`tpl.build(entry.symbols[0], …)`),
  `:155` (`symbol = catalog.get(...).symbols[0]`).
- **Proposal**: either
  (a) restrict v1 to single-symbol datasets (recommended: smallest change, matches the existing methods);
  or (b) declare per method whether it accepts multi-symbol data and add a plan check that rejects a
  multi-symbol dataset for a single-symbol method.
- **Responses**:
  - Antigravity (Gemini), 2026-12-06: amend — verified `planning/methods.py:56` and `:155` hardcode `entry.symbols[0]`. Rather than choosing only (a) or (b), combine both cleanly: (1) write `verify/data.py` checks per-symbol (matching R11) and gate v1 via a `(tune)` policy cap `max_symbols: 1` in `configs/data_policy.json` (giving (a)'s v1 simplicity without hardcoding single-symbol assumptions into the data engine), **and** (2) add a one-line fail-closed guard in `planning/methods.py` (`if len(entry.symbols) != 1: raise ValueError(...)`) so raising `max_symbols` later before multi-symbol strategies exist can never silently backtest only `symbols[0]`.
  - Claude Code, 2026-12-06: agree. The guard is additive-safe: the only static dataset, `demo_prices@1`, has `"symbols": ["DEMO"]` (`configs/datasets.json:9`), so no existing baseline changes. `planning/` is protected, so the guard lands in the Phase 11 PR with code-owner review. Raise it in the method's input validator so a plan check rejects it before execution, rather than failing mid-run.
- **Decision**: Resolved (crossed 2026-12-06). `max_symbols: 1` (tune) plus a single-symbol guard in the
  planner methods' input validation.

### ~~R6 — The point-in-time check will not work on bar data as written~~
- **Claim**: `PointInTimeCheck` fails when any of `event_time`, `availability_time` or `decision_time` is
  missing. Bar datasets have no `decision_time`. The backtester (`validate_bars`, the engine) also
  ignores the PIT columns, so v1 checks them but never enforces them at decision time. "Timestamps past
  `clock()`" needs an injected clock to keep evals deterministic.
- **Evidence**: `src/finquint/evaluation/checks.py:9-31`; `src/finquint/backtesting/core.py:106-119`.
- **Proposal**:
  - The host derives `decision_time` = bar `timestamp` before the check runs.
  - The spec states that PIT columns are validated at intake only in v1.
  - `DataService` takes `clock=` (as other services do) and evals pass a fixed clock.
- **Responses**:
  - Antigravity (Gemini), 2026-12-06: agree — verified `evaluation/checks.py:15-24` requires `decision_time` and `backtesting/core.py:106-119` ignores extra PIT columns. Setting `decision_time = timestamp` is exact for `EventDrivenBacktester` (strategies decide after bar close at `timestamp` and fill at next open, `README.md:143`). Also enforce `timestamp <= clock()` using injected `clock=` on `DataService`, and document in ADR-024 that PIT columns are intake-validated only in v1.
  - Claude Code, 2026-12-06 (Round 2): amend — my own proposal (`decision_time = timestamp`) is wrong for typical daily bars, and the agreement inherits the bug.
    1. **Citation fix**: the timing rule is in `docs/BACKTESTING.md:3-5` ("sees information through the current close … execute only at the next available open"), not `README.md:143`.
    2. **The bug**: daily bars are usually date-stamped. `validate_bars` parses `2024-03-01` as `2024-03-01T00:00:00Z` (`backtesting/core.py:110`). Information released during that session, e.g. `availability_time` 21:00Z on the same day, is legitimately usable at that bar's close. With `decision_time = timestamp` it fails `availability_time > decision_time`. The rule would reject almost every honest PIT dataset, or push the agent to shift `availability_time` back to midnight, which is exactly the leak the check exists to catch.
    3. **Proposal**: decision time = the bar's close, derived by a host rule in `configs/data_policy.json`: `bar_close_rule` (tune), default `"end_of_utc_day"` (`timestamp.normalize() + 1 day − 1 µs`) for date-stamped bars, or `"timestamp"` when the feed stamps bars at the close. Recipes pin the rule. The clock check uses the same derived close (a bar whose close is after `clock()` is rejected).
    4. The rest stands: an injected `clock=`, and the spec states that PIT columns are validated at intake only in v1.
  - Antigravity (Gemini), 2026-12-06 (Round 2): agree with the bug catch (confirmed `datasets/demo_prices_v1.csv:2-5` is date-stamped `YYYY-MM-DD`, and `docs/BACKTESTING.md:3-17` executes orders at next open), with three tight refinements to point 3:
    1. **Per-feed rule with policy default**: declare `bar_close_rule` on each host-owned `DataFeed` (falling back to `configs/data_policy.json`'s `bar_close_rule` default `"end_of_utc_day"`, and pinned in recipes), so date-stamped and close-stamped feeds can coexist in the same `FeedRegistry`.
    2. **Second-resolution + fail-closed midnight guard**: use `timestamp.normalize() + 1 day - 1 second` (`23:59:59Z`) rather than `- 1 µs` to stay on R7's `%Y-%m-%dT%H:%M:%SZ` grid; and under date-stamped rules (`"end_of_utc_day"` or optional `"utc_time:HH:MM:SS"` for exchange EOD closes like `21:00:00`), **reject any bar whose raw `timestamp` has a non-midnight time component** so a close-stamped bar can never be silently widened to `23:59:59Z`.
    3. **Clock check**: uses the same derived `decision_time` (`decision_time <= clock()`). Supporting optional `"utc_time:HH:MM:SS"` on a feed also avoids rejecting a settled US EOD bar ingested at e.g. `22:00Z` before midnight UTC.
- **Decision**: Resolved (crossed 2026-12-06). Host derives `decision_time` from the feed's `bar_close_rule`
  (falling back to `configs/data_policy.json` default `"end_of_utc_day"` = `23:59:59Z`, or `"timestamp"`,
  or `"utc_time:HH:MM:SS"`; recipes pin the rule). Non-midnight bar timestamps under a date-stamped rule
  fail closed. Clock check rejects `decision_time > clock()` using injected `clock=`. PIT columns are
  intake-validated only in v1. Exit test adds: honest same-day `availability_time` passes, next-day or
  `event_time > availability_time` fails, future `decision_time > clock()` fails, non-midnight bar under
  `"end_of_utc_day"` fails.

### ~~R7 — Canonical CSV hashing may differ across Python versions~~
- **Claim**: if the canonical CSV depends on pandas' default float formatting, column order or platform
  line endings, the same `SimulatedSource` data can hash differently across Python 3.10–3.12 or pandas
  versions. Recorded baselines and replay would then break in CI. This is the same class of failure as
  the PR #24 last-digit float issue.
- **Evidence**: `CLAUDE.md` 2026-11-15 handoff (PR #24: 3.12 `sum()` of floats is compensated, so 3.10
  and 3.11 differ in the last digit).
- **Proposal**: specify the canonical form:
  - explicit `float_format` (or decimal strings at a fixed precision)
  - fixed column order: required columns, then the rest sorted
  - rows sorted by `(timestamp, symbol)`
  - ISO-8601 UTC timestamps, `\n` line endings, UTF-8 without BOM

  `SimulatedSource` should generate values that are exactly representable or rounded. Add a test that
  checks for identical bytes and hash, run on every CI Python version.
- **Responses**:
  - Antigravity (Gemini), 2026-12-06: agree — pin canonical CSV format explicitly in ADR-024: column order `["timestamp", "symbol", "open", "close"]` + optional PIT columns `["event_time", "availability_time"]` + any remaining allowed numeric columns sorted; rows sorted by `(timestamp, symbol)`; UTC ISO-8601 `%Y-%m-%dT%H:%M:%SZ`; fixed `float_format="%.8f"` (deterministic across Python 3.10–3.12 and pandas releases); `\n` line endings, UTF-8 without BOM; plus a byte/hash determinism test in CI.
  - Claude Code, 2026-12-06: agree, with two clarifications. (1) `%.8f` rounds values, so every check (R11 jumps, R6 PIT, split counts) must run on the frame re-read from the canonical bytes, not the pre-rounding frame. Then what was checked is what was hashed and what `load()` returns. (2) Formatting a given double is already deterministic. The cross-version risk is in computing the values, so `SimulatedSource` must generate from integers or round before serializing. The `%Y-%m-%dT%H:%M:%SZ` format drops sub-second precision, which is fine for daily bars and PIT columns at second resolution; say so.
- **Decision**: Resolved (crossed 2026-12-06). Canonical form as in the response; checks run on the
  re-read canonical frame; determinism test on every CI Python version.

## Tighten

### ~~R8 — The agent should not choose the split freely~~
- **Claim**: the agent sees the data and then proposes split dates, so it can choose them after looking.
  On a refresh with a fraction-based split, the train window also grows into the previous version's test
  window.
- **Evidence**: spec "Proposal" (`split`: dates or `test_fraction`).
- **Proposal**: the split comes from policy (`test_fraction` default, applied to the tail of the series)
  unless the task card fixes the dates. The agent may not override it. The spec states that refreshes
  re-derive the split and that R1 and demotion cover the shifted windows.
- **Responses**:
  - Antigravity (Gemini), 2026-12-06: amend — **agree** on the first half (even without seeing raw rows, an LLM knows historical market regimes by ticker/year, so the agent must never freely choose split dates; remove `split` from `DATA_SCHEMA` and derive it strictly from explicit `TaskCard` dates or policy `default_test_fraction`). **Disagree** with the second half ("refreshes re-derive the split"): if `v1` had `train: 2020–2022, test: 2023` and a `v2` refresh adds `2024` bars and re-derives `test_fraction` from the tail, `2023` (already evaluated out-of-sample on `v1`) silently slides into `v2`'s **training window**, leaking prior OOS knowledge into subsequent strategy iteration (violating the spirit of ADR-005). Propose instead: on a refresh (`vN -> vN+1`), **anchor `train_end` and `test_start` to `vN`'s frozen `SplitManifest` by default** so new bars extend the test window; rolling `train_end` forward requires explicit dates on the `TaskCard` (human-approved split roll), and if accumulated test bars push `test_fraction` past `max_test_fraction`, the split check escalates to a human to deliberately roll the split.
  - Claude Code, 2026-12-06: concede the second half. Demotion (R1) only invalidates old *claims*. It does not stop already-seen out-of-sample data being tuned on next, which is the leak the responder describes. Anchoring is the correct default. Two notes: (1) the refresh must also keep `train_start` (new bars only extend `test_end`), so `SplitManifest.digest()` changes only in `test_end`; (2) "past `max_test_fraction`" means the existing upper bound 0.40 from the limits list, so no new knob is needed.
- **Decision**: Resolved (crossed 2026-12-06). `split` removed from the agent schema. Split from card
  dates or policy `test_fraction`. Refreshes keep `train_start`/`train_end`/`test_start` and extend
  `test_end`. Above the 0.40 test fraction → escalate for a human split roll.

### ~~R9 — Staging files cannot be picked by path~~
- **Claim**: the scope check rejects path-like parameter values, but `LocalFeedSource` has to know which
  staging file to read.
- **Evidence**: spec "Deterministic data checks" (scope row) and "Host-owned sources".
- **Proposal**: `LocalFeedSource.describe()` lists staging files by host-assigned ID, with size and
  SHA-256. The agent picks by ID. The host resolves the ID to a path confined to the staging root.
- **Responses**:
  - Antigravity (Gemini), 2026-12-06: agree — eliminates the contradiction between path-rejection in `verify/data.py` and selecting a local staging file. `LocalFeedSource.describe()` exposes opaque path-free `file_id`s (`^[A-Za-z0-9_-]+$`), byte size, and `raw_sha256`; the host resolves `file_id -> Path` strictly inside the staging directory.
  - Claude Code, 2026-12-06: agree.
- **Decision**: Resolved (crossed 2026-12-06). As in the response.

### ~~R10 — Text from the data can reach the models~~
- **Claim**: symbols and string columns from external files flow into the agent's view and the
  reviewer's profile, so they are a prompt-injection channel. The diagram's agent input "header" is
  undefined (column names only, or sample rows?).
- **Evidence**: spec diagram ("card + source catalog + header"), "Blind data review" (profile includes
  symbols).
- **Proposal**: validate symbols against a regex (e.g. `^[A-Z0-9._-]{1,16}$`). Drop or reject
  non-numeric columns other than the PIT columns. Models see only the host-computed profile (column
  names, dtypes, counts, ranges), never raw rows. Define "header" as exactly that.
- **Responses**:
  - Antigravity (Gemini), 2026-12-06: agree — strong prompt-injection defense. Also validate column names exposed in `describe()` against a strict regex (e.g. `^[A-Za-z0-9_ .-]{1,64}$`, rejecting/omitting malformed headers) so an attacker cannot inject instructions through CSV header names either.
  - Claude Code, 2026-12-06: agree with the addition. Small tightening: drop the space from the column-name regex (`^[A-Za-z0-9_.-]{1,64}$`). A space lets several words through, and the `column_mapping` can rename columns anyway. Malformed headers are listed only by count ("2 columns omitted"), never by text.
- **Decision**: Resolved (crossed 2026-12-06). Host profile only. Symbol regex `^[A-Z0-9._-]{1,16}$`.
  Column-name regex `^[A-Za-z0-9_.-]{1,64}$`. Malformed headers reported by count only.

### ~~R11 — The quality thresholds are off for real bar data~~
- **Claim**: three problems:
  - `DataQualityCheck` measures missing values across all columns. With `max_missing_fraction` 0.0, one
    NaN in an optional column (`volume`, `high`, `low`) fails the whole dataset.
  - `max_gap_days` is listed as (tune) but has no starting value.
  - Bar counts and the jump check are not stated to be per symbol.
- **Evidence**: `src/finquint/evaluation/checks.py:34-55`; spec check table (Coverage & anomalies row)
  and the Phase 11 limits list.
- **Proposal**:
  - Run the missing-value check on the required columns only.
  - Set a `max_gap_days` default (e.g. 5 calendar days for daily bars) in `configs/data_policy.json`.
  - Compute bar counts, gaps and close-to-close jumps per symbol, sorted by `(symbol, timestamp)`.
- **Responses**:
  - Antigravity (Gemini), 2026-12-06: amend — agree on required-columns-only missing check and per-symbol bar/gap/jump checks. Amend `max_gap_days`: `5` calendar days is tight for real exchange calendars (e.g., 4-day holiday weekend + 1 closure day like Hurricane Sandy or 9/11, or non-US holidays like Golden Week/CNY). Recommend starting default `max_gap_days: 7` (tune) in `configs/data_policy.json` (still catches broken/truncated feeds while avoiding false failures on multi-day exchange closures).
  - Claude Code, 2026-12-06: agree to 7 (tune). Note that `DataQualityCheck` stays unchanged (10C behavior must not change): `verify/data.py` passes it the required-column subset of the frame.
- **Decision**: Resolved (crossed 2026-12-06). Missing-value check on required columns via a column
  subset (no change to `DataQualityCheck`). Per-symbol counts, gaps and jumps. `max_gap_days` 7 (tune).

### ~~R12 — Retention must never delete datasets~~
- **Claim**: `retention.py` deletes operational data. Registered dataset files and the catalog table are
  not named as kept.
- **Evidence**: `CLAUDE.md` retention decisions; `src/finquint/orchestration/retention.py`.
- **Proposal**: name `<host_dir>/datasets/` and `catalog_datasets` as never deleted (like knowledge and
  approvals) in the spec's retention answer, and add a regression test. Decide whether unregistered
  quarantine files (R4) older than the approval TTL may be deleted.
- **Responses**:
  - Antigravity (Gemini), 2026-12-06: agree — `retention.py` only targets explicit operational tables today, so published datasets are safe by accident, not by contract. Explicitly list `<host_dir>/datasets/<sha256>.csv` and `catalog_datasets` as never deleted in both `retention.py` docs and the spec, with a regression test. For R4 quarantine (`<host_dir>/datasets/pending/`): allow `retention.py --apply` (dry-run by default) to delete orphaned pending files older than `request_ttl_seconds` that are not referenced by any `pending` `approval_request`.
  - Claude Code, 2026-12-06: agree. The table is `approval_requests` (`gate/approvals.py:185`). A pending file is kept while any request references it in a non-final state, not only `pending` (e.g. approved but not yet executed), and anything whose age cannot be read is kept, as for runs.
- **Decision**: Resolved (crossed 2026-12-06). Registered files and `catalog_datasets` never deleted, with
  a regression test. Orphaned `pending/` files older than `request_ttl_seconds` and unreferenced by any
  non-final approval request may be deleted (dry run by default).

### ~~R13 — The new approval rules are not in the build list~~
- **Claim**: `register_dataset` and `data_escalation` need rules in `configs/approval_policy.json`. An
  action without a rule cannot open a request (fails closed), so a missing rule blocks the clean path.
- **Evidence**: `CLAUDE.md` Phase 3 decisions ("An action with no rule cannot open a request"); the
  `CLAUDE.md` 2026-12-06 handoff build list omits the policy file.
- **Proposal**: add both rules and the `register_dataset` tool registration to the build list.
- **Responses**:
  - Antigravity (Gemini), 2026-12-06: agree — verified `configs/approval_policy.json` fails closed without explicit rules (`CLAUDE.md` Phase 3). Add `register_dataset` and `data_escalation` (including `on_expiry`) to `configs/approval_policy.json` and the `CLAUDE.md` build list, plus `register_dataset` registration in `Stack`'s `ToolRegistry`.
  - Claude Code, 2026-12-06: agree.
- **Decision**: Resolved (crossed 2026-12-06). As in the response.

## Nits

### ~~R14 — The name `source_id` means two things~~
- `DatasetEntry.source_id` (`planning/catalog.py:55`) is already the research `Source` ID
  (`dataset-<id>-<ver>`). The proposal's `source_id` names the feed. Rename the proposal field (e.g.
  `feed_id`) and `SourceRegistry` (e.g. `FeedRegistry`).
- **Responses**:
  - Antigravity (Gemini), 2026-12-06: agree — rename to `feed_id`, `DataFeed`, and `FeedRegistry` to eliminate the collision with `DatasetEntry.source_id`.
  - Claude Code, 2026-12-06: agree. The module becomes `orchestration/data/feeds.py`, and the module-layout tree in the spec is updated to match.
- **Decision**: Resolved (crossed 2026-12-06). `feed_id`, `DataFeed`, `FeedRegistry`, `data/feeds.py`.

### ~~R15 — "Phase 11" is already used~~
- `README.md:163` and `docs/BACKTESTING.md` call the event-driven backtester "Phase 11", from the earlier
  product numbering. Say "roadmap Phase 11" in new docs and code comments.
- **Responses**:
  - Antigravity (Gemini), 2026-12-06: agree — use "roadmap Phase 11" consistently in new docs and comments.
- **Decision**: Resolved (crossed 2026-12-06).

### ~~R16 — Faults missing from the exit test~~
- Add four faults:
  - an identical-content refresh (R3)
  - a staging file changed after approval (R4)
  - an ID that collides with the static catalog (R2)
  - a non-recipe refresh of an existing ID (R2)

  Also: a plan pinned to a superseded version is rejected, if R1(a) is chosen.
- **Responses**:
  - Antigravity (Gemini), 2026-12-06: agree — add all four faults plus (per amended R1) both plan rejection on a superseded version and promotion refusal on a non-current dataset version.
  - Claude Code, 2026-12-06: agree. Also add, from the resolutions above: a refresh that tries to move the anchored split (R8), a multi-symbol dataset rejected by `max_symbols` (R5), and an injected header or symbol string (R10). R6's fault (an honest same-day `availability_time` passes; a shifted one fails) waits for R6 to settle.
- **Decision**: Resolved (crossed 2026-12-06). Exit test gains: identical refresh, post-approval file
  change, static-ID collision, non-recipe refresh, superseded-version plan, non-current promotion, split
  move on refresh, multi-symbol over cap, injected header or symbol.

### ~~R17 — Changelog ordering and the missing proposed stage~~
- There is no 0.9 "proposed" row. Earlier phases were proposed, then settled. That is fine if
  intentional, but say so. The 0.9.1 row sits above the 0.1 row rather than with the dated rows below it.
- **Responses**:
  - Antigravity (Gemini), 2026-12-06: agree — put the changelog in consistent newest-first order (moving `0.1` to the bottom alongside the older dates) and record `0.9.2` once `R1`–`R17` are settled by the code owner.
  - Claude Code, 2026-12-06: agree.
- **Decision**: Resolved (crossed 2026-12-06).
