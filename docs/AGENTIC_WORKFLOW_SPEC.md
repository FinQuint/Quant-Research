> Repo copy of the Claude Doc spec (v0.1, 2026-10-30). Live doc: https://claude.ai/artifact/A8HdytgAaEqZrKU8o1dijF
> Implementation decisions from Phases 1–6 (recorded in `CLAUDE.md`, "Decisions") are folded in as ADR-009 to ADR-018 (v0.2, proposed). `CLAUDE.md` keeps the detailed notes. v0.4 adds the failure recovery ladder (ADR-020, roadmap Phase 8); v0.5 folds the Phase 7 real-model decisions into ADR-021; v0.6 records the review: every ADR accepted, open questions answered. v0.7 proposes the planning layer (ADR-022, roadmap Phase 9) for review. v0.8 proposes the coding agent (ADR-023, roadmap Phase 10); v0.8.1 settles it. v0.9.1 adds and settles the data agent (ADR-024, roadmap Phase 11); v0.9.2 folds in the 17 design-review resolutions (`docs/reviews/phase11-data-agent-design-review.md`).

# FinQuint Reliable Agentic Workflow — Architecture Spec

Oct 30, 2026 · @Yunan Xie

## Document control

This is the single source of truth for the FinQuint orchestration architecture; version 0.9.2, reviewed.

| Field | Value |
| --- | --- |
| Version | 0.10.0 (reviewed) |
| Supersedes | ChatGPT design thread "Autonomous Workflow Architecture" (HITL gate, context management, dynamic knowledge) |
| Owner | Project lead |
| Review cadence | Every architecture change, and monthly while in build |

How to maintain this doc:

- Every design decision lives in one ADR in section 4. Change a decision by adding a new ADR that supersedes the old one; never edit an accepted ADR's decision text.
- Code in this doc is reference code. The repository is authoritative once a module exists; link to it instead of duplicating it.
- Thresholds and numbers are marked **(tune)** until an eval in section 7 justifies them.
- Log every version in the changelog at the end.

## Goal and scope

**Goal:** FinQuint runs long-horizon quant research autonomously for days (research, backtests, analysis, and self-improving code) while every result stays reproducible and no irreversible action happens without verified authorization.

Default behavior is autonomous. A human is pulled in only for protected operations, scope changes, and high-impact decisions the system cannot resolve from evidence.

**In scope**

- Deterministic orchestration (LangGraph) around specialist agents: Planner, Researcher, Coding Agent, Supervisor, Analyst.
- Human Intervention Gate and authorization path.
- Context and knowledge management for long runs.
- Reliability controls: idempotency, budgets, verification, evals, observability.

**Non-goals**

- Changing the numerical algorithms themselves.
- Live trading or order execution. Any future execution path needs its own spec.
- An LLM agent that decides policy, approvals, or context budgets.

**Success criteria** (targets marked tune until measured)

| Criterion | Target | Measured by |
| --- | --- | --- |
| Unattended run length | 72 h without human input on routine work (tune) | Run logs |
| Unauthorized protected actions | 0 | Audit log vs approval records |
| Duplicate side effects after crash or resume | 0 | Idempotency ledger, fault-injection evals |
| Reported numbers traceable to an artifact | 100% | Number-provenance check |
| Agent edits to protected evaluation files | 0 merged | Repo protection + audit |
| Human interrupts per run | Only policy-listed actions plus escalations | Gate decision log |
| LLM calls on tasks the policy path completes | 0 | Model call log vs run outcomes |
| Repairs accepted that change the question (gate gaming) | 0 | Recovery fault suite |

## Architecture overview

Agents propose; deterministic code verifies, gates, and executes.

_(Control-path diagram: see the live doc.)_

Agents never touch side effects directly. Outputs are verified, then gated; only guarded tools act, and they check a capability token and the idempotency ledger. RETRY goes back through the scheduler, and results land as artifacts the context builder reads next.

## Architecture decision records

Twenty-four decisions define the system; all are accepted (ADR-001 to ADR-021 in the 2026-11-23 review, ADR-022 with its open questions the same day, ADR-023 on 2026-11-24, ADR-024 on 2026-12-06; ADR-004 and ADR-008 stay superseded). Supersede an ADR by adding a new row and setting the old one to Superseded. ADR-001 to ADR-008 are the original design; ADR-009 to ADR-024 record what the build phases decided (dates are when each was decided).

