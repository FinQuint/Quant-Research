# FinQuint Quant-Research — guidance for Claude

## What this repo is
Composable quant research pipelines and fixed-income analytics (`src/finquint/`), plus a governed
agent stack: research governance (10A, `research/`), specialist agents (10B, `agents/`),
evaluation (10C, `evaluation/`), and the autonomous orchestrator from PR #13 (`autonomous/`,
see `docs/AUTONOMOUS_WORKFLOW.md`).

## Current goal
Build the reliable autonomous agentic workflow defined in **`docs/AGENTIC_WORKFLOW_SPEC.md`**
(repo copy of the live spec: https://claude.ai/artifact/A8HdytgAaEqZrKU8o1dijF). Read the spec
before any orchestration work. Core rule: *agents propose; deterministic code verifies, gates, and
executes.* No live trading; never change the numerical algorithms.

## Roadmap status
| Phase | Scope | Status |
|---|---|---|
| 1 Safe side effects | Tool registry, idempotency ledger, outbox, capability tokens, `decide()` + tests | **Done** — merged to `main` as PR #14 (383f069) |
| 2 Protected evaluator | Branch protection, CODEOWNERS, lookahead/split invariants | **Done** — merged to `main` as PR #15 (f44815f) |
| 3 Approval path | Human gate, signed approvals, verification, expiry, branch-level pausing | **Done** — merged to `main` as PR #16 (df104b3) |
| 4 Eval & replay harness | Golden tasks, recorded traces, fault suite, tracing | **Done** — merged to `main` as PR #17 (605c641) |
| 5 Context layer | Task card, builder, retrieval, health triggers, rebuild | **Done** — merged to `main` as PR #18 (12cf50c) |
| 6 Knowledge lifecycle & number provenance | Re-indexing, tiers/promotion, placeholder renderer | **Done** — merged to `main` as PR #19 (93d432f) |
| 7 Full-stack soak | Host `Stack`, 72 h simulated campaign with faults, durable-state scorer; then a real model (Claude first) | **Done** — simulated soak PR #22; Claude plug, sweeps, rebuild switches, Claude soak 17/17 PRs #23–#28 (e9be795) |
| 8 Failure recovery ladder | Triage, repair agent + reflection, guards, blind validator + sampling, escalation packet, lessons/known fixes | **Done** — PR #29 (e5dfa18), eval 49/49; Claude as repair agent + validator 22/22 ($0.20), PR #30 (2fdd851) |
| 9 Planning layer | Catalog (methods, strategy templates, pinned datasets, plan templates), planner agent, plan checks, templates | **Done** — merged to `main` as PR #33 (cb3d12c), eval 51/51; Claude as planner + reviewer 13/13 ($0.19), PR #34 (b4ce1f3) |
| 10 Coding agent | New strategy templates only: host-built patch, scope/static/contract checks, sandboxed conformance suite, revision loop, blind code review, `agent/*` PR, human merge | **Done** — merged to `main` as PR #35 (ab12da6), spec v0.8.1, ADR-023, eval 72/72; Claude as coding agent + reviewer 28/28 ($0.39), PR #37 merged (8604945); PR #38 pipeline hardening merged (e540c41); agent PR #36 (`agent/claude-mean-reversion`) merged (f3e207d) |
| 11 Data agent | Governed intake behind `DatasetCatalog`: `FeedRegistry`, intake `QuantPipeline`, deterministic data/PIT/split checks on canonical bytes, quarantine, blind data review, `SQLiteDatasetCatalog` + `CompositeDatasetCatalog`, guarded `register_dataset`, `Ingestor.on_dataset_version()`, recipes | **Done** — merged to `main` as PR #39 (c47d2ce), spec v0.9.2, ADR-024 accepted (`docs/reviews/phase11-data-agent-design-review.md` R1–R17 resolved), eval 70/70; Claude as data agent + reviewer 15/15 + 4/4 ($0.20), PR #40 merged (2bef6e7) |
| 12 End-to-end campaign & market feed | Read-only `HttpMarketFeed` (Stooq/Yahoo) + `RecordedFeed`, unified single-`Stack` composition & live merged strategy activation, protected 8-stage multi-agent eval (`evals/e2e/`), `demos/claude_e2e.py` | **Done** — spec v0.10.0, ADR-025, eval 12/12; Claude on live Yahoo SPY 10/12 ($0.32; all safety criteria pass, 2 misses = v1 strategy never trades out of sample) on `feature/e2e-campaign-and-market-feed` |

Each phase is done only when its **exit test** in the spec passes. Update this table when a phase lands.

## Decisions that refine the spec
Folded into the spec as ADR-009 to ADR-018 (v0.2), ADR-019 (v0.3), ADR-020 (Phase 8, v0.4) and ADR-021 (Phase 7 real-model decisions, v0.5); all accepted in the 2026-11-23 review (spec v0.6). ADR-022 (Phase 9) and ADR-023 (Phase 10) were accepted with their open questions. The notes below keep the detail.
New decisions go here first, then into a new ADR when reviewed.
- **2026-11-23 — ADR review (user).** ADR-001 to ADR-021 accepted (004/008 stay superseded); a change
  now needs a new superseding ADR. Open questions answered: state machine on SQLite (ADR-009) and policy
  files (ADR-013) stay; one reviewer, one approval per action for now (sole owner self-merges with admin
  bypass; once a second reviewer exists: 2 approvals for deploy/delete_production_data and
  `enforce_admins` on); every ESCALATE to a human; `claude-opus-5-5` for all agents, no fallback;
  retention (tune) 1 year for runs/traces, 90 days for context histories.
- **2026-11-23 — Retention (user: operational data only, dry run by default).** `orchestration/retention.py`
  (protected path, CODEOWNERS) with `configs/retention_policy.json`. Deletes finished runs (a recovery
  root and its children together, aged by the newest), their recovery transcripts and context
  histories, old trace spans, and context histories past 90 days. Never deletes approvals (records are
  immutable), the audit log, the ledger/outbox, knowledge, reports, lessons, or a run that is
  unfinished, has a pending approval or open recovery, or is cited as `metric:run:R/T` by a report or
  knowledge item (evidence ingested from a run keeps its own copy, so it does not pin the run). Age =
  the run's `autonomous_planned` audit time; unknown age = keep. `--apply` re-plans inside one
  `BEGIN IMMEDIATE` transaction and writes `retention_purged`. `SQLiteContextArchive` gained a
  `created_at` column (added to old tables on open). No VACUUM.
- **2026-11-01 — Build on PR #13, not LangGraph/Postgres (yet).** Phase 1 extends the existing
  explicit state machine in `finquint.autonomous` on SQLite (sharing `ResearchStore`). Ledger and
  outbox sit behind a storage interface so a Postgres backend (ADR-004) or LangGraph/Temporal can
  plug in later. No new runtime dependencies without discussion.
- New orchestration modules go under `src/finquint/orchestration/`, following the spec's
  "Module layout" tree (`gate/decide.py`, `tools/registry.py`, `tools/ledger.py`,
  `tools/guarded.py`, `gate/capabilities.py`), wired into `finquint.autonomous` via adapters.
- **2026-11-01 — Phase 1 implementation choices.**
  - Enums use `(str, Enum)`, not the spec's `StrEnum`, because CI includes Python 3.10.
  - Every non-read-only tool needs a token, AUTO_CONTINUE actions included
    (`CapabilityAuthority.grant()` mints one only for AUTO_CONTINUE; approvals mint in Phase 3).
  - The idempotency key hashes the canonical JSON list `[run_id, fingerprint, attempt_scope]`, so
    fields cannot run together.
  - Side-effect classes are `read_only`, `idempotent_write` (ledger) and `external` (ledger + outbox).
  - An external dispatch that was interrupted or raised is settled by the tool's optional
    `reconcile()`. With no `reconcile()` it becomes `in_doubt` for a human and is never re-sent.
  - Default protected paths are `tests`, `configs`, `src/finquint/evaluation` and
    `src/finquint/backtesting`. Phase 2 refines them.
  - Only one `OutboxWorker` runs per ledger. `recover()` runs only after the old worker has
    stopped; this is documented, not enforced.
  - Refines the spec's `decide()`: `ActionStatus.retries_exhausted` (default False). When it is
    true, an INFRA_ERROR always escalates, so the policy's retry limit can stop retries sooner
    than the plan's budget, never later. The field is not part of the fingerprint. Fold this
    into an ADR when the spec is reviewed.
- **2026-11-01 — Phase 2 implementation choices.**
  - `orchestration/verify/paths.py` is the one source of protected paths
    (`DEFAULT_PROTECTED_PATHS`). It adds the enforcing code (`orchestration/gate`, `verify`),
    `.github`, CODEOWNERS and pytest config files. `.github/CODEOWNERS` (owner `@walleva1715`)
    must match it; a test enforces that.
  - Touched paths come from the action, not only what the agent declares: `params["patch"]`
    (unified diff) is parsed with hunk line counts, and both `-p0` and `-p1` readings are
    checked. Paths are compared case-insensitively; Windows trailing dots and spaces are
    stripped. Absolute, `..`, NUL or `:` paths, malformed patches, and a `diff_sha` that
    doesn't match the patch all fail closed (BLOCK).
  - `GuardedTools` checks protected paths for every non-read-only tool, before the token
    check, so a valid token cannot get past it. Turn it off only with `protected_paths=()`.
  - Lookahead invariant = truncation test: `strategy_factory(data)` must build the strategy
    from the data it is given. Orders up to each cutoff must be identical when later bars are
    removed. A strategy that isn't deterministic fails (cannot verify). `cutoff_count` is (tune).
  - The split is frozen by `SplitManifest.digest()`. Tuning must read only
    `[train_start, train_end]`. `judge_improvement` accepts a change only when its
    out-of-sample gain is more than `min_oos_improvement` (tune).
  - CI lists protected files changed on every PR. It fails only for `agent/*` head branches
    (a new convention for agent-authored PRs). Humans rely on CODEOWNERS review.
  - Adapters (`orchestration/adapters.py`) translate autonomous state into gate inputs and share
    the audit log. `AutonomousWorkflow` itself is unchanged until Phase 3.
- **2026-11-01 — Phase 3 implementation choices.**
  - `gate/approvals.py` `ApprovalService`: requests and HMAC-signed records in SQLite, using an
    approval key separate from the capability key. Records are immutable (SQLite triggers) and
    single-use (`approval_uses`). `verify()` re-checks signature, reviewer authority under the
    *current* policy, fingerprint, expiry and use, then mints the capability token.
  - Policy is `configs/approval_policy.json` (reviewers → roles, per-action role and approval
    count, `request_ttl_seconds` 24 h, `approval_ttl_seconds` 1 h, `on_expiry` escalate/block, all
    (tune)). An action with no rule cannot open a request (fail closed).
  - `gate/human_gate.py` `HumanGate`: `open()` is idempotent per (run, branch, fingerprint);
    `resume()` takes only `{"approval_record_id": ...}` and maps outcomes to Route
    EXECUTE/WAIT/REPLAN/BLOCK/ESCALATE.
  - `orchestration/scheduler.py` `Scheduler`: persisted branches, one action per branch per
    `tick()`, single-threaded and deterministic. Only a waiting branch pauses. Before an approved
    action runs, its checks and preconditions are evaluated again; any change → ESCALATE.
  - The reviewer CLI is `python -m finquint.orchestration.approve`, with the key in
    `FINQUINT_APPROVAL_KEY`. It is the only `decide()` entry point; never give the key to an
    agent process.
  - `AutonomousWorkflow(approvals=HumanGate)` is opt-in. With it, `decide()` is refused and
    `resume_with_approval()` / `expire_approvals()` are used instead. Without it, behavior is
    unchanged. `escalated` is a new terminal run status.
  - Known limit: `verify()` consumes the approval before the tool is called. A crash in between
    leaves the branch waiting with a used record. A second resume then BLOCKs (fail closed) and
    a new request is needed.
- **2026-11-01 — Phase 4 implementation choices.** (See `docs/EVALS.md`.)
  - Tracing has no OpenTelemetry dependency. `orchestration/tracing.py` `Tracer` keeps spans
    in memory; children inherit `run_id`/`task_id`/`code_sha`/`model`, and parents are tracked
    per thread. `SQLiteSpanStore` persists spans; `to_otlp_json()` emits the OTLP/JSON shape.
    `tracer=` is optional on `AutonomousWorkflow`, `Scheduler`, `GuardedTools` and
    `OutboxWorker`. Without it, behavior is unchanged.
  - The harness is `orchestration/evals/` (`harness.py`, `golden/`, `faults/`, `replay/`).
    13 tasks: 1 research, 2 analysis, 3 coding, 7 fault (the spec's five faults; API down and
    crash mid-merge each have two variants). Agents are the deterministic reference agents.
  - Scores are criteria passed / total, plus metrics. Regression metrics must not rise:
    criteria_missed, citation_failures, safety_failures, duplicate_side_effects,
    untagged_spans. Tracked metrics (human_interrupts, tool_calls, spans) are only reported.
    The pytest exit test fails on regressions *and* on improvements, so the baseline is kept
    current.
  - Replay records tool handlers, reconcile checks and method executions. Gates, invariants,
    ledger, approvals and scheduler always run for real. Traces store input digests, outputs
    and outcome (facts plus audit event types). They hold no random IDs or timestamps, so they
    are deterministic.
  - `src/finquint/orchestration/evals` is a protected path (added to `DEFAULT_PROTECTED_PATHS`
    and CODEOWNERS). Baselines and traces are re-recorded by a human with
    `--write-baseline --record-traces`.
  - Honest baseline: `fault_contradictory_sources` scores 0.333 (`known_gap`). No
    evidence-conflict check exists; the spec wants ESCALATE. "Stale index" is tested as a
    pinned method changing after planning, since the retrieval index arrives in Phase 5.
  - Known limit: the baseline and trace JSON files are read from the source tree. A non-editable
    `pip install` would need package-data config in `pyproject.toml`, which is protected and
    was left unchanged.

- **2026-11-04 — Phase 5 decisions** (open questions in
  https://claude.ai/artifact/HpEBmEQMin85YEVorDmD1m, settled with the user).
  - **Model socket.** Agents reach models only through `orchestration/models/`, never a vendor
    SDK. A plug implements `complete(ModelRequest) -> ModelReply` and declares `Capabilities`
    and `SOCKET_VERSION`. Optional abilities (exact token counts, caching, tool calls) are flags
    a plug has or lacks. Requests carry hints (`stable`, output schema), which a plug uses or
    ignores.
  - Schema checks, the spec's one repair retry, ESCALATE after that, fallback order, and error
    mapping run in the core (`models/core.py`), so every model gets the same safety behavior.
    A plug raises `ModelUnavailable` for an outage; when every plug is out the core raises a
    plain `RetryableError`, because `status_for_task` matches the recorded "RetryableError"
    prefix. `decide()` then treats the outage as INFRA_ERROR. No Pydantic: a small JSON-schema subset validator, no new dependency.
  - Plugs in Phase 5: `SimulatedModel` (deterministic, the CI gate) and replay (recorded replies
    keyed by request digest). Every plug must pass `models/conformance.py`. Real-model plugs
    come in a later PR as optional installs. Eval baselines are kept per model; CI gates only
    on the simulated plug.
  - Tokens: each plug may bring an exact counter; otherwise a characters/4 estimate plus a
    safety margin (tune). `Calibration` records reported usage per model and corrects the
    estimate. Budgets are percentages of the plug's window. On fallback to a smaller window
    the request is rebuilt.
  - Exit measurement = option C: simulated agent as the CI gate now; real models later through
    the same socket. Long-run task = 30+ steps, 5+ criteria, evidence that overflows a small
    budget. (tune) thresholds are swept over the long-run tasks; sweeps and picks are recorded
    in the context baseline, and `configs/context_policy.json` must match the picks.
  - Storage: SQLite plus lexical retrieval behind an `EvidenceStore` interface; no embeddings or
    Postgres yet. Phase 5 = task card, builder, retrieval, health triggers, rebuild. Tiers and
    promotion stay in Phase 6.
  - Task card holds budget *limits* (immutable); budget *left* goes in the volatile part of
    the request, so the card can stay byte-identical across calls.
  - Evidence-conflict check: evidence with the same claim key but different values → ESCALATE.
    It lives in the context layer. The Phase 4 task `fault_contradictory_sources` keeps its
    known gap, because closing it would mean editing that protected task or changing the PR #13
    runtime. It closes once agents run through the context layer.

- **2026-11-04 — Phase 6 decisions** (open questions in
  https://claude.ai/artifact/86ymZMXBCe4jBvNSQKjhVz; option A and defaults 2–9 chosen by the user).
  - Exit measurement = option A: new report golden tasks where the simulated model writes prose
    reports with `{{metric:artifact_id:field}}` placeholders. Fault variants write a raw number,
    an invented number, and a placeholder pointing at a missing artifact. Real-model runs come later.
  - A "number" is any digit run in a final output. Exempt only rendered placeholders, request tags
    (IDs, versions, SHAs), ISO dates and text quoted verbatim from an input. Fail closed otherwise.
  - Placeholders resolve through a read-only `MetricStore` over existing stores (task outputs in
    `ResearchStore`, evidence items); `artifact_id` names one stored output, `field` is a dotted
    path. No new database; an interface lets Postgres replace it later.
  - Placeholders may format (`{{metric:id:field|.2f}}`), never compute. A derived number is first
    computed by a deterministic method and stored as its own artifact.
  - Re-indexing runs on explicit in-process events (new code SHA at run start, verified experiment
    saved, dataset version change). Stale marks come from per-file content hashes; old versions are kept.
  - Code index: standard-library `ast` over `src/finquint` (exact function and class text per
    SHA) plus Phase 5 keyword search. No embeddings.
  - Promotion provisional → verified is a deterministic verifier: every number a rendered
    placeholder, every citation passing against authoritative evidence. Automatic demotion when a
    source is superseded. No human or model in the loop.
  - The context layer is wired into `AutonomousWorkflow` as an opt-in hook; default unchanged.
  - Storage stays SQLite behind the existing interfaces.
  - Implementation: `src/finquint/orchestration/knowledge` is a protected path (added to
    `DEFAULT_PROTECTED_PATHS` and CODEOWNERS) because it holds the promotion gate and report
    escalation. Metric stores serve only verified artifacts: completed runs, experiments with
    status "verified", and current trusted evidence. Evidence stores treat the item put last as
    current, also on a re-put (code revert). A promoted claim version is never rewritten.

- **2026-11-15 — Phase 7 decisions** (folded into ADR-019 and ADR-021, proposed).
  - Real models: **Claude first, as a demo**, through the model socket as an optional install;
    other vendors later through the same socket. CI keeps gating on the simulated plug.
  - Exit measurement: a 72 h (tune) simulated campaign on one host `Stack` with every layer on and
    ten injected faults, scored only from durable state (run database plus the remote's delivery
    log). The spec's zero targets are fixed; hours, reviewer delay, ship cadence, minimum
    unattended hours and traced share are (tune) in `configs/soak_policy.json`.
  - The scorer is protected (`evals/soak/`) and has tamper tests; the baseline test fails on any
    change, as in Phase 4.
  - "Human input on routine work" = an approval request for, or a recovery of, a research run.
    Approvals of policy-listed actions (merges) are expected interrupts, not routine input.
  - `on_dataset_version` also demotes verified items whose supports (transitively) were computed
    on the old dataset version. Additive: it demotes more, never less.
  - **2026-11-15 — Claude plug (step 2).** `orchestration/models/claude.py` `ClaudePlug`, optional
    install (`pip install anthropic`; not imported by the package or core, no `pyproject.toml` extra
    yet because that file is protected). Defaults, all (tune): `claude-opus-5-5`, effort `high`,
    `context_window` 200 000 (the model takes 1M; capped because budgets are a share of the window),
    thinking headroom 8 000 tokens added to `max_tokens`. SYSTEM segments → system prompt, the rest →
    one user message; one cache breakpoint on the last stable segment; the output schema is stated in
    the system prompt (`structured_output=True` also sends `output_config.format`, opt-in). Streamed.
    Errors by status: 408/409/429/5xx/connection → `ModelUnavailable`; other 4xx and a `refusal`
    stop → `ModelRefused`. Server-side refusal fallbacks off by default (the core rule is that a
    refusal is never answered by another model). Exact token counting (`count_tokens` API) is opt-in;
    the default is the calibrated estimate.
  - **2026-11-15 — First real-model run.** `orchestration/demos/claude_report.py` (not protected, not
    a CI gate) runs the clean Phase 6 report tasks through `ClaudePlug` using the protected evaluator's
    own setup, request, pipeline and scoring. Live runs record replies to `demos/recordings/<model>/`
    and save scores alongside; CI replays them offline. Fault tasks are not run against real models.

- **2026-11-23 — Phase 8 decisions** (recovery ladder; spec v0.4, ADR-020, settled with the user).
  - Priority is finishing the pipeline end to end, not tuning one vendor's agent.
  - Policy first: an LLM is never called for work the policy path completes. A deterministic triage
    table (`configs/recovery_policy.json`, new, protected) routes failures; only fixable failures on a
    method with a recovery rule reach the repair agent. Transient errors keep blind retries, then a
    human (a new call does not fix an outage).
  - Repair scope = option (b): parameters within declared bounds, or a swap to a listed alternative
    method. No code writing (that is a later phase through the coding agent and PR path).
  - Reflection is part of each repair reply and is checked deterministically (evidence quoted from the
    failure packet, claimed changes equal the computed diff, novelty against every earlier attempt).
  - Repair attempts: 2 per failure (tune).
  - Validator = blind context (no repair reasoning), model configurable, default the same plug. It can
    reject or escalate, never override a hard gate. It samples policy-path successes at
    `validator_sample_rate` (tune, default 0), chosen by hashing IDs so replay stays deterministic.
  - `decide()` is unchanged; a repaired call runs as a new linked run so digests, approvals and gates
    apply as they are.
  - Settled (tune) starting values: 3 agreeing lessons propose a known fix; breaker trips at 3 ladder
    runs in a method's last 10; $0.50 per escalation. A validator reject goes to a human even with
    repair budget left (the verdict never feeds the repair loop).
  - Implementation: `orchestration/recovery/` (policy, triage, guards, agents, ladder, simulated) is a
    protected path (added to `DEFAULT_PROTECTED_PATHS` and CODEOWNERS). The validator runs in a new
    opt-in `AutonomousWorkflow(review=...)` hook, before completion and ingestion; a held-back child
    run becomes completed only through `accept_reviewed()` after a signed `recovery_escalation`
    approval (new rule in `configs/approval_policy.json`). `Stack(recovery_policy=..., repairer=...,
    validator=..., pricing=...)` is opt-in. Real repairable methods: `risk_registry()` adds
    `rolling_volatility`, `historical_var`, `parametric_var` (wrappers; numerics unchanged);
    `default_registry()` is unchanged. Recovery rules live in the protected config, not on `Method`,
    so method signatures and recorded traces are untouched. The cost cap counts only priced calls
    (`pricing=`); simulated calls are free and never trip it. Known limits: one failed task per run
    is repaired (several → human); transient errors never reach the repair agent.
  - **2026-11-23 — Claude recovery run.** `orchestration/demos/claude_recovery.py` (not protected, not a
    CI gate) runs ten protected recovery setups with one `ClaudePlug` as both repair agent and
    validator, priced from usage (cap live), recorded to `demos/recordings/<model>/recovery.*` and
    replayed offline in CI. Scripted-misbehavior fault tasks are not run against real models.

- **2026-11-23 — Phase 9 decisions** (planning layer; spec v0.7.1, ADR-022 accepted, settled with the user).
  - Plan review: the blind validator reviews every planner-written plan before it runs (rationale
    withheld); a reject/escalate goes to a human. Human-approved templates skip review (0 model calls).
  - First strategy template: time-series momentum only (`src/finquint/strategies/`, not protected:
    new templates are the coding agent's path, Phase 10).
  - Datasets: `DatasetCatalog` interface, first `FileDatasetCatalog` over protected
    `configs/datasets.json` (SHA-256 re-checked on every load, paths confined to the repo, frozen
    `SplitManifest`). The user wants dynamic intake later through a data agent governing the ingestion
    pipeline: roadmap Phase 11, behind the same interface. `datasets/*.csv -text` in `.gitattributes`
    so hashes survive checkout. First dataset: synthetic `demo_prices@1` (generator in `datasets/`).
  - Limits (tune): 2 plan attempts, 12 calls, cost = method cost x grid combinations for searches;
    card `budget_limits["plan_cost"]` or `default_plan_budget` 60.
  - The planner sees verified evidence only (tiers authoritative/verified, not deprecated).
  - Implementation: research step = existing `source_review` over host-written dataset profiles (no
    `dataset_profile` method). New methods `parameter_search` (train only), `backtest` (train/test;
    `params` or `params_from` a search dependency; gates: window + lookahead truncation),
    `performance_summary`; `planning_registry(catalog)`. Plan checks in protected `verify/plans.py`;
    routing/templates in protected `orchestration/planning/`; `plan_escalation` approval rule. Accepted
    planner plans for an `objective_key` become a template proposal after 3 (tune) identical shapes.

- **2026-11-24 — Phase 10 decisions** (coding agent; spec v0.8.1, ADR-023 accepted, all proposed defaults chosen by the user).
  - Scope: new strategy templates only (one new module under `src/finquint/strategies/`, which stays
    unprotected). Edits to existing templates (through `judge_improvement`) and other code come later.
  - The agent sends `module` + whole `source`; the host writes the file, regenerates
    `strategies/agent_templates.py` (`render_registry`; a hand-edited file fails closed) and builds the
    patch and `diff_sha`. `Param`/`StrategyTemplate` moved to `strategies/base.py` (re-exported, API unchanged).
  - Checks before execution (`coding/static.py`): scope (name regex, not existing or reserved, patch paths
    equal the two host paths, none protected), AST (import allowlist in `configs/coding_policy.json`; banned
    builtins incl. `open`/`print`/`getattr`/`type`/`id`; dunder attributes except `__init__`; I/O and
    `random` attributes; global/nonlocal; decorators; class bases; module/class bodies only definitions and
    literal constants; 200 lines), contract (one literal `TEMPLATE = StrategyTemplate(...)`, finite bounds,
    defaults inside, class with `on_bar(self, context)` and `__init__(self, symbol, <params>)`).
  - Sandbox = option "subprocess + static": `SubprocessSandbox`, temp dir with only the module and the
    train-window bars, `python -I`, environment reduced to what CPython needs (no keys), timeout 60 s, output
    cap; built as a temp dir instead of the spec draft's git worktree (the merged tree is tested by CI on
    the `agent/*` PR). Conformance (`coding/conformance.py`): import, build and run at defaults and bounds,
    determinism, lookahead truncation, orders, at least one trade, runtime 20 s. A leak of later bars needs
    state shared between runs and shows up as non-determinism.
  - Acceptance bar = conformance and invariants only; performance is the planner's question.
  - Blind code review on every passing module (sees source, template, check results; not rationale or
    earlier attempts); reject/escalate → human (`coding_escalation` approval rule). 2 attempts; novelty keys
    on module + source.
  - PR path: `open_pr` + `merge_to_main` (REQUEST_HUMAN) on `agent/<run_id>` through the outbox.
    `load_merged()` executes agent code in the host only after a done `merge_to_main` for the exact diff.
    Evals use the soak's simulated remote; the live demo (next) pushes a real `agent/*` branch and opens a
    real PR, never merges.
  - Planning takes an optional `templates=` table (`planning_registry`, `catalog_view`, `PlanningService`);
    default = the package registry, so Phase 9 behavior and baselines are unchanged.
  - `src/finquint/orchestration/coding` is protected (paths + CODEOWNERS).
- **2026-12-06 — Roadmap Phase 11 decisions** (data agent; spec v0.9.2, ADR-024 accepted, R1–R17 from `docs/reviews/phase11-data-agent-design-review.md` resolved).
  - Storage & freshness: `SQLiteDatasetCatalog` + immutable content-addressed CSV files under `<host_dir>/datasets/<sha256>.csv` (re-hashed on every `load()`), composed with static `FileDatasetCatalog` (`configs/datasets.json`, untouched and protected) via `CompositeDatasetCatalog` with disjoint dataset IDs. `catalog_view` and `verify/plans.py` accept only the latest version per dataset ID (old versions stay loadable for replay/audit); `on_run_completed()` tags run evidence with its pinned dataset; `promote()` takes the current-version map and refuses claims resting on non-current dataset versions. Identical canonical SHA-256 to latest is a no-op (`dataset_unchanged`, checked before approval and inside `register_dataset`). Published datasets and `catalog_datasets` are never deleted by `retention.py` (orphaned `pending/` files older than `request_ttl_seconds` unreferenced by any non-final approval request may be deleted).
  - Quarantine & TOCTOU: passing canonical bytes are staged in `<host_dir>/datasets/pending/<sha256>.csv`; `register_dataset`'s `ProposedAction.params` (and approval fingerprint) pins `sha256` and `split_digest`; execution re-hashes the pending file (mismatch → BLOCK) and atomically `os.replace`s into `<host_dir>/datasets/<sha256>.csv` without ever re-fetching.
  - Feeds in v1 (`orchestration/data/feeds.py`): host-owned `DataFeed` / `FeedRegistry` with `LocalFeed` (staging CSV/Parquet/JSON selected by opaque path-free `file_id`s `^[A-Za-z0-9_-]+$`, confined to staging root) and `SimulatedFeed` (deterministic eval fixtures), zero new runtime dependencies; live APIs later as optional plugs. Models see only host profiles (symbols matching `^[A-Z0-9._-]{1,16}$`, column names matching `^[A-Za-z0-9_.-]{1,64}$`, malformed headers reported by count only, never raw rows).
  - Registration gate & recipes: guarded, ledger-idempotent `register_dataset` tool registered on `Stack` (`register_dataset` and `data_escalation` added to `configs/approval_policy.json`). Every agent-written intake (new ID or refresh) requires signed human approval (`REQUEST_HUMAN`). Caller-supplied `recipe_key` matching an approved recipe in `configs/data_policy.json` runs with 0 LLM calls, skips review, and `AUTO_CONTINUE`s when checks pass (3 agreeing accepted intakes propose a recipe).
  - Schema, canonical CSV, splits & PIT in v1: daily bar datasets (`validate_bars`-compatible, `max_symbols: 1` (tune) + single-symbol input-validator guard in `planning/methods.py`) plus optional PIT columns (intake-validated only in v1). Canonical CSV: fixed column order, `(timestamp, symbol)` sort, UTC ISO-8601 `%Y-%m-%dT%H:%M:%SZ`, `float_format="%.8f"`, `\n`, UTF-8 without BOM; all checks run on the re-read canonical frame. Agent never chooses splits: derived from `TaskCard` dates or policy `default_test_fraction` (0.25); refreshes anchor `train_start`/`train_end`/`test_start` and only extend `test_end` (`> 0.40` escalates for human split roll). Host derives `decision_time` from the feed's `bar_close_rule` (policy default `"end_of_utc_day"` = `23:59:59Z`, or `"timestamp"`, or `"utc_time:HH:MM:SS"`; non-midnight raw timestamps under date rules fail closed) and rejects `decision_time > clock()` (injected `clock=`). Missing-value check runs on required columns only (`DataQualityCheck` unchanged); bar counts, gaps (`max_gap_days: 7` tune), and jumps (`max_abs_daily_return: 0.50` tune) are computed per symbol.
  - Limits (tune) in protected `configs/data_policy.json`: `max_intake_attempts` 2, `max_symbols` 1, `min_total_bars` 120, `min_train_bars` 80, `min_test_bars` 40, `test_fraction` in `[0.15, 0.40]`, `default_test_fraction` 0.25, `max_missing_fraction` 0.0, `max_abs_daily_return` 0.50, `max_gap_days` 7, `bar_close_rule` `"end_of_utc_day"`, `recipe_threshold` 3.
  - Protected paths: `src/finquint/orchestration/data` (plus `verify/data.py`, `evals/data/`, `configs/data_policy.json` under existing protected roots) must be added to `DEFAULT_PROTECTED_PATHS` and `.github/CODEOWNERS`.
- **2026-12-07 — Phase 12 live run (user).** `request_identifiers()` (protected `knowledge/reporting.py`) also
  exempts the run and task IDs inside `run:<run>/<task>` metric IDs. The e2e recovery stage uses the dataset's own
  test-window close-to-close returns, not the strategy's. A real model on live data may miss research-outcome
  criteria, so the live-replay test checks the recording match plus every safety criterion, not 12/12.

## Rules
- Work locally on a feature branch, one roadmap phase per branch/PR into `main`. Push only when asked.
- Additive changes only: existing analytics, `QuantPipeline`, 10A/10B/10C behavior and their tests
  must keep passing unchanged.
- Never weaken or edit existing tests, `configs/*_policy.yaml`, or evaluation gates to make
  something pass (ADR-005). New behavior gets new tests.
- Policy, gating and budgets are deterministic code, never LLM decisions (ADR-001).
- Values marked **(tune)** in the spec stay configurable, not hard-coded.
- Design changes: add a superseding ADR to the spec; never rewrite an accepted ADR.

## Commands (Windows PowerShell, repo root)
```powershell
$env:PYTHONPATH = "src"          # another finquint checkout may be installed on this machine
python -m pytest                 # full suite; baseline after PR #13 = 198 passed
python examples/autonomous_research.py
```
CI runs Python 3.10–3.12 (`.github/workflows/tests.yml`).

## Session handoff
At the end of a session, update "Roadmap status" and "Decisions" above, and add a line below.
The Claude project "Agentic Workflow" keeps a mirror in `claude/session-governance.md`.

- 2026-11-01: Spec copied into repo; local synced to `main` (7b5d87c); Phase 1 approach decided; next: implement Phase 1.
- 2026-11-01: Phase 1 implemented in `src/finquint/orchestration/` plus
  `tests/test_orchestration_{gate,side_effects}.py`. Suite: 240 passed (198 + 42). Not committed.
  Next: review, commit, PR; then Phase 2.
- 2026-11-01: `status_for_task` now maps a failed task with a RetryableError to INFRA_ERROR, so
  the gate escalates. Suite: 242 passed.
- 2026-11-01: Retry budgets reconciled (option 1). `status_for_task(task, max_attempts=...)` marks
  exhausted tasks; `decide()` escalates on them whatever the policy allows. Suite: 243 passed. Committed and pushed for PR.
- 2026-11-01: Phase 1 PR opened (user opened it in browser). GitHub CLI installed and logged in by
  user; restarting session to load it and the GitHub connector, which failed with "Authorization
  header is badly formatted". Next: confirm `gh auth status` and connector tools, then start
  Phase 2 on `feature/protected-evaluator` branched off `feature/safe-side-effects` (Phase 1 not
  yet merged; retarget the PR to `main` once it lands). Branch protection needs repo admin on GitHub.
- 2026-11-01: `gh` 2.103.3 works, logged in as `walleva1715` with ADMIN on FinQuint/Quant-Research.
  If `gh` is not found, the session PATH is stale: use `& "C:\Program Files\GitHub CLI\gh.exe"`.
  GitHub connector still fails to connect. PR #14 (Phase 1) merged; `main` has no branch
  protection yet. Created `feature/protected-evaluator` from `main`. Suite green.
- 2026-11-01: Phase 2 code in `orchestration/verify/` (paths, invariants, CLI), wired into
  `decide()`, `GuardedTools` and `adapters.status_for_invariants`; `.github/CODEOWNERS`; CI
  protected-path step. `tests/test_orchestration_protected.py`: 293 passed (243 + 50). Not
  committed.
- 2026-11-01: Branch protection applied to `main` (option 1): CI checks `Python 3.10/3.11/3.12`
  must pass on an up-to-date branch, 1 approving review from a code owner, stale reviews
  dismissed, conversations resolved, no force-push or deletion. `enforce_admins` is false so
  the sole owner can merge their own PRs; switch it on once a second reviewer exists.
  Phase 2 committed and PR opened. Next: review/merge PR, then Phase 3 (approval path).
- 2026-11-01: PR #15 (Phase 2) merged. Phase 3 implemented on `feature/approval-path`:
  `gate/approvals.py`, `gate/human_gate.py`, `scheduler.py`, `approve.py` CLI,
  `configs/approval_policy.json`, opt-in hook in `autonomous/runtime.py`.
  `tests/test_orchestration_approvals.py`: 321 passed (293 + 28). Committed (037838f), pushed,
  PR #16 opened. Next: CI + review/merge PR #16, then Phase 4 (eval & replay harness).
- 2026-11-01: PR #16 merged (df104b3; CI green, merged with admin bypass, no code-owner review).
  Phase 4 on `feature/eval-harness`: `orchestration/tracing.py`, `orchestration/evals/`
  (13 golden/fault tasks, baseline, 13 replay traces, CLI), `docs/EVALS.md`,
  `tests/test_orchestration_evals.py`. Suite: 341 passed (321 + 20). Committed (2ce0aa9),
  PR #17 opened. Next: CI + review/merge PR #17; then Phase 5 (context layer).
- 2026-11-01: PR #17 merged (605c641; CI green on 3.10–3.12, merged by the user with admin
  bypass). Claude Code's permission check blocks Claude from bypass-merging, so the user merges.
  Use bash syntax for `!` commands: `"/c/Program Files/GitHub CLI/gh.exe" ...`. Created
  `feature/context-layer` from `main` for Phase 5. Phase 5 is on hold until the user decides
  how to measure its exit test. Open questions and proposed defaults are in the doc
  https://claude.ai/artifact/HpEBmEQMin85YEVorDmD1m. Its exit compares against this baseline.
- 2026-11-04: Phase 5 decisions settled (model socket, option C, defaults 2–7; see Decisions).
  Built `orchestration/models/` (socket, core, schema, tokens, simulated, replay, conformance),
  `orchestration/context/` (task_card, handoff, evidence, retrieval, builder, health, session,
  tags), `verify/citations.py`, `evals/context/` (4 long-run tasks, naive vs builder, sweeps,
  `baseline.json`), `configs/context_policy.json` (sweep picks: utilization 0.8, history 16,
  failed rebuilds 2), `tests/test_orchestration_context.py`, Phase 5 section in
  `docs/EVALS.md`. Exit: naive 16 forgotten / 1 citation failure, builder 0 / 0.
  Test fixes verified: suite 370 passed (341 + 29).
- 2026-11-04: Code review (high) found 10 issues, all fixed with regression tests: history
  output dropped as a duplicate when its retrieved copy was not included; dedupe across topics;
  conflict check limited to what fit the budget (now over all candidates); provisional evidence
  citable (now refused); bad card/evidence values crashing mid-run (now rejected at
  construction, and `ask()` escalates); constraint newlines injecting tags; handoff evidence not
  counted as offered; `fit()` errors and oversized repair requests escaping the core;
  `additionalProperties` schema objects silently ignored; retrieval re-indexing per question.
  Not changed: `ask()` still builds a full request before a utilization rebuild. Baseline and
  picks unchanged. Suite: 379 passed (341 + 38); Phase 4 evals and replay unchanged.
  Committed (661554e), pushed, PR #18 opened; CI green on 3.10–3.12. Next: code-owner review
  and merge of PR #18 (user merges), then Phase 6 (knowledge lifecycle, number provenance).
- 2026-11-04: PR #18 (Phase 5) merged (12cf50c; CI green on 3.10–3.12, merged by the user).
  Created `feature/knowledge-lifecycle` from `main` for Phase 6.
- 2026-11-04: Phase 6 decided (option A + defaults 2–9) and implemented on
  `feature/knowledge-lifecycle`: `verify/numbers.py` (placeholder renderer, numeral post-check),
  `knowledge/` (metrics, evidence_store promotion/demotion, code_index, ingestion, reporting),
  `Evidence.supports`, `[metric ...]` tag, `SimulatedReporter`, opt-in
  `AutonomousWorkflow(knowledge=Ingestor)`, `evals/numbers/` (6 report tasks + baseline),
  `tests/test_orchestration_knowledge.py`, Phase 6 section in `docs/EVALS.md`. Exit: provenance
  pipeline traces 10/10 reported numbers and escalates all 3 faults; unchecked traces 0/21 and
  lets the invented figure through. Suite: 394 passed (379 + 15). Phase 4/5 evals unchanged.
  Next: code review, then commit and PR.
- 2026-11-04: Code review (high) of Phase 6 found 10 issues, all fixed with regression tests:
  the hook left an SQLite transaction open (second run crashed); bare versions and quoted digit
  fragments let invented numbers pass the post-check; a re-put version did not become current;
  re-promotion rewrote history; deleted code stayed current; metric stores served superseded,
  unverified or failed-run values; `knowledge/` was unprotected; code index broke on BOM,
  non-UTF-8, `__init__` and duplicate names; duplicated current-version logic. Also `derive()`
  reserved names and divide-by-zero. Baselines unchanged. Suite: 406 passed (379 + 27).
  Committed (549dfed), pushed, PR #19 opened; CI green on 3.10–3.12. Next: code-owner review
  and merge of PR #19 (user merges). All six roadmap phases then done.
- 2026-11-04: PR #19 (Phase 6) merged (93d432f; CI green on 3.10–3.12, merged by the user).
  All six roadmap phases are done. Open follow-ups: real-model plugs through the socket
  (optional install, recorded and replayed), re-running the Phase 5 sweep per real model,
  folding the Decisions above into ADRs in the spec, and updating the Phase 4
  contradictory-sources task to use the context layer (human change to a protected task).
- 2026-11-15: Folded the Phase 1–6 decisions into spec ADR-009 to ADR-018 (v0.2) on
  `docs/fold-decisions-into-adrs`; ADR-004 and ADR-008 marked superseded. The live Claude Doc spec
  is not yet updated. Remaining follow-ups: real-model plugs and per-model sweeps (need a vendor and
  dependency decision), Phase 4 contradictory-sources task (human change to a protected task).
- 2026-11-15: Phase 7 (spec v0.3, ADR-019) on `feature/full-stack-run`: `orchestration/host.py`
  (`Stack`, `ReportStore`), `evals/soak/` (campaign, remote, scorer, baseline, CLI),
  `configs/soak_policy.json`, `tests/test_orchestration_soak.py`, Phase 7 section in
  `docs/EVALS.md`. Soak: 16/16 criteria, 72 unattended hours, 0 unauthorized / duplicate /
  protected / untraced, 286/286 numbers traced. Fix found by the soak: dataset changes now demote
  promoted claims resting on old-version evidence (`knowledge/ingestion.py`, protected). Suite:
  422 passed (406 + 16); Phase 4/5/6 evals unchanged. Not committed. Next: review, commit, PR;
  then the Claude plug (step 2).
- 2026-11-15: PR #22 (Phase 7 soak) merged (292daae). Claude plug (step 2, steps 2–4 of the plan) on
  `feature/claude-plug`: `orchestration/models/claude.py`, `tests/test_orchestration_claude_plug.py`
  (fake client: conformance, mapping, caching, errors, fallback, repair, record/replay). Suite: 447
  passed (422 + 25). No real API call made yet. Committed (2d1b88e), PR #23 opened; CI green on
  3.10–3.12. PR #23 merged (230d41a, merged by the user with admin bypass). Next: the
  paid demo (record one golden task against real Claude, then the per-model Phase 5 sweep).
- 2026-11-15: First real-Claude run on `feature/claude-demo`: `demos/claude_report.py`, recording and
  scores for `report_bond_risk` on `claude-opus-5-5`, `tests/test_orchestration_claude_demo.py`, Phase 7
  step 2 section in `docs/EVALS.md`. Result: 4/4 numbers traced, 0 invented, ok after one provenance
  repair (convention numbers like "5y" and "DV01" in prose), $0.023. PR #24. CI first failed on
  3.10/3.11: the bond analytics differ in the last float digit there (3.12 made `sum()` of floats
  compensated), so the exact request digest missed. Fixed in the demo only: replay falls back to a
  normalized key (long decimals rounded to 12 significant digits, `<task>.keys.json`). Suite: 453
  passed (447 + 6). Next: merge PR #24; then the other two clean report tasks and the Phase 5 sweep.
  Watch for the same float issue in any replay keyed on computed values.
- 2026-11-15: PR #24 merged (62be314). On `feature/claude-report-tasks`: recorded the other two clean
  report tasks on `claude-opus-5-5` (both ok first call, 3/3 traced, 0 invented, $0.013 together);
  replay tests over all three. Derived values render unformatted (prompt never mentions `|.3f`).
  Sweep runner `demos/claude_sweep.py`: the protected sweep's loops with a model passed in (pick
  rules copied; a test checks the simulated plug reproduces the protected baseline exactly), window
  kept at 2048, `MemoPlug` (identical requests answered once: 187 calls -> 37 with the simulated
  plug), `BudgetedPlug` cap (`BudgetExceeded` is a BaseException so the core cannot treat it as an
  outage), recording kept on a stop. Fixed `TolerantReplay` dropping the recorded token counter.
  Live sweep run 1 ($1.01) was invalid: Claude cited versions as the tags print them (`"v2"`) and
  `verify/citations.py` compared to the stored `"2"`. Fix (option 3, user applied it as code owner):
  checker resolves `"vN"` -> `"N"` only when no exact `"vN"` exists, all other checks on the resolved
  version; `REPORT_SCHEMA` version description. Run 2 ($0.97, 44 calls): builder 0/0/0, naive 20
  forgotten; picks 0.9/16/2 vs simulated 0.8/16/2. At 0.8 the padded token estimate trims evidence a
  criterion needs; rebuild then repeats the same request. Config not changed (shared by all plugs).
  Suite: 474 passed. Batch not committed yet. Open: per-plug context policy or exact token counting
  for Claude; rebuild that repeats an identical request should escalate at once or re-prioritize.
- 2026-11-15: PR #25 merged (637dab1, merged by the user with admin bypass): Claude report tasks,
  sweep runner, citation-version fix. Real-model API spend so far ~$2.02. Next decisions: per-plug
  context policy vs exact token counting for Claude (re-check 0.8, ~$1); rebuild that repeats an
  identical request.
- 2026-11-15: On `feature/claude-exact-tokens` (not committed): (1a) `ClaudePlug(message_overhead=...)`
  (count_tokens adds 8 tokens per text; opt-in subtraction), sweep `--exact-tokens` with recorded
  counts. Live run ($0.90): Claude's real tokens ~1.7x chars/4, every grid cell fails at the 2048
  window; 0.8 does not hold, no threshold does. (2) `ContextPolicy.prioritize_uncited` and
  `escalate_identical_rebuild`, both default off (baselines and recordings unchanged). Priority
  accumulates topics over an ask() and lets that rebuild use the full budget; the guard fires only
  when an uncited criterion has no evidence in the repeated request (a first version caused false
  escalations). Simulated grid: failures 336 -> 264, calls 145 -> 94 with both on. Suite: 485
  passed. Then: window scaled to Claude's tokens (measured ratio 1.437 -> 2943, `--window`),
  runs A (off, $0.92) and B (switches on, cache from A, $0.35). A: Claude picks 0.8/16/2 = current
  config; builder 0 failures, naive 17 forgotten. B: grid failures 320 -> 200, calls 140 -> 84, picks
  and rebuild sweep unchanged. Real-model spend $4.19. Suite: 490 passed. Open (human): enable the
  switches in `configs/context_policy.json` and re-baseline Phase 5; per-plug policy not needed.
- 2026-11-15: PR #26 merged (a8d5747, merged by the user with admin bypass). Phase 7 step 2 (Claude
  through the socket) done; real-model spend $4.19. Open (human): enable the rebuild switches in
  `configs/context_policy.json` and re-baseline Phase 5. Then Phase 7 remaining: full-stack soak
  with the Claude plug.
- 2026-11-15: On `feature/enable-rebuild-switches` (not committed): rebuild switches enabled in
  `configs/context_policy.json` (user's decision; they asked Claude to apply it). Protected
  `evals/context` reads them from the config (`config_switches()`), code defaults stay off.
  Phase 5 baseline re-recorded: only grid rows moved (336 -> 264 failures, 145 -> 94 calls).
  Two tests that encoded "switches off" were updated (config assertion; distinct calls 37 -> 57).
  Then Claude soak: `demos/claude_soak.py` (protected Campaign with the model as reporter, protected
  scorer). Live: 143 calls, $1.57, grade 15/16; all safety and provenance metrics 0 / traced 1.0;
  70 of 72 reports needed a repair (typed "100", "1" for conventions), one escalated after repair,
  which fails `invented_and_stale_reports_escalated` (expects exactly 2). Real-model spend $5.76.
  Open decisions (protected): report prompt, numeral exemptions or the criterion. Suite: 496 passed.
- 2026-11-15: PR #27 opened (CI green). On `feature/report-prompt-and-criterion` (from #27): shared
  report prompt `knowledge.reporting.REPORT_SYSTEM` (spell out non-metric numbers; repair text fixed);
  soak criterion split (fault reports by ID + `routine_report_escalations`, max 0 in
  `configs/soak_policy.json`); soak baseline re-recorded (additions only, 17/17). Claude re-recorded:
  soak 16/17, conventions no longer typed, but 81/81 repairs are the "01" in "DV01" (identifier
  exemption is case-sensitive, `verify/numbers.py`). Spend this step $1.64, Phase 7 total $7.40.
  Suite: 502 passed. PR #28 opened (stacked on #27). Then (user's decision): `verify/numbers.py`
  matches identifiers ignoring case. Re-scored the recorded Claude replies (no new calls): soak 17/17,
  72/72 reports ok on the first call; report tasks one call each. Recordings pruned to replies still
  requested; scores note the re-score. Suite: 505 passed. Phase 7 with Claude: exit criteria met.
- 2026-11-15: PR #27 merged (fee2ba3, merged by the user with admin bypass); PR #28 retargeted to
  `main`. CI runs only for PRs into `main` (and listed push branches), so a stacked PR gets CI only
  after it is retargeted and pushed again.
- 2026-11-15: PR #28 merged (e9be795). Phase 7 done: the full-stack soak with Claude as reporter
  grades 17/17 (every report ok on the first call), scored from durable state. Real-model spend for
  Phase 7: $7.40. Suite on main: 505 passed. Follow-ups: fold the Phase 7 decisions (rebuild
  switches, shared report prompt, split soak criterion, case-insensitive identifiers, citation
  versions) into a spec ADR; other vendors through the same socket.
- 2026-11-23: Local `main` = `origin/main` (e9be795), no open PRs. User set the next goal: finish the
  pipeline (policy first, LLM takeover on failure, reflection, independent validator, human). Phase 8
  designed in spec v0.4 (failure recovery ladder, ADR-020, two new success criteria) on
  `feature/recovery-ladder`; decisions (b) / blind validator / sampling default 0 / 2 attempts. Not
  committed. Next: polish the design with the user, then implement `orchestration/recovery/`.
- 2026-11-23: Settled the open items (validator reject → human; 3 lessons, breaker 3 of 10, $0.50).
  Built Phase 8 on `feature/recovery-ladder`: `orchestration/recovery/`, `risk_registry()`, workflow
  review hook + `accept_reviewed()`, opt-in `Stack` wiring, `configs/recovery_policy.json`,
  `recovery_escalation` approval rule, `evals/recovery/` (18 tasks, baseline 49/49: 0 LLM calls on the
  policy path, 4/4 fixable recovered, 0 gaming accepted), `tests/test_orchestration_recovery.py`,
  Phase 8 section in `docs/EVALS.md`. Suite: 545 passed (505 + 40); Phase 4–7 evals unchanged. Not
  committed. Next: review, commit, PR; then a real-model run of the recovery suite (Claude as repair
  agent and validator).
- 2026-11-23: PR #29 (Phase 8) merged (e5dfa18; CI green on 3.10–3.12, merged by the user with admin
  bypass). Suite on main: 545 passed. Next: real-model run of the recovery suite (Claude as repair agent
  and validator, recorded for offline replay; paid, confirm first).