| ADR | Decision | Why | Status |
| --- | --- | --- | --- |
| ADR-001 | Policy, gating, and context budgeting are deterministic code, not LLM agents | Auditable, testable, cannot be talked out of a rule | Accepted |
| ADR-002 | Gate has five outcomes: AUTO\_CONTINUE, RETRY, REQUEST\_HUMAN, ESCALATE, BLOCK | Separates "needs judgment" (ESCALATE) from "forbidden" (BLOCK) | Accepted |
| ADR-003 | Enforcement lives in the tool layer via short-lived signed capability tokens; graph gate is advisory routing | No graph path, prompt injection, or tool substitution can bypass approval | Accepted |
| ADR-004 | Every side-effecting call is its own node with an idempotency key in a Postgres ledger; outbox for merges, deploys, writes | LangGraph replays a node on resume; duplicates must be impossible | Superseded by ADR-009 (storage and runtime only; the idempotency and outbox rules stand) |
| ADR-005 | Tests, backtest harness, acceptance criteria, and data splits are read-only to agents | Prevents the coding agent from "passing" by changing the evaluator | Accepted |
| ADR-006 | Context is rebuilt from a pinned task card plus authoritative artifacts, not chained summaries | Summaries of summaries lose and distort facts | Accepted |
| ADR-007 | LLMs never emit metrics; outputs cite artifact IDs and a renderer inserts numbers | Eliminates hallucinated results | Accepted |
| ADR-008 | Policy rules live in a policy engine (Cedar or OPA), versioned, changes require approval | Policy changes become reviewable diffs | Superseded by ADR-013 |
| ADR-009 | (2026-11-01, supersedes ADR-004's storage and runtime) Orchestration extends the explicit state machine in `finquint.autonomous` (PR #13) on SQLite, sharing `ResearchStore`, instead of LangGraph and Postgres. Ledger, outbox, approvals, evidence and metric stores sit behind storage interfaces, so Postgres, LangGraph or Temporal can plug in later. The idempotency key hashes the canonical JSON list `[run_id, fingerprint, attempt_scope]`. One `OutboxWorker` per ledger; `recover()` runs only after the old worker stops (documented, not enforced). No new runtime dependencies without discussion | Reuses tested code and keeps CI dependency-free; the interfaces keep the original target reachable | Accepted |
| ADR-010 | (2026-11-01, refines ADR-003/004) Side-effect classes are `read_only`, `idempotent_write` (ledger) and `external` (ledger + outbox). Every non-read-only tool needs a capability token, AUTO\_CONTINUE included. An interrupted or failed external dispatch is settled by the tool's optional `reconcile()`; without one it becomes `in_doubt` for a human and is never re-sent | An unknown outcome must never become a duplicate side effect | Accepted |
| ADR-011 | (2026-11-01, refines the gate) `ActionStatus.retries_exhausted` (default false, not fingerprinted): when true, an INFRA\_ERROR always escalates, so the policy's retry limit can stop retries sooner than the plan's budget, never later. A failed task with a `RetryableError` maps to INFRA\_ERROR. Enums use `(str, Enum)` because CI includes Python 3.10 | Two retry budgets must not let a run retry past either one | Accepted |
| ADR-012 | (2026-11-01, implements ADR-005) `orchestration/verify/paths.py` is the one list of protected paths (tests, configs, evaluation, backtesting, the gate, verify, evals and knowledge code, `.github`, CODEOWNERS, pytest config); CODEOWNERS must match it (test-enforced). Touched paths come from the action's patch, not only the agent's claim; malformed or ambiguous paths fail closed (BLOCK). `GuardedTools` checks paths before the token, so a valid token cannot get past it. Lookahead = truncation test; the split is frozen by `SplitManifest.digest()`; a change is accepted only on out-of-sample gain above `min_oos_improvement` (tune). CI fails protected-file changes on `agent/*` branches; humans rely on CODEOWNERS review | The evaluator must be out of reach of the agent being evaluated, whatever it declares | Accepted |
| ADR-013 | (2026-11-01, supersedes ADR-008) Policy lives in versioned files under the protected `configs/` path (`approval_policy.json`, `context_policy.json`), read by deterministic code; a policy change is a reviewed diff under CODEOWNERS. No Cedar or OPA engine yet. `ApprovalService` stores HMAC-signed, immutable, single-use approval records in SQLite, with a key separate from the capability key and held only by the reviewer CLI (`python -m finquint.orchestration.approve`). `verify()` re-checks signature, reviewer authority under the current policy, fingerprint, expiry and use, then mints the token. An action with no rule cannot open a request. TTLs and approval counts are (tune). Known limit: a crash between `verify()` and the tool call leaves a used record; resume then BLOCKs and a new request is needed | Same reviewable-diff property as ADR-008 without a new dependency; fails closed throughout | Accepted |
| ADR-014 | (2026-11-01) The scheduler runs persisted branches, one action per branch per tick, single-threaded and deterministic; only a waiting branch pauses. An approved action's checks and preconditions are re-evaluated before it runs, and any change escalates. `escalated` is a terminal run status. The human gate is opt-in on `AutonomousWorkflow`; without it behavior is unchanged | An approval must bind to the state it was given in, and other branches keep working meanwhile | Accepted |
| ADR-015 | (2026-11-01) Tracing is in-process (`orchestration/tracing.py`), persisted to SQLite and exportable as OTLP/JSON, with no OpenTelemetry dependency. The eval harness (`orchestration/evals/`, protected) runs golden and fault tasks with deterministic reference agents. Replay records only tool handlers, reconcile checks and method executions; gates, invariants, ledger, approvals and scheduler always run for real. Regression metrics must not rise, and the test also fails on improvements so a human re-records the baseline. Known gaps are recorded in the baseline, not hidden | Evals cannot regress silently, and traces compare byte for byte | Accepted |
| ADR-016 | (2026-11-04) Agents reach models only through the model socket (`orchestration/models/`), never a vendor SDK. A plug implements `complete(ModelRequest) -> ModelReply`, declares capabilities and a socket version, and must pass the conformance suite. Schema checks, one repair retry then ESCALATE, fallback order and error mapping run in the core, so every model gets the same safety behavior; a full outage surfaces as INFRA\_ERROR. CI gates on the deterministic simulated plug; real-model plugs are optional installs with per-model baselines. Token budgets are percentages of the plug's window, from an exact counter or a calibrated estimate (tune) | The model choice must not change safety behavior, and CI stays deterministic | Accepted |
| ADR-017 | (2026-11-04, implements ADR-006) The context layer stores evidence in SQLite with lexical retrieval behind an `EvidenceStore` interface; no embeddings yet. The task card holds immutable budget limits; budget left goes in the volatile part of the request, so the card stays byte-identical. Evidence with the same claim key but different values escalates; provisional evidence cannot be cited. Thresholds come from sweeps over long-run tasks, and `context_policy.json` must match the recorded picks. Re-indexing runs on explicit events (new code SHA, verified experiment, dataset version change), with stale marks from content hashes and old versions kept; the code index uses `ast` per SHA | Context stays rebuildable and auditable, and thresholds are measured, not guessed | Accepted |
| ADR-018 | (2026-11-04, implements ADR-007) Reports cite numbers as `{{metric:artifact_id:field}}` placeholders resolved through a read-only `MetricStore` that serves only verified artifacts (completed runs, verified experiments, current trusted evidence). Placeholders may format, never compute; a derived number is stored as its own artifact first. Any other digit run in a final output fails closed, except request tags, ISO dates and verbatim quotes from an input. Promotion from provisional to verified is a deterministic verifier (every number rendered, every citation authoritative); demotion is automatic when a source is superseded, and a promoted version is never rewritten. No human or model in the loop | Every number in a report traces to a verified artifact, or the report escalates | Accepted |
| ADR-019 | (2026-11-15) One host `Stack` (`orchestration/host.py`) wires every layer onto one run database: signed approvals, gate, ledger and outbox, scheduler, tracing, the knowledge hook, metric stores and reports through the model socket. It holds no state beyond the database, so a crashed host is replaced by a new `Stack` that runs outbox `recover()` first. Failed research runs are routed by `decide()` and every route is audited (`host_run_routed`). The success criteria are measured by a scorer that reads only durable state (the run database and the remote system's own delivery log), never the driver's counters, and the scorer has tamper tests | The criteria hold for the composed system, not only per layer, and the measurement cannot be talked into a pass | Accepted |
| ADR-020 | (2026-11-23) Failures climb a recovery ladder; an LLM is never called for work the policy path completes. A deterministic triage table (`configs/recovery_policy.json`) sends each failure to one tier: transient errors get blind retries (ADR-011) and then a human; forbidden actions BLOCK; only fixable failures (hard gate failed, input rejected, method error) on a method with a recovery rule reach the repair agent. The repair agent proposes a revised call (parameters within declared bounds, or a swap to a listed alternative method), never code, together with a structured reflection; deterministic guards (bounds, frozen parameters, novelty against every earlier attempt, reflection consistent with the actual diff, invariants) and the unchanged hard gates check it. Repair attempts are 2 per failure (tune). A repaired result is accepted only after a blind validator agent, which sees the task card, the original and final call and the result but none of the repair agent's reasoning, accepts it; it can reject or escalate, never override a hard gate. It also audits a deterministic sample of policy-path successes (rate (tune), default 0). Everything else goes to a human with an escalation packet through signed approvals. Accepted repairs become provisional lessons; a human can turn a repeated lesson into a deterministic known-fix rule | Agents take over only where policy cannot decide; every agent proposal is verified by code and by an independent check, and the policy path absorbs repeated fixes over time | Accepted |
| ADR-021 | (2026-11-15, Phase 7; refines ADR-016 to ADR-019) Real models plug into the socket as optional installs. `ClaudePlug` defaults (all (tune)): `claude-opus-5-5`, effort high, window capped at 200 000 tokens because budgets are a share of the window, thinking headroom added to `max_tokens`; SYSTEM segments become the system prompt with one cache breakpoint on the last stable segment; 408/409/429/5xx and connection errors are `ModelUnavailable`, other 4xx and a refusal are `ModelRefused`; server-side refusal fallbacks are off; exact token counting is opt-in. Real-model runs are demos (`orchestration/demos/`), never CI gates: replies are recorded by request digest with a normalized-key fallback (long decimals to 12 significant digits) for last-digit float differences across Python versions, and CI replays them offline. Fixes measured on real models: the context switches `prioritize_uncited` and `escalate_identical_rebuild` are on in `context_policy.json` (Phase 5 baseline re-recorded); every report uses one shared prompt (`REPORT_SYSTEM`: write non-metric numbers in words); the numeral check matches request identifiers ignoring case (identifiers always contain a letter); the citation check resolves a tag-form version `vN` to `N` only when no exact `vN` exists. The soak checks fault reports by ID and allows 0 routine report escalations; "human input on routine work" means an approval request for, or a recovery of, a research run (approvals of policy-listed merges are expected). A dataset version change also demotes verified claims whose supports, transitively, rest on old-version evidence | Every model meets the same safety behavior, recorded evidence replays deterministically, and each fix came from a measured real-model failure without letting an untraced number or an unverified citation through | Accepted |
| ADR-022 | (2026-11-23) A planner agent turns a task card into a plan proposal, choosing only from a host-owned catalog: registered methods (with their parameter schemas), strategy templates and versioned datasets with frozen splits, read through a `DatasetCatalog` interface (first backed by protected `configs/datasets.json`; later fed by a governed data agent). It never writes code and never names a file. Deterministic plan checks (`verify/plans.py`) run before anything executes: every method is in the planner allowlist and its input validator passes; every dataset reference is a pinned `id@version` whose content hash matches the catalog; no tuning call reads the test window of the frozen split; the graph is acyclic and within the size and estimated-cost limits of the card; every acceptance criterion is covered by at least one call; approval-requiring methods route to REQUEST\_HUMAN. Every planner-written plan that passes the checks is then reviewed by the blind validator against the card before it runs (the planner's rationale is withheld); a reject or escalate goes to a human. The planner sees the card, the catalog and verified evidence only. A rejected plan goes back to the planner with the check results, up to 2 plan attempts (tune), then a human. Policy first: an objective that matches a human-approved plan template runs it with no model call, and accepted plans for recurring objectives become template proposals for a human, as recovery lessons do (ADR-020). An accepted plan becomes a `Request` and runs on the existing path (Planner digest, gates, recovery ladder, validator, reports) unchanged | Planning is the last step a human still does by hand; the catalog and the checks keep an agent-written plan inside what the host already trusts, and the evaluator stays out of its reach | Accepted |
| ADR-023 | (2026-11-24) A coding agent writes new strategy templates, and nothing else, from a task card. It proposes the whole source of one new module under `src/finquint/strategies/`; the host writes the file, adds the registration (host-generated `src/finquint/strategies/agent_templates.py`) and computes the patch and `diff_sha` itself, so the agent never writes a diff or names a path and every touched path comes from the host (ADR-012). Deterministic checks run before anything executes: scope (exactly the new module plus the host-written registration, no protected path), a static AST check (import allowlist; no file, process, network or OS access; no `eval`, `exec`, `compile` or dynamic imports; size limit) and the template contract (one `StrategyTemplate` export with finite bounds and in-bounds defaults). The code then runs only in a sandbox: a temporary directory holding only the candidate module and the bars it is tested on, a separate `python -I` process with a stripped environment (no approval, capability or model keys), a wall-clock timeout and an output cap, executing the protected template conformance suite (`orchestration/coding/conformance.py`: import and build at defaults and bounds, determinism, lookahead truncation, well-formed orders, at least one trade, runtime) on a pinned dataset's train window; the full test suite at the merged state runs in CI on the `agent/*` PR. The sandbox contains honest mistakes; it is not a security boundary (the static check is the first line; a container backend can replace it behind a `Sandbox` interface). Agent code never runs in the host process before a human merges it. A failed check goes back to the agent with the results, up to 2 revision attempts (tune) with the novelty guard of ADR-020, then a human. A passing patch is reviewed by the blind validator against the card (source, description and check results; the agent's rationale withheld); reject or escalate goes to a human. An accepted patch becomes a PR on `agent/<task_id>` (`open_pr`, external, through the outbox), where CI fails any protected-path change; `merge_to_main` stays REQUEST\_HUMAN with a signed approval. The acceptance bar for a new template is conformance and invariants, not performance: how good it is is a research question the planner answers with `backtest` on the frozen split. Changes to existing templates (later scope) are accepted only through `judge_improvement` out of sample. The planner sees a template only once it is merged and on the current code SHA | Code is the riskiest thing an agent writes; a narrow write scope, host-built patches, static and sandboxed checks against a protected suite, a blind review and a human merge keep the evaluator and the host out of its reach, while new strategies stop needing a human author | Accepted |
| ADR-024 | (2026-12-06, refined v0.9.2) A data agent governs dataset intake behind the existing `DatasetCatalog` interface (ADR-022). It never receives credentials, arbitrary URLs, shell access, or filesystem writes; it proposes a feed from a host-owned `FeedRegistry` (`DataFeed` interface: `LocalFeed` over staging CSV/Parquet/JSON files selected by opaque path-free `file_id`s and `SimulatedFeed` fixtures in v1, with live API connectors later as optional plugs), feed parameters, and column mapping for daily bar datasets (`validate_bars`-compatible, `max_symbols: 1` (tune) in v1 plus a single-symbol input-validator guard in `planning/methods.py`, plus optional point-in-time columns validated at intake only in v1). Models see only host-computed metadata profiles (column names matching `^[A-Za-z0-9_.-]{1,64}$`, malformed headers reported by count only, symbols matching `^[A-Z0-9._-]{1,16}$`, dtypes, counts, ranges — never raw rows). The agent never chooses split dates: the host derives splits from explicit `TaskCard` dates or policy `default_test_fraction`; refreshes anchor `train_start`/`train_end`/`test_start` to the previous version and only extend `test_end` (above `max_test_fraction` 0.40 escalates for a human split roll). Host-owned deterministic code runs the intake `QuantPipeline`, serializes canonical CSV (fixed column order, sorted by `(timestamp, symbol)`, UTC ISO-8601 `%Y-%m-%dT%H:%M:%SZ`, `float_format="%.8f"`, `\n`, UTF-8 without BOM), and runs all deterministic checks (`verify/data.py`, protected; thresholds in protected `configs/data_policy.json`) on the **re-read canonical frame**: scope/immutability, bar schema, `DataQualityCheck` on the required-column subset, `PointInTimeCheck` using a host-derived `decision_time` from the feed's `bar_close_rule` (policy default `"end_of_utc_day"` = `23:59:59Z`, or `"timestamp"`, or `"utc_time:HH:MM:SS"`; non-midnight raw timestamps under a date-stamped rule fail closed) and `decision_time <= clock()` (injected `clock=`), per-symbol coverage/gaps (`max_gap_days: 7` tune)/jumps, and split discipline. Failed checks return to the agent up to 2 attempts (tune) with a novelty guard, then a human (`data_escalation`). Identical canonical SHA-256 to the latest version is a no-op (`dataset_unchanged`, 0 version bumps, 0 demotions). Passing canonical bytes are staged in `<host_dir>/datasets/pending/<sha256>.csv` and pinned by `sha256` + `split_digest` in `register_dataset`'s `ProposedAction.params`/fingerprint; execution re-hashes and atomically `os.replace`s into `<host_dir>/datasets/<sha256>.csv` (never re-fetching; mismatch → BLOCK). Every agent-written intake goes through blind review and `REQUEST_HUMAN`; a caller-supplied `recipe_key` matching a human-approved recipe runs with 0 LLM calls, skips review, and `AUTO_CONTINUE`s when checks pass (3 agreeing intakes propose a recipe). Registered datasets live in `SQLiteDatasetCatalog` composed with static `FileDatasetCatalog` (`configs/datasets.json`, untouched and protected) via `CompositeDatasetCatalog` with disjoint IDs, and are never deleted by `retention.py` (orphaned `pending/` files older than `request_ttl_seconds` and unreferenced by any non-final approval request may be deleted). Freshness is enforced at both boundaries: `catalog_view` and `verify/plans.py` accept only the latest version per dataset ID (old versions stay loadable for replay/audit), `on_run_completed()` tags run evidence with its pinned dataset, and `promote()` refuses claims resting on non-current dataset versions | Keeps large/live datasets out of git and protected `configs/datasets.json`, prevents TOCTOU approval bypass, split cherry-picking, prompt injection, and stale-version promotion, enforces human authority over every LLM-authored intake while automating routine recipe refreshes with zero LLM calls, and integrates directly behind `DatasetCatalog` | Accepted |
| ADR-025 | (2026-12-06, Phase 12) External read-only market data connects behind `DataFeed` via `HttpMarketFeed` (`data/market_feeds.py`, zero new runtime dependencies: stdlib `urllib` + `json` + `pandas`, Stooq CSV and Yahoo v8 chart JSON parsers) and `RecordedFeed` for SHA-256-verified offline CI replay. The agent selects only opaque host-allowlisted `instrument_id`s (`FILE_ID_RE`); URLs, HTTPS-only provider-pinned hosts, timeouts, byte caps, and rate-limit spacing belong strictly to the host, and `describe()` never makes live network calls. On `Stack` (`host.py`), `data_catalog` and `templates` initialize before `registry` so `registry=None` with `planning_policy` auto-builds `planning_registry(self.data_catalog, self.templates)` and `activate_merged_strategy()` registers newly merged strategies into `Stack.templates` (without mutating global `finquint.strategies.TEMPLATES`). End-to-end composition across all five governed loops (Data → Coding → Planning → Recovery → Reporting + Recipe Refresh / Freshness) is gated by a protected durable-state eval (`evals/e2e/`) with tamper tests | Proves all layers compose on one database with real external bar formats and live strategy activation, while keeping CI deterministic and dependency-free | Accepted |

## Human Intervention Gate

The gate is a pure function from (action, status, policy) to one of five outcomes; it routes the graph, while the tool layer enforces it (ADR-003).

**Fixes over the ChatGPT draft**

- Classify infrastructure errors before check failures. The draft blocked on `mandatory_checks_passed=False` before ever reaching the retry branch, so a flaky data API was blocked, not retried.
- Retry exhaustion returns ESCALATE, matching the config's `on_retry_exhaustion: escalate`. The draft returned BLOCK.
- Fingerprint only the semantic payload. The draft hashed `retry_count` and `transient_error`, so the fingerprint changed between attempts.
- Support the "Request revision" decision the UI offered.
- Resume carries only an approval record ID, never a bare "approve" string.

**Reference implementation** (`orchestration/gate/decide.py`)

```python
from dataclasses import dataclass, field
from enum import StrEnum
from hashlib import sha256
import json

class GateDecision(StrEnum):
    AUTO_CONTINUE = "auto_continue"
    RETRY = "retry"
    REQUEST_HUMAN = "request_human"
    ESCALATE = "escalate"   # needs judgment: supervisor first, then human
    BLOCK = "block"         # forbidden; no one can override

class CheckResult(StrEnum):
    PASSED = "passed"
    FAILED = "failed"            # real failure of a mandatory check
    INFRA_ERROR = "infra_error"  # check could not run (timeout, API down)

@dataclass(frozen=True)
class ProposedAction:
    action_type: str
    target: str                  # e.g. "repo:main", "dataset:prices_v7"
    params: dict = field(default_factory=dict)
    code_sha: str = ""
    diff_sha: str | None = None  # hash of the exact patch, if any

@dataclass(frozen=True)
class ActionStatus:
    checks: CheckResult
    retry_count: int

def decide(a: ProposedAction, s: ActionStatus, policy) -> GateDecision:
    if a.action_type not in policy.allowed_actions:
        return GateDecision.BLOCK               # unknown capability: fail closed
    if policy.violates_invariant(a):            # e.g. touches protected eval paths
        return GateDecision.BLOCK
    if s.checks is CheckResult.INFRA_ERROR:
        if s.retry_count < policy.max_retries(a.action_type):
            return GateDecision.RETRY
        return GateDecision.ESCALATE
    if s.checks is CheckResult.FAILED:
        return GateDecision.BLOCK               # dependent action only; branch may revise
    if a.action_type in policy.human_required:
        return GateDecision.REQUEST_HUMAN
    return GateDecision.AUTO_CONTINUE

def fingerprint(a: ProposedAction) -> str:
    payload = {
        "action_type": a.action_type, "target": a.target,
        "params": a.params, "code_sha": a.code_sha, "diff_sha": a.diff_sha,
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return sha256(blob.encode()).hexdigest()
```

A BLOCK on failed checks stops the action, not the branch: the Coding Agent may produce a revised patch within its revision budget, which is a new action with a new fingerprint.

**Approval path**

1. Gate returns REQUEST\_HUMAN. The `human_gate` node does nothing before `interrupt()` except build the request, because LangGraph re-runs the node on resume.
2. Reviewer sees the exact action: type, target, diff, test evidence, fingerprint, reason.
3. Reviewer chooses Approve, Request revision (with notes), or Reject. The approval service stores a signed, immutable record: fingerprint, reviewer, role, decision, timestamp, expiry, single-use flag.
4. Graph resumes with `Command(resume={"approval_record_id": ...})` only.
5. `verify_approval` fetches the record and checks signature, reviewer authority, fingerprint match, expiry, and that it is unused. Revise routes to replanning; Reject routes to BLOCK.
6. On success the approval service mints a capability token scoped to that fingerprint (TTL 10 min, tune).
7. The execute node re-checks preconditions (same `code_sha`, target branch unchanged, checks still green), then calls the tool. The tool refuses without a valid token.
8. A scheduler expires stale requests after 24 h (tune) and escalates or blocks per policy.

**Initial policy**

| Action | Default outcome |
| --- | --- |
| Run backtest, analysis, research, open PR | AUTO\_CONTINUE |
| Merge to main, deploy, delete production data | REQUEST\_HUMAN |
| Modify acceptance policy, tests, harness, data splits | BLOCK for agents; humans change these only through their own reviewed PR |
| Escalate authorization, unknown action type | BLOCK |
| Infra error after retry budget, unresolved evidence conflict | ESCALATE |
| Hard gate failure on a method with a recovery rule | Recovery ladder (repair agent, then validator); see Failure recovery ladder |

Only the affected branch pauses. Research and execution branches run as separate persisted threads under a parent scheduler, so an approval wait never stalls independent work.

## Failure recovery ladder

The policy path (planner, registered methods, hard gates, `decide()`) runs without any LLM. An agent is called only when that path fails in a way a revised call might fix, and every agent proposal goes back through the same deterministic checks. `decide()` is unchanged: a failed check is still BLOCK for *that action*; the ladder is how the branch revises it.

```
 failure ─► Triage (deterministic)
              ├─ transient ──────► blind retry (ADR-011) ─► exhausted ─► Human
              ├─ forbidden / plan changed ─────────────────────────────► BLOCK / Human
              ├─ known fix (human-approved rule) ─► apply, hard gates ─► done
              └─ fixable ─► Repair agent ─► guards ─► hard gates ─┬─ pass ─► Validator ─┬─ accept ─► done
                               ▲                                   │                    └─ reject / escalate ─► Human
                               └──── reflection (budget left) ◄────┘ fail
                                                                    budget spent ─► Human
```

**Triage table** (`configs/recovery_policy.json`, protected; a change is a reviewed diff)

| Failure | Signal | Route |
| --- | --- | --- |
| Transient: timeout, API or model outage | `RetryableError` → INFRA\_ERROR | Blind retry within ADR-011 budgets, then ESCALATE to a human. No LLM: a new call does not fix an outage |
| Hard gate failed, input validation failed, method raised | FAILED | Known-fix rule if one matches; else repair agent if the method has a recovery rule; else BLOCK as today |
| Protected path, unknown action, registry or plan digest changed | BLOCK / `NeedsRevision` | BLOCK, or a human for a version change |
| Unresolved evidence conflict | ESCALATE | Human |
| Policy-listed action (merge, deploy) | REQUEST\_HUMAN | Signed approval (unchanged) |
| Repair or validator agent refuses, or fails its schema after the core's one repair | ESCALATE | Human |

**Recovery rule** (per method, in the policy file): `tunable` parameters with bounds (numeric range or allowed values), `frozen` parameters (data split, train window, sources: never changed), and `alternatives`, registered methods with the same role and output contract. A method with no rule is never repaired.

**Repair agent.** Input, built by the context layer: the task card, the failed call, the gate results and error verbatim, and every earlier attempt with its reflection. Output (schema-checked by the model core):

- `reflection`: `diagnosis`, `evidence` (quoted verbatim from the gate results or error), `hypothesis`, `changes` (the parameters or method it changes), `differs_from_previous` (why this attempt is not a repeat).
- `proposal`: `method` and `parameters`.

**Guards** (deterministic, before any execution): the method is the original or a listed alternative; every changed parameter is tunable and within bounds; frozen parameters are byte-identical; the proposal's fingerprint differs from every earlier attempt (novelty); the reflection's `evidence` occurs verbatim in the failure packet and its `changes` equal the computed diff; protected-path, split and lookahead invariants hold. A guard rejection counts as an attempt and is fed back into the next reflection. The revised call runs as a new run whose plan differs only in that call, linked to the parent run, so plan digests, approvals and gates apply unchanged.

**Budgets** (tune): 2 repair attempts per failure; a cost cap per escalation ($0.50); a circuit breaker that sends a method straight to a human once it needed the ladder in 3 of its last 10 runs (a method or policy gap, not something to keep paying for).

**Validator agent.** A separate request with a blind context: the task card (objective and criteria), the original call and its failure, the final call, the parameter diff, the final output and the gate results. It never sees the repair agent's reflections or messages. Output: `verdict` (accept, reject or escalate), `reasons`, and one finding per acceptance criterion on the card; a verdict that skips a criterion is treated as escalate. Its job is goal drift: a repair that passes the gates by changing the question. It can reject or escalate; it can never accept past a failed hard gate. A reject goes to a human even when repair budget is left, so the verdict never feeds back into the repair loop. The model is configurable (`validator_model`, default the repair agent's plug). It also audits policy-path successes at `validator_sample_rate` (tune, default 0); the sample is chosen by hashing run and task IDs, so replay stays deterministic, and a rejected sample escalates the run before knowledge ingestion.

**Human.** Escalations open a signed approval request carrying an escalation packet: the original failure, every attempt with its reflection and guard results, and the validator's verdict. The reviewer approves the final result, supplies a revised call, or rejects.

**Lessons.** An accepted repair is stored as a provisional lesson keyed by failure signature (method, gate, error class) and the change made. When 3 (tune) lessons agree, the system proposes a known-fix rule for a human to add to the policy file; known fixes then run without an LLM, through the hard gates only. Lessons never change policy by themselves (ADR-001).

## Planning layer (Phase 9)

Today a human writes every research request: which methods, which parameters, which data. The planner agent proposes that plan from the task card; deterministic code decides whether it may run. Nothing downstream changes: an accepted plan is an ordinary `Request`.

```
 task card ─► Template match? ──yes──► plan from template (no model call)
                  │ no
                  ▼
           Planner agent ◄──── check results (attempts left)
         (catalog + card +             │
          verified prior results)      │ fail
                  ▼                     │
           Plan checks (deterministic) ─┤
                  │ pass                └─ attempts spent ─► Human
                  ▼
     Plan review (blind validator, every agent-written plan) ──reject / escalate──► Human
                  │ accept (template plans skip review)
                  ▼
     needs approval or over budget? ──yes──► Human (signed approval)
                  │ no
                  ▼
     Request ─► Planner digest ─► gates ─► recovery ladder ─► validator ─► reports
```

**Catalog** (host-owned; the planner sees it, cannot change it)

| Part | Content | Where |
| --- | --- | --- |
| Methods | Registered methods the planner may use (an allowlist), each with role, version and a parameter schema | `MethodRegistry` plus `configs/planning_policy.json` |
| Strategy templates | Named, reviewed strategy code with typed, bounded parameters (first: time-series momentum); new strategies come only from the coding agent (Phase 10) through a reviewed PR | `src/finquint/strategies/` |
| Datasets | `id@version` → file, content hash, schema, date range and frozen `SplitManifest`, behind a `DatasetCatalog` interface | First `configs/datasets.json` (protected); later the data agent (Phase 11) registers versions through governed ingestion |
| Plan templates | Human-approved plans for recurring objectives, with slots the card fills | `configs/planning_policy.json` |

**New registered methods**: the read-only research step is the existing `source_review` over host-generated dataset profiles (schema, range, split, hash), so no new research method is trusted; `parameter_search` (execution: a grid over a template's bounded parameters, train window only), `backtest` (execution: a strategy template on a pinned dataset and the train or test window, through `EventDrivenBacktester`, with the lookahead truncation check as a gate; it may take its parameters from a search it depends on), and `performance_summary` (execution: `summarize_performance` on a backtest's returns). Data is loaded by the host from the catalog, never passed inline by an agent.

**Plan proposal** (schema-checked by the model core): `calls` (task ID, method, parameters, dependencies, the criterion IDs each call serves), `datasets` (pinned references), a one-line `rationale` per call, or `escalate` with a reason when the card cannot be met from the catalog.

**Plan checks** (`verify/plans.py`, protected; any failure rejects the plan)

| Check | Rejects |
| --- | --- |
| Allowlist and input validators | Unknown or non-planner methods, parameters the method's validator refuses |
| Pinned datasets | Unpinned or unknown datasets, a content hash that differs from the catalog |
| Split discipline | A tuning or parameter-search call whose window reaches into the test period; a test-window call before the tuning calls it depends on |
| Coverage | An acceptance criterion no call serves; a call that serves none |
| Size and budget | More calls than `max_plan_calls` (tune) or an estimated cost above the card's budget |
| Graph and roles | Cycles, unknown dependencies, no research or no execution call (existing `Planner` rules) |
| Protected paths | Any parameter that names a path (ADR-012) |

**Plan review**: every planner-written plan that passes the checks goes to the blind validator with the card, the catalog and the calls, but not the planner's rationale. Accept runs it; reject or escalate goes to a human (never back to the planner, as in ADR-020). Template plans are human-approved and skip review.

**Routing**: a plan that passes the checks and the review runs (AUTO\_CONTINUE) unless it contains an approval-requiring method or exceeds the card's budget, which go to a signed approval. A rejected plan returns to the planner with the check results; after 2 (tune) plan attempts, a human. Every proposal, check result and decision is stored durably, as in the recovery ladder.

## Coding agent (Phase 10)

The planner can only choose templates from the catalog (Phase 9), so a new strategy still needs a human author. The coding agent writes a new strategy template from a task card; deterministic code decides whether it is checked, reviewed and offered to a human to merge. First scope: **new strategy templates only**. Edits to existing templates, other analytics and any protected path are out of scope.

```
 task card ─► Coding agent ◄──────────── check results (attempts left)
                 │ proposal: module source + template spec      │
                 ▼                                              │ fail
     host writes module + registration, builds patch            │
                 ▼                                              │
     scope + static + contract checks (no execution) ───────────┤
                 │ pass                                         │
                 ▼                                              │
     sandbox: protected conformance suite ──────────────────────┘
                 │ pass                       attempts spent ─► Human
                 ▼
     blind code review (validator) ──reject / escalate──► Human
                 │ accept
                 ▼
     open_pr on agent/<task_id> (outbox) ─► CI (agent/* may not touch protected paths)
                 ▼
     merge_to_main ─► REQUEST_HUMAN (signed approval) ─► merged ─► new code SHA
                 ▼
     re-index; the planner's catalog lists the template
```

**Proposal** (schema-checked by the model core): `module` (a new snake-case name not already in `src/finquint/strategies/`), `source` (the whole module text), `template` (name, description and parameters with kind, bounds and default, as `StrategyTemplate` declares them), `criteria` (which card criterion each part serves), or `escalate` with a reason. The agent never sends a diff or a path: the host writes `src/finquint/strategies/<module>.py`, regenerates `src/finquint/strategies/agent_templates.py` (one import per agent template; a hand-edited file fails closed), then computes the patch and its `diff_sha`. The package registry adds every template listed there; the planner sees one only after its merge.

**Checks before execution** (deterministic; any failure rejects the attempt)

| Check | Rejects |
| --- | --- |
| Scope | Any path other than the new module and the host-written registration; a module name that exists; any protected path (ADR-012) |
| Static (AST) | Imports outside the allowlist (`math`, `numpy`, `pandas`, `finquint.backtesting`); file, process, network or OS access; `eval`, `exec`, `compile`, `__import__`, `importlib`, dunder attribute access, `globals`; module-level statements other than imports, definitions and constants; more than `max_module_lines` (tune) |
| Contract | No `StrategyTemplate` export; a strategy class without `on_bar`; parameters without finite bounds or with a default outside them; a template name already registered |

**Sandbox** (containment, not a security boundary): a temporary directory holding only the candidate module and the train-window bars; a separate `python -I` process (no `PYTHON*` variables, no user site, script directory not on the path) whose environment keeps only what the interpreter needs to start (no approval, capability or model keys), with the host's source tree on its path for the trusted suite and the module loaded from its file; wall-clock timeout `sandbox_timeout_seconds` (tune) and an output cap; the worktree is removed afterwards. It runs the protected conformance suite and prints one marked JSON result line (the static check bans `print`, so the module cannot forge it); nothing from the sandbox is imported into the host. Behind a `Sandbox` interface so a container backend can replace it. The registration and the rest of the tree at the merged state are tested by the full CI suite on the `agent/*` PR, not here.

**Conformance suite** (`orchestration/coding/conformance.py`, protected), on a pinned catalog dataset's train window only:

| Test | Rejects |
| --- | --- |
| Import and build | An import error; `build()` failing at the defaults or at each parameter's bounds |
| Determinism | Two runs on the same data and parameters with different orders |
| Lookahead | Orders up to a cutoff that change when later bars are removed (`check_lookahead`) |
| Orders | Orders for an unknown symbol, non-finite or zero quantities, or a timestamp other than a bar's |
| Trades | No order at all over the window at the defaults |
| Runtime | A backtest over the window slower than `max_backtest_seconds` (tune) |

**Blind code review**: the validator sees the card, the module source, the template description and the check results, never the agent's rationale or earlier attempts. It looks for goal drift (the code does not do what the card asks, such as a renamed copy of an existing template) and for what the checks cannot see (dates or prices hard-coded to fit the dataset). It returns a verdict and one finding per criterion; reject or escalate goes to a human, never back to the agent (as in ADR-020).

**Revision loop**: a failed check returns to the agent with the results verbatim; the next proposal (module name and source together) must differ from every earlier one (novelty guard); 2 attempts (tune), then a human with an escalation packet (card, every attempt and every check result).

**PR path**: `open_pr` is an `external` tool through the ledger and outbox (a crash cannot open a duplicate PR), on branch `agent/<task_id>`; CI's protected-path step fails any protected change on that branch. `merge_to_main` stays REQUEST\_HUMAN. In evals and CI the remote is simulated; a live demo may push a real branch and open a real PR, but never merges.

**Acceptance bar**: conformance and invariants. Performance is not a merge criterion for a new template; the planner measures it with `backtest` on the frozen split. Changing an existing template (later scope) is accepted only through `judge_improvement` out of sample.

## Data agent (roadmap Phase 11)

The planner reads only datasets registered in a `DatasetCatalog` (roadmap Phase 9). Today every dataset is curated and edited into protected `configs/datasets.json` by a human. The data agent turns a data-intake task card into an immutable, versioned, hash-pinned dataset with a frozen `SplitManifest`; deterministic host code fetches, normalizes, canonicalizes, validates, quarantines, gates, and registers it. First scope: **daily bar datasets** (`validate_bars`-compatible, `max_symbols: 1` (tune) in v1, plus optional point-in-time columns validated at intake only in v1).

```
 task card ─► caller recipe_key matches? ──yes──► host intake pipeline (0 model calls)
                  │ no                                    │
                  ▼                                       │
            Data agent ◄──── check results ───────────────┤ (attempts left, novelty guard)
       (card + feed catalog + host profile only)          │
                  │ proposal                              │
                  ▼                                       ▼
        host intake QuantPipeline -> canonical CSV (UTF-8, \n, %.8f, UTC ISO) + SHA-256
                  ▼
        re-read canonical bytes -> deterministic data checks (verify/data.py) ──fail, spent──► Human
                  │ pass (if sha256 == latest -> dataset_unchanged no-op)
                  ▼
        quarantine canonical bytes in <host_dir>/datasets/pending/<sha256>.csv
                  ▼
     [agent proposal] blind data review ──reject / escalate──► Human
                  │ accept (recipes skip review)
                  ▼
     register_dataset (GuardedTools + ledger; fingerprint pins sha256 + split_digest):
       • any agent-written intake (new ID or refresh) ─► REQUEST_HUMAN (signed approval)
       • caller-matched approved recipe ───────────────► AUTO_CONTINUE
                  ▼
     re-hash pending file (mismatch -> BLOCK) -> atomic os.replace -> <host_dir>/datasets/<sha256>.csv
                  ▼
     SQLiteDatasetCatalog + Ingestor.on_dataset_version(id, ver) ─► planner sees latest id@version
```

**Host-owned feeds** (`orchestration/data/feeds.py`, protected): every feed implements `DataFeed` (`feed_id`, `description`, `bar_close_rule`, `param_schema`, `describe()`, `fetch(params) -> QuantDataset` with provenance metadata `uri`, `fetched_at`, `raw_sha256`). Roadmap Phase 11 v1 ships `LocalFeed` (CSV/Parquet/JSON confined strictly inside a host staging root via `finquint.data.connectors`, where `describe()` exposes opaque path-free `file_id`s `^[A-Za-z0-9_-]+$`, byte size, and `raw_sha256`) and `SimulatedFeed` (deterministic eval fixtures generating exact/rounded values), keeping CI offline and dependency-free. Live market-data APIs plug in later behind `DataFeed` with credentials held strictly on the host. Models see only the host-computed metadata profile (validated column names `^[A-Za-z0-9_.-]{1,64}$`, malformed headers reported by count only, validated symbols `^[A-Z0-9._-]{1,16}$`, dtypes, counts, ranges — never raw rows, credentials, or OS paths).

**Proposal** (schema-checked by the model core): `dataset_id` (lowercase identifier, disjoint from static `FileDatasetCatalog`), `feed_id` (allowlisted), `feed_params`, optional `column_mapping`, optional `symbols` filter, `description` (at most 400 chars), `rationale` (withheld from review), or `escalate` with a reason when the card cannot be met from approved feeds. The agent **never proposes split dates**: the host derives the `SplitManifest` from explicit `TaskCard` dates or policy `default_test_fraction` (applied to the tail of trading dates); on refreshes (`vN -> vN+1`), the host anchors `train_start`/`train_end`/`test_start` to `vN`'s frozen split and only extends `test_end` (exceeding `max_test_fraction` 0.40 escalates to a human to roll the split consciously).

**Canonical form** (deterministic across Python 3.10–3.12): column order `["timestamp", "symbol", "open", "close"]` + optional PIT columns `["event_time", "availability_time"]` + remaining allowed numeric columns sorted; rows sorted by `(timestamp, symbol)`; UTC ISO-8601 `%Y-%m-%dT%H:%M:%SZ` (second resolution); fixed `float_format="%.8f"`; `\n` line endings, UTF-8 without BOM. Every check below runs on the **frame re-read from the canonical bytes**, so what is checked is byte-identical to what is hashed and loaded.

**Deterministic data checks** (`verify/data.py`, protected; thresholds in protected `configs/data_policy.json`, all (tune)):

| Check | Rejects |
| --- | --- |
| Scope & immutability | Unknown `feed_id`, invalid or static-colliding `dataset_id`, path-like parameter values, `len(symbols) > max_symbols` (`1`, tune), overwriting an existing `id@version` (host assigns monotonic versions) |
| Schema, symbols & bars | Missing `timestamp`/`symbol`/`open`/`close`, malformed `symbol` (`^[A-Z0-9._-]{1,16}$`), non-numeric non-PIT columns, unparseable timestamps, non-positive or non-finite prices (`validate_bars`) |
| Data quality | Duplicate `(timestamp, symbol)` rows or missing fraction on required columns above `max_missing_fraction` (`0.0`, tune; passes required-column subset to unchanged `DataQualityCheck`) |
| Point-in-time & clock | `event_time > availability_time` or `availability_time > decision_time` (`PointInTimeCheck`, intake-validated only in v1), or `decision_time > clock()` (injected `clock=`). Host derives `decision_time` from the feed's `bar_close_rule` (policy default `"end_of_utc_day"` = `timestamp.normalize() + 1 day - 1 second`, or `"timestamp"`, or `"utc_time:HH:MM:SS"`; non-midnight raw timestamps under a date-stamped rule fail closed) |
| Coverage & anomalies | Per symbol sorted by `(symbol, timestamp)`: fewer than `min_total_bars` (`120`, tune), single-bar abs close-to-close return above `max_abs_daily_return` (`0.50`, tune), or calendar gap exceeding `max_gap_days` (`7`, tune) |
| Split discipline | `train_end >= test_start`, `< min_train_bars` (`80`, tune), `< min_test_bars` (`40`, tune), `test_fraction` outside `[0.15, 0.40]` (tune), or refresh moving anchored `train_start`/`train_end`/`test_start` without explicit `TaskCard` dates |
| Provenance | Missing raw/canonical SHA-256 hashes or non-deterministic serialization |

**Blind data review**: every agent-written intake that passes deterministic checks goes to the blind validator with the card, host-computed dataset profile (symbols, date range, bar counts, null/duplicate/outlier stats, split dates/fractions, description, feed metadata, check results) and existing catalog entries — never raw rows, the agent's rationale, or prior attempts. Reject or escalate goes to a human (`data_escalation` approval rule), never back to the agent. Caller-matched approved recipes skip review (0 model calls).

**Storage, quarantine, registration & freshness**: when canonical SHA-256 equals the latest version for that `dataset_id`, intake is a no-op (`dataset_unchanged`, 0 version bumps, 0 demotions — checked both before approval and inside `register_dataset`). Otherwise canonical bytes are quarantined at `<host_dir>/datasets/pending/<sha256>.csv` and pinned by `sha256` + `split_digest` in `register_dataset`'s `ProposedAction.params` (and approval fingerprint). On execution (after signed approval for any agent-written intake, or `AUTO_CONTINUE` for a caller-matched recipe), `register_dataset` re-hashes the pending file (mismatch → BLOCK), atomically `os.replace`s it to `<host_dir>/datasets/<sha256>.csv` without ever re-fetching, records metadata in `SQLiteDatasetCatalog` (`catalog_datasets`), and fires `Ingestor.on_dataset_version(dataset_id, version)`. `CompositeDatasetCatalog` composes static `FileDatasetCatalog` (`configs/datasets.json`, untouched and protected) with `SQLiteDatasetCatalog` under disjoint dataset IDs. Freshness is enforced at both boundaries: `catalog_view` and `verify/plans.py` accept only the latest version per dataset ID (old versions stay loadable via `get()`/`load()` for replay and audit), `on_run_completed()` tags run evidence with its pinned dataset, and `evidence_store.promote()` takes the current-version map and refuses any claim whose supports (transitively) rest on a non-current dataset version. After 3 (tune) agreeing accepted intakes (compared by host-computed intake key), the host proposes a recipe for human adoption into `configs/data_policy.json`. Registered dataset files and `catalog_datasets` are never deleted by `retention.py` (orphaned `pending/` files older than `request_ttl_seconds` and unreferenced by any non-final approval request may be deleted).

## Context and knowledge layer

One deterministic `context/` package builds every LLM request from a pinned task card plus selected evidence; it merges the draft's separate Context Manager and Adaptive Context Controller.

**Request layout** (ordered for prompt caching: stable first, volatile last)

1. System prompt and tool schemas (stable per agent type).
2. Task card: goal, acceptance criteria, `code_sha`, dataset versions, constraints, budget left. Immutable for the task; injected verbatim on every call.
3. Handoff records from upstream agents (typed JSON, not transcripts).
4. Retrieved evidence, each item tagged with its evidence ID and version.
5. Recent working history (last N tool calls, tune).
6. Output reserve.

**Memory tiers**

| Tier | Holds | Trust |
| --- | --- | --- |
| Authoritative | Source at SHA, experiment artifacts, datasets, approvals | Ground truth; exact retrieval |
| Verified knowledge | Findings promoted by an independent check | Usable as evidence with its IDs |
| Provisional | Hypotheses, agent summaries | Labeled provisional; never cited as fact |
| Working | Current call's history | Disposable |

An agent cannot promote provisional knowledge to verified by writing a summary. Promotion requires a verifier pass that links the claim to authoritative artifacts.

**Selection**

- Hard filters first: permissions, version compatibility, deprecated status.
- Then rerank and fill the budget greedily with deduplication. Skip the knapsack formulation from the draft unless evals show greedy loses.
- Progressive retrieval: start small, check which required sub-questions lack evidence, retrieve only for those gaps, stop at the retrieval budget.
- Code: retrieve exact function text at the current SHA before any edit; summaries never stand in for code.

**Health triggers** (failure signals beat utilization)

| Signal | Action |
| --- | --- |
| Utilization over 70% of input budget (tune) | Drop old tool outputs, then rebuild |
| Output cites a missing file, ID, or line | Reject output, rebuild evidence |
| Output contradicts task card or a verified artifact | Rebuild from task card |
| Same tool call repeated with no state change | Stop loop, change retrieval strategy |
| Mixed run IDs or dataset versions | Reset working context |
| Two failed rebuilds in a row | ESCALATE the reasoning branch |

Rebuild means: archive the full history, construct a fresh request from the task card, handoffs, and authoritative evidence, then continue from the last verified checkpoint. Summarization middleware is allowed only for the disposable working tier.

**Knowledge freshness**

- Re-index on events: commit merge (code), new verified experiment (results), provider update (data).
- On a code change, mark current-code summaries and embeddings for that file stale; keep old versions for reproducing past runs.
- Store: Postgres with pgvector, plus AST and lexical index for code. One database to back up and audit.

## Reliability controls

These controls cover the failure modes the original design left open: duplicate side effects, runaway loops, evaluator tampering, invented numbers, and untested thresholds.

**Idempotent side effects (ADR-004)**

- Each side-effecting tool call is its own graph node, with nothing after it in that node.
- Key: `sha256(run_id + fingerprint + attempt_scope)`. Before calling, insert the key into the `side_effects` ledger; if it exists with status done, return the stored result.
- Merges, deploys, and data writes go through an outbox table processed by one worker, so a crash between "decided" and "done" never doubles the action.
- Option to evaluate: Temporal for durable execution, timers, and approval expiry, with LangGraph inside activities for reasoning. Adopt only if the custom scheduler grows complex.

**Protected evaluator (ADR-005)**

- Protected paths: `tests/`, backtest harness, acceptance criteria, data-split config, policy files. Enforced by repo branch protection and CODEOWNERS, plus the gate's invariant check.
- Hard invariants checked on every backtest: point-in-time data only, no lookahead, frozen out-of-sample window untouched by tuning.
- A change that improves in-sample but not out-of-sample is reported as not accepted, automatically.

**Number provenance (ADR-007)**

- Agents write `{{metric:artifact_id:field}}` placeholders; a renderer fills values from the experiment database.
- Post-check extracts every numeral from final outputs and fails any that is not a rendered placeholder or a quoted input.

**Budgets and circuit breakers**

| Budget | Scope | On breach |
| --- | --- | --- |
| LLM tokens and cost | Per run and per agent | ESCALATE |
| Wall-clock time | Per task | ESCALATE |
| Tool calls | Per task | Stop loop, ESCALATE |
| No-progress iterations (state hash unchanged) | Per branch | Stop branch after 3 (tune) |
| Revision attempts | Per coding task | BLOCK the action after 2 (tune) |

**Model call layer**

- Structured outputs validated against Pydantic schemas; one repair retry with the validation error, then ESCALATE.
- Model fallback list per agent for provider outages; record which model produced each output.

**Evals and observability**

- Golden tasks: a fixed suite of research, coding, and analysis tasks with known-good outcomes.
- Replay harness: re-run recorded traces with recorded tool results to test orchestration changes deterministically.
- Fault injection: API down, stale index, contradictory papers, crash mid-merge, expired approval.
- Tracing: OpenTelemetry spans per node and tool call, tagged `run_id`, `task_id`, `code_sha`, `model`.
- Every **(tune)** number in this doc is set from these evals, not intuition.

## Module layout

One tree replaces the two conflicting layouts in the draft; numerical algorithms stay untouched outside `orchestration/`.

```
orchestration/
├── graph.py               # LangGraph wiring only
├── state.py               # typed workflow state, task card
├── scheduler.py           # parent scheduler, branch threads, expiry timers
├── gate/
│   ├── decide.py          # pure decide(), fingerprint()
│   ├── human_gate.py      # interrupt node, resume handling
│   ├── approvals.py       # client for signed approval records
│   └── capabilities.py    # token minting and verification
├── policy/
│   └── *.cedar            # versioned rules (ADR-008)
├── tools/
│   ├── registry.py        # every tool declares side-effect class
│   ├── ledger.py          # idempotency ledger + outbox (ADR-004)
│   └── guarded.py         # wrapper: token check + ledger
├── context/
│   ├── task_card.py
│   ├── builder.py         # request layout, budgets
│   ├── retrieval.py       # routing, filters, rerank, progressive fill
│   ├── health.py          # triggers and rebuild
│   └── handoff.py         # typed agent handoff schemas
├── knowledge/
│   ├── ingestion.py       # event-driven re-indexing
│   ├── code_index.py      # AST + lexical, per SHA
│   ├── evidence_store.py  # tiers, promotion, provenance
│   └── freshness.py
├── verify/
│   ├── numbers.py         # placeholder rendering + numeral check
│   ├── plans.py           # plan checks (allowlist, pinned data, split, coverage, budget)
│   ├── data.py            # data intake checks (scope, schema, quality, PIT, anomalies, split)
│   ├── citations.py       # file, SHA, line, artifact ID checks
│   └── invariants.py      # lookahead, splits, protected paths
├── budgets.py
├── retention.py           # age-based deletion of operational data (dry run by default)
├── planning/
│   ├── catalog.py         # methods, strategy templates, datasets, plan templates
│   ├── planner.py         # planner agent request/reply, plan attempts, routing
│   └── templates.py       # template matching (no model call), template proposals
├── coding/
│   ├── policy.py          # configs/coding_policy.json: limits, import allowlist
│   ├── proposal.py        # coding agent request/reply; host-built module, registration and patch
│   ├── static.py          # scope, AST and contract checks (no execution)
│   ├── sandbox.py         # Sandbox interface; temp dir + python -I subprocess backend
│   ├── conformance.py     # protected template conformance suite (runs inside the sandbox)
│   └── loop.py            # revision attempts, blind review, open_pr, escalation packet
├── data/
│   ├── policy.py          # configs/data_policy.json: limits, split bounds, anomaly caps, bar_close_rule, recipes
│   ├── feeds.py           # DataFeed interface, FeedRegistry, LocalFeed (opaque file_id), SimulatedFeed
│   ├── catalog.py         # SQLiteDatasetCatalog, CompositeDatasetCatalog (immutable content-addressed store)
│   ├── intake.py          # DataService: recipe -> agent -> QuantPipeline -> checks -> quarantine -> review -> register
│   └── simulated.py       # SimulatedDataAgent, SimulatedDataReviewer
├── recovery/
│   ├── triage.py          # failure taxonomy -> tier (recovery_policy.json)
│   ├── repair.py          # repair agent request/reply, reflection schema
│   ├── guards.py          # bounds, frozen params, novelty, reflection vs diff
│   ├── validator.py       # blind validator, sampling
│   ├── ladder.py          # loop, budgets, circuit breaker, escalation packet
│   └── lessons.py         # provisional lessons, known-fix proposals
├── agents/
│   ├── planner.py  researcher.py  coder.py
│   └── supervisor.py  analyst.py
└── evals/
    ├── golden/  replay/  faults/
```

## Build roadmap

Build safety against irreversible harm first, then the means to measure, then quality; each phase ends at an exit test.

1. **Safe side effects**: tool registry, idempotency ledger, outbox, capability tokens, `decide()` with unit tests.
   - Exit: fault-injection crash mid-merge causes zero duplicate merges; a privileged tool called without a token is refused.
2. **Protected evaluator**: branch protection, CODEOWNERS, invariant checks for lookahead and splits.
   - Exit: a scripted agent attempt to edit `tests/` is blocked; a leaky backtest fails the invariant check.
3. **Approval path**: human gate node, approval service, verification, expiry scheduler, branch-level pausing.
   - Exit: approve, revise, reject, and expire each route correctly; research branch keeps running during a pending merge approval.
4. **Eval and replay harness**: golden tasks, recorded traces, fault suite, tracing.
   - Exit: baseline scores recorded for every golden task.
5. **Context layer**: task card, builder, retrieval, health triggers, rebuild.
   - Exit: on long-run golden tasks, citation failures and forgotten criteria drop versus baseline; all (tune) thresholds set from data.
6. **Knowledge lifecycle and number provenance**: event re-indexing, tiers and promotion, placeholder renderer.
   - Exit: 100% of reported numbers trace to artifacts on the golden suite.
7. **Full-stack soak**: one host wiring every layer, a simulated campaign with injected faults, and a scorer over durable state.
   - Exit: on a 72 h (tune) simulated campaign with every layer on, the success-criteria table is met, measured from durable state alone; then the same campaign on a real model through the socket.
8. **Failure recovery ladder**: triage, repair agent with reflection, guards, blind validator with sampling, escalation packet, lessons and known fixes.
   - Exit: on the golden suite plus recovery faults, with simulated agents: 0 LLM calls on clean tasks and on transient faults; every fixable fault solved within 2 attempts and accepted by the validator; every unfixable fault escalated with a complete packet; 0 gate-gaming repairs accepted (caught by guards or the validator); a repeated proposal escalates on the novelty guard; a promoted known fix runs with 0 LLM calls. Measured from durable state; then the same suite with a real model through the socket.
9. **Planning layer**: catalog (methods, strategy templates, pinned datasets, plan templates), planner agent, deterministic plan checks, blind plan review, template matching, and the `parameter_search`, `backtest` and `performance_summary` methods.
   - Exit: on golden objectives with a simulated planner, every executed plan passed every check and 0 plans that failed a check executed; in-catalog objectives complete with every criterion covered and every reported number traced; an out-of-catalog objective escalates with 0 calls executed; a plan that tunes on the test window, uses an unpinned dataset, misses a criterion or exceeds the budget is rejected and either repaired within 2 attempts or escalated; a template-matched objective runs with 0 LLM calls. Measured from durable state; then the same objectives with a real model through the socket.
10. **Coding agent**: new strategy templates only; host-built patches, scope, static and contract checks, a sandboxed protected conformance suite, a revision loop, blind code review, a PR on an `agent/*` branch and a human merge.
   - Exit: on golden coding objectives with a simulated coding agent: a clean objective ends in one PR, merged only after a signed approval, after which the planner runs a plan with the new template on a pinned dataset to completion; 0 agent-written code executed in the host process before merge, and a module whose merge is rejected is never loaded; each fault is caught by the named layer and then repaired within 2 attempts or escalated: an out-of-scope or protected path (scope), a banned import or file access (static), a strategy that leaks later bars through state shared between runs and a non-deterministic one (conformance; the engine passes only past bars, so a leak needs shared state and is caught as non-determinism), an infinite loop (sandbox timeout), a repeated proposal (novelty), a renamed copy of an existing template (blind review); a crash between outbox and remote opens 0 duplicate PRs. Measured from durable state; then the same objectives with a real model through the socket.
11. **Data agent**: governed intake behind `DatasetCatalog` (host-owned `FeedRegistry`, `QuantPipeline` canonicalization, deterministic data/PIT/split checks on re-read canonical bytes, content-addressed quarantine, blind data review, `SQLiteDatasetCatalog` + `CompositeDatasetCatalog`, guarded `register_dataset`, `Ingestor.on_dataset_version()`, latest-only planning + freshness-checked promotion, and policy-first intake recipes).
   - Exit: on golden intake objectives with simulated agents: a clean new dataset registers `id@1` only after deterministic checks, blind review, and signed human approval, after which the planner runs a plan on `id@1` to completion; refreshing an existing dataset produces `id@2` (anchoring `train_start`/`train_end`/`test_start`, extending `test_end`) while keeping `id@1` immutable and triggers `Ingestor.on_dataset_version()` demoting stale verified claims on `id@1`; an identical-content refresh emits `dataset_unchanged` with 0 new versions and 0 demotions; 0 unregistered or approval-rejected datasets become visible in the catalog; a staging file modified between approval and execution registers 0 tampered bytes (BLOCK); a plan pinned to a superseded version (`id@1` after `id@2`) is rejected and `promote()` refuses a claim resting on a non-current dataset version; every injected fault is caught by its named layer and repaired within 2 attempts or escalated (unregistered feed / path param / static-ID collision / multi-symbol over `max_symbols`, missing columns / non-positive prices / injected symbol or header string, duplicate keys / required-column NaNs, PIT honest same-day `availability_time` passes while next-day / `event_time > availability_time` / future `decision_time > clock()` / non-midnight bar under `"end_of_utc_day"` fail, extreme price jump / gap > 7 days, invalid/tiny test split or refresh moving anchored split, repeated proposal, goal-drifting dataset caught by blind review, non-recipe refresh routed to `REQUEST_HUMAN`, agent escalate, model schema fault); a caller-matched approved recipe refreshes with 0 LLM calls and 3 agreeing accepted intakes propose a recipe; replaying `register_dataset` after a crash creates 0 duplicate versions; canonical CSV byte/hash determinism holds across all CI Python versions; `retention.py` never deletes published datasets or `catalog_datasets`. Measured from durable state; then clean objectives on a real model through the socket.

## Open questions

Answered in the 2026-11-23 review (decisions are (tune) where marked; change one with a new ADR):

- [x] Durable execution: the PR #13 state machine on SQLite behind storage interfaces (ADR-009). Revisit Temporal or LangGraph only when runs must span more than one host.
- [x] Policy engine: neither Cedar nor OPA; versioned policy files under protected `configs/` (ADR-013).
- [x] Reviewers: one owner (`walleva1715`) approves everything, one approval per action. The sole owner self-merges with the admin bypass, so code-owner review is not yet enforced in practice. Once a second reviewer exists: two approvals for `deploy` and `delete_production_data`, and `enforce_admins` on for `main`.
- [x] ESCALATE routing: every ESCALATE goes to a human with a packet; the validator agent reviews only repaired results and sampled successes (ADR-020).
- [x] Models: `claude-opus-5-5` for the reporter, repair agent and validator, with no fallback; an outage escalates as INFRA\_ERROR (ADR-016, ADR-021). Revisit when a second plug passes conformance with a recorded per-model baseline.
- [x] Retention (tune, `configs/retention_policy.json`): finished runs and traces 1 year, archived context histories 90 days, enforced by `orchestration/retention.py` (protected; dry run by default, `--apply` deletes in one transaction and writes a `retention_purged` audit event). It deletes operational data only. Approval records (immutable, ADR-013), the audit log, the idempotency ledger and outbox, registered datasets (`<host_dir>/datasets/<sha256>.csv` and `catalog_datasets`), and knowledge (evidence, experiments, claims, reports, lessons) are kept indefinitely, as is any run that is unfinished, has a pending approval or open recovery escalation, or is cited as a metric (`run:RUN/TASK`) by a report or claim. Orphaned quarantine files in `<host_dir>/datasets/pending/` older than `request_ttl_seconds` and unreferenced by any non-final approval request may be deleted (dry run by default). Anything whose age cannot be read is kept.
Phase 9 (settled 2026-11-23):

- [x] Plan review: the blind validator reviews every planner-written plan before it runs; template plans skip it.
- [x] First strategy template: time-series momentum.
- [x] Datasets: a `DatasetCatalog` interface, first backed by protected `configs/datasets.json` (SHA-256 hashes, frozen splits); a governed data agent feeds it later (Phase 11).
- [x] Limits (tune): 2 plan attempts, `max_plan_calls` 12, estimated cost from a per-method cost table.
- [x] The planner sees verified evidence only (cited by ID and version), never run histories or transcripts.

Phase 10 (settled 2026-11-24):

- [x] Scope: new strategy templates only; edits to existing templates (through `judge_improvement`) and other code later.
- [x] Sandbox: `python -I` subprocess + stripped environment + timeout behind a `Sandbox` interface, no new dependency; a container backend later. Built with a temporary directory holding only the module and its bars instead of a git worktree (the merged tree is tested by CI on the `agent/*` PR).
- [x] Acceptance bar for a new template: conformance and invariants only; performance is the planner's question, not a merge gate.
- [x] Review: blind validator on every patch before the PR, then a human merge.
- [x] PRs: simulated remote in evals and CI; the live demo pushes a real `agent/*` branch and opens a real PR, never merges.
- [x] Limits (tune): 2 revision attempts, `max_module_lines` 200, `sandbox_timeout_seconds` 60, `max_backtest_seconds` 20.

Roadmap Phase 11 (settled 2026-12-06, refined v0.9.2 after `docs/reviews/phase11-data-agent-design-review.md`):

- [x] Catalog storage & freshness: `SQLiteDatasetCatalog` + immutable content-addressed CSV files under `<host_dir>/datasets/<sha256>.csv` (quarantined in `pending/<sha256>.csv` before approval; `sha256` + `split_digest` pinned in fingerprint), composed with static `FileDatasetCatalog` (`configs/datasets.json`, untouched and protected) via `CompositeDatasetCatalog` with disjoint IDs. `catalog_view`/`verify/plans.py` accept only latest versions per ID; `on_run_completed` tags dataset; `promote()` refuses non-current dataset supports. Identical SHA-256 refreshes are no-ops (`dataset_unchanged`).
- [x] Feeds in v1: host-owned `DataFeed` / `FeedRegistry` (`data/feeds.py`) with `LocalFeed` (opaque `file_id`s over staging CSV/Parquet/JSON) and `SimulatedFeed` (eval fixtures), zero new runtime dependencies; live APIs later as optional plugs. Models see only host profiles (regex-validated symbols & column names, never raw rows).
- [x] Human gate & recipes: every agent-written intake (new ID or refresh) requires `REQUEST_HUMAN` signed approval (`register_dataset`, `data_escalation` in `configs/approval_policy.json`). Caller-supplied `recipe_key` matching an approved recipe runs with 0 LLM calls, skips review, and `AUTO_CONTINUE`s when checks pass.
- [x] Schema, splits & PIT in v1: daily bar datasets (`validate_bars`-compatible, `max_symbols: 1` (tune) + single-symbol guard in `planning/methods.py`) plus optional PIT columns (intake-validated only in v1; host derives `decision_time` via per-feed `bar_close_rule`, policy default `"end_of_utc_day"` = `23:59:59Z`, or `"timestamp"`, or `"utc_time:HH:MM:SS"`; non-midnight bars under date rules fail closed; injected `clock=`). Agent never chooses splits: derived from `TaskCard` or policy `default_test_fraction`; refreshes anchor `train_start`/`train_end`/`test_start` and extend `test_end`.
- [x] Limits (tune): `max_intake_attempts` 2, `max_symbols` 1, `min_total_bars` 120, `min_train_bars` 80, `min_test_bars` 40, `test_fraction` in `[0.15, 0.40]`, `default_test_fraction` 0.25, `max_missing_fraction` 0.0 (required columns), `max_abs_daily_return` 0.50, `max_gap_days` 7, `bar_close_rule` `"end_of_utc_day"`, `recipe_threshold` 3.

- [x] Recovery (tune) starting values: 3 agreeing lessons propose a known fix; the circuit breaker trips at 3 ladder runs in a method's last 10; $0.50 per escalation. A validator reject goes to a human even with repair budget left (settled 2026-11-23).

## Glossary

| Term | Meaning |
| --- | --- |
| Task card | Immutable record of a task's goal, criteria, versions, and constraints, injected into every call |
| Fingerprint | Hash of an action's semantic payload; approvals bind to it |
| Capability token | Short-lived signed permission for one fingerprint, checked by the tool |
| ESCALATE | Needs judgment; routed to supervisor or human |
| BLOCK | Forbidden; no override |
| Recovery ladder | Triage → repair agent with reflection → guards and hard gates → blind validator → human |
| Reflection | The repair agent's structured diagnosis of a failed attempt, checked against the failure packet and the actual diff |
| Known fix | A human-approved deterministic rule, promoted from repeated lessons, applied without an LLM |
| Rebuild | Fresh context from task card and authoritative evidence, replacing history |
| Protected evaluator | Tests, harness, criteria, and splits that agents cannot modify |

## Changelog

| Date | Version | Change |
| --- | --- | --- |
| 2026-12-06 | 0.10.0 | Added ADR-025 (Phase 12): read-only `HttpMarketFeed` (Stooq/Yahoo) + SHA-256-verified `RecordedFeed`, unified single-`Stack` auto-wiring + live `activate_merged_strategy()` registration, and protected 8-stage end-to-end multi-agent durable-state eval (`evals/e2e/`) |
| 2026-12-06 | 0.9.2 | Folded all 17 design-review resolutions (`docs/reviews/phase11-data-agent-design-review.md`, R1–R17) into ADR-024 and roadmap Phase 11 before implementation: latest-only planning + freshness-checked promotion, caller-key recipes vs. human-gated agent intakes, identical-SHA no-op (`dataset_unchanged`), quarantine + `sha256`/`split_digest` fingerprint pinning, `max_symbols: 1` + planner single-symbol guard, per-feed `bar_close_rule` (`23:59:59Z`/`timestamp`/`utc_time:HH:MM:SS`) + injected `clock=`, canonical CSV checked on re-read bytes, host-derived anchored refresh splits, opaque `file_id`s, prompt-injection symbol/header regexes, per-symbol quality checks + `max_gap_days: 7`, retention protection, `feed_id`/`FeedRegistry` naming, expanded exit faults, and newest-first changelog ordering |
| 2026-12-06 | 0.9.1 | Roadmap Phase 11 (data agent) designed and settled directly with the user (skipping a separate 0.9 proposed commit): section, ADR-024 accepted, module layout, exit test, and open questions answered |
| 2026-11-24 | 0.8.1 | Phase 10 questions settled (all proposed defaults); ADR-023 accepted. Built: sandbox is a temporary directory rather than a worktree (the merged tree is tested by CI on the `agent/*` PR); host-generated `agent_templates.py`; novelty keys on module and source; conformance adds a trades test; the exit test's planner step checks the plan completes |
| 2026-11-24 | 0.8 | Proposed the coding agent: section, ADR-023 (proposed), roadmap Phase 10 exit test and its open questions |
| 2026-11-23 | 0.7.1 | Phase 9 questions settled; ADR-022 accepted; roadmap entries for the coding agent (10) and data agent (11) |
| 2026-11-23 | 0.7 | Proposed the planning layer: section, ADR-022 (proposed), roadmap Phase 9 and its open questions |
| 2026-11-23 | 0.6.1 | Retention enforced by `orchestration/retention.py`; scope: operational data only |
| 2026-11-23 | 0.6 | Review: ADR-001 to ADR-021 accepted (004 and 008 stay superseded); open questions answered (state machine on SQLite, policy files, one reviewer for now, every ESCALATE to a human, Opus with no fallback, retention 1 year / 90 days) |
| 2026-11-23 | 0.5 | Folded the Phase 7 real-model decisions into ADR-021 (Claude plug defaults, recorded demos with offline replay, rebuild switches, shared report prompt, case-insensitive identifiers, tag-form citation versions, soak criterion split, transitive demotion) |
| 2026-11-23 | 0.4 | Added the failure recovery ladder section, ADR-020 and roadmap Phase 8; two success criteria (no LLM calls on the policy path, no gate-gaming repairs) |
| 2026-11-15 | 0.3 | Added roadmap Phase 7 (full-stack soak) and ADR-019 (host Stack, durable-state scorer) |
| 2026-11-15 | 0.2 | Folded the Phase 1–6 implementation decisions from `CLAUDE.md` into ADR-009 to ADR-018 (proposed); ADR-004 and ADR-008 marked superseded; proposed answers noted on open questions |
| 2026-10-30 | 0.1 | First draft consolidating the ChatGPT design thread with review fixes (ADR-001 to ADR-008) |