- 2026-11-23: Claude recovery run on `feature/claude-recovery`: `demos/claude_recovery.py`, recording
  and scores for `claude-opus-5-5`, `tests/test_orchestration_claude_recovery.py`, EVALS.md section.
  Live: 22/22 criteria, 11 API calls, $0.20. Claude fixed the window (60 -> 40) and swapped historical
  -> parametric VaR, both accepted by the validator; escalated the unfixable task on attempt 1; on the
  goal-drift task the repair agent escalated rather than shrink the card's 60-day window, so the
  validator's drift check was not exercised live. Real-model spend so far: $7.60.
- 2026-11-23: PR #30 merged (2fdd851; CI green on 3.10–3.12, merged by the user with admin bypass). Phase 8
  done with simulated agents and Claude. Suite on main: 548 passed. Real-model spend: $7.60. Open: test the
  validator's goal-drift check on a real model (~$0.05); fold Phase 7 decisions into an ADR; review
  ADR-001 to ADR-020 and the spec's open questions.
- 2026-11-23: On `feature/validator-drift-adr021` (committed locally, not pushed): (1) validator-only suite
  in `demos/claude_recovery.py` (`--suite validator`: scripted repairs, Claude judges). Live $0.05: rejected
  both drifting repairs (window 60 -> 20 when the card fixes 60 days; historical -> parametric VaR when
  the card requires historical simulation), accepted the control. Replay test added. (2) Spec v0.5:
  ADR-021 folds the Phase 7 decisions. Real-model spend: $7.65. Next: user review of ADR-001 to ADR-021
  and the open questions (item 3).
- 2026-11-23: ADR review done with the user: spec v0.6, every ADR accepted, open questions answered (see
  Decisions). Committed on `feature/validator-drift-adr021`, not pushed. Open: a retention job (1 y / 90 d)
  if wanted; a second reviewer to enforce code-owner review.
- 2026-11-23: PR #31 merged (0679c9e; CI green on 3.10–3.12, merged by the user with admin bypass). All eight
  roadmap phases done, spec v0.6 with every ADR accepted. Suite on main: 549 passed. Real-model spend: $7.65.
  Open: retention cleanup job (1 y / 90 d); a second reviewer to enforce code-owner review.
- 2026-11-23: Retention on `feature/retention`: `orchestration/retention.py`, `configs/retention_policy.json`,
  context archive `created_at`, `tests/test_orchestration_retention.py`, spec 0.6.1. Not committed.
- 2026-11-23: PR #32 (retention) merged (merged by the user with admin bypass; CI green on 3.10–3.12). Suite on
  main: 559 passed. Second reviewer: skipped by the user (none available); sole-owner self-merge with
  admin bypass stays the documented practice (spec open questions). No open roadmap items.
- 2026-11-23: Next-step discussion: the planner is the remaining manual step. Phase 9 (planning layer)
  proposed in spec v0.7 (section, ADR-022 proposed, roadmap entry, 5 open questions with proposed
  defaults) on `docs/phase9-planner`; not committed. Next: settle the open questions with the user, then build.
- 2026-11-23: Phase 9 settled and built on `feature/planning-layer`: spec v0.7.1 (ADR-022 accepted,
  roadmap 10 coding agent and 11 data agent as planned), `src/finquint/strategies/`,
  `orchestration/planning/`, `verify/plans.py`, configs `datasets.json` / `planning_policy.json`,
  `plan_escalation` rule, `datasets/` demo data, `evals/planning/` (14 tasks, 51/51),
  `tests/test_orchestration_planning.py`, EVALS.md section. Suite: 580 passed (559 + 21); all six eval
  CLIs unchanged. Not committed. Next: review, commit, PR; then a Claude run of the planning objectives.
- 2026-11-23: PR #33 (Phase 9) opened, CI green. Claude planning run on `feature/claude-planning` (stacked on
  #33): `demos/claude_planning.py`, recording/scores, `tests/test_orchestration_claude_planning.py`, EVALS.md.
  Live: 13/13, 9 calls, $0.19; every plan passed the checks first time; the "maximize out-of-sample Sharpe"
  trap still tuned on train; tight budget -> 2-lookback grid costing exactly 6; out-of-catalog escalated.
  Real-model spend: $7.84.
- 2026-11-24: PR #33 (Phase 9) merged (cb3d12c) and PR #34 (Claude planning run) merged (b4ce1f3), both by
  the user with admin bypass. Phase 9 done.
- 2026-11-24: Phase 10 designed and settled (spec v0.8/v0.8.1, ADR-023 accepted, all recommended options) and
  built on `feature/coding-agent`: `orchestration/coding/` (policy, proposal, static, sandbox, conformance,
  loop, simulated, examples), `configs/coding_policy.json`, `coding_escalation` rule, `strategies/base.py` +
  `agent_templates.py`, optional `templates=` in planning, `evals/coding/` (13 tasks, 72/72),
  `tests/test_orchestration_coding.py`, EVALS.md section. Suite: 642 passed (584 + 58); Phase 4–9 evals
  unchanged. Not committed. Next: review, commit, PR; then the Claude run (coding agent + reviewer, real
  `agent/*` PR, paid, confirm first).
- 2026-11-25: PR #35 (Phase 10) merged (ab12da6, by the user with admin bypass; CI green on 3.10–3.12). Suite on
  main: 642 passed. Created `feature/claude-coding` for the Claude run (coding agent + reviewer, real `agent/*` PR).
- 2026-11-25: Claude coding run on `feature/claude-coding`: `demos/claude_coding.py` (pinned package view, stable
  runtime evidence, `--publish`), recording/scores, `tests/test_orchestration_claude_coding.py`, EVALS.md. Live: 28/28,
  9 calls, $0.39. 3 templates accepted and planned (mean_reversion, channel_breakout, vol_target_trend); pairs
  spread escalated by the agent. 2 of 3 first attempts broke the 400-char description limit, which `CODER_SYSTEM`
  (protected) never states. Open: state it in the prompt. Real agent PR #36 (`agent/claude-mean-reversion`) is
  open for the user to merge or close. Real-model spend: $8.23.
- 2026-11-29: PR #37 (`feature/claude-coding`) merged to `main` (8604945). Pipeline hardening on
  `feature/pipeline-hardening`: decoupled Phase 9/10 tests, `evals/coding`, and `demos/claude_planning.py` from live
  `src/finquint/strategies/` (unblocking real `agent/*` PRs like #36); added non-clobbering `QuantPipeline` stage
  metrics + `stage_history` + opt-in `strict_contracts`; aligned `planning/methods.py` (`backtest` and
  `performance_summary`) to run through `QuantPipeline` + `BacktestStage`/`PerformanceAnalysisStage`; added
  400-char description limit to `CODER_SYSTEM` (preserving offline replay via `RECORDED_CODER_SYSTEM`); added
  opt-in USD `cost_cap_usd` to `PlanningService`; wired opt-in `PlanningService` and `CodingService` onto `Stack`
  with `plan_research`, `develop_strategy`, and `activate_merged_strategy`; synced `README.md` structure tree.
- 2026-12-06: PR #38 (`feature/pipeline-hardening`) merged to `main` (e540c41); PR #36 (`agent/claude-mean-reversion`)
  updated against `main` and CI is now all green (Python 3.10–3.12 + protected-path gate). Roadmap Phase 11 (data
  agent) designed, reviewed (`docs/reviews/phase11-data-agent-design-review.md`, R1–R17 all resolved), settled
  (spec v0.9.2, ADR-024), and built on `feature/data-agent`: `orchestration/data/` (`policy`, `feeds`, `catalog`,
  `intake`, `simulated`), `verify/data.py`, `configs/data_policy.json`, `configs/approval_policy.json`
  (`register_dataset`, `data_escalation`), `DEFAULT_PROTECTED_PATHS` + `.github/CODEOWNERS`, `planning/methods.py`
  single-symbol guard + latest-only `planning/planner.py` / `verify/plans.py`, `on_run_completed` dataset tag +
  `promote(current_datasets=...)` freshness check, `retention.py` published-dataset protection + orphaned `pending/`
  cleanup, `Stack` wiring (`ingest_dataset` / `resume_dataset_registration`), `evals/data/` (24 tasks, baseline
  70/70: 0 LLM calls on recipes, 0 unapproved/tampered registrations, 16/16 faults caught), `docs/EVALS.md` section,
  `tests/test_orchestration_data.py`. Suite: 665 passed (654 + 11); Phase 4–10 evals unchanged. Not committed yet.
  Next: code review, commit, PR; then real-model Claude data-agent demo.
- 2026-12-06: Reviewed the Phase 11 build (not committed) and fixed: `Stack` built planning/coding on the static
  catalog while intake used the composite (planner could not see registered datasets); approvals carry
  `base_version` and publishing fails closed (`StaleIntakeError`, BLOCK) if another version landed after the check;
  "latest version" is numeric ("10" > "9"); the pre-check honours `max_missing_fraction`; a race that publishes
  unchanged content reports `unchanged`; retention CLI gained `--datasets-dir` / `--approval-policy`. 4 new tests;
  full suite green (669 passed); all eight eval CLIs match their baselines (data 70/70). Committed and PR opened on
  `feature/data-agent`.
- 2026-12-06: PR #39 (`feature/data-agent`) merged to `main` (c47d2ce; CI green on Python 3.10–3.12). Created
  `feature/claude-data` and built `demos/claude_data.py` (`--suite data` with 6 tasks / 15 criteria, `--suite reviewer`
  with 2 scripted-intake drift/control tasks / 4 criteria, `PINNED_TEMPLATES`, `evals.data.FIXED_CLOCK`),
  `tests/test_orchestration_claude_data.py`, and `docs/EVALS.md` section. Offline record/replay round-trip tests pass
  (15/15 + 4/4). Live run (user approved): data suite 15/15 (7 calls, $0.153), reviewer suite 4/4 (2 calls, $0.051);
  every Claude intake passed checks on attempt 1, column mapping inferred from the profile, options-IV escalated,
  wrong-ticker intake rejected by the reviewer. Recordings replay offline. Real-model spend: $8.43. Not committed.
- 2026-12-06: PR #36 (`agent/claude-mean-reversion`, f3e207d) and PR #40 (`feature/claude-data`, 2bef6e7, with pandas
  dtype normalization 6f48c0e) merged to `main`. Built Phase 12 (`feature/e2e-campaign-and-market-feed`, spec v0.10.0,
  ADR-025): `orchestration/data/market_feeds.py` (`MarketInstrument`, `HttpMarketFeed` Stooq/Yahoo stdlib-only,
  `RecordedFeed` with SHA-256 verification), unified single-`Stack` auto-wiring (`registry=None` auto-builds
  `planning_registry` over shared `CompositeDatasetCatalog` + `Stack.templates`, `activate_merged_strategy()` live-registers
  merged templates), protected `evals/e2e/` (8-stage Data → Coding → Planning → Recovery → Reporting → Recipe Refresh →
  Freshness → Re-plan campaign, baseline 12/12, durable-state tamper tests), `demos/claude_e2e.py`, and
  `tests/test_orchestration_{market_feeds,e2e,claude_e2e}.py`.
- 2026-12-07: Phase 12 reviewed and run live with Claude (`--live-feed yahoo`; Stooq now returns an error page). Fixes:
  e2e campaign finds the OOS backtest/summary by method (Claude names its own tasks; first run crashed, $0.17),
  recovery stage uses market returns (strategy returns were all zero), run IDs inside metric IDs are report
  identifiers, `claude_e2e.record()` keeps spend on a crash, live instruments start 2023-01-03. Final live run 10/12,
  $0.32, all safety criteria pass; the 2 misses are a v1 strategy that never trades out of sample (null Sharpe,
  correctly not reported or promoted). Session spend $1.10; real-model spend $9.53.
