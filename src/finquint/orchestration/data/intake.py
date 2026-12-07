"""Data agent intake loop (roadmap Phase 11, ADR-024, spec v0.9.2).

  caller recipe_key match -> host QuantPipeline -> checks -> quarantine -> AUTO_CONTINUE register
  otherwise -> Data agent -> host QuantPipeline -> checks -> quarantine -> blind review -> REQUEST_HUMAN register

DataService.ingest(card, recipe_key=None, card_split=None) is idempotent per card.run_id.
Every proposal, check result, review, approval request, and outcome is stored in data_* tables and
the audit log.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
import time

from finquint.autonomous import RetryableError
from finquint.autonomous.models import canonical, digest

from ..gate.decide import ActionStatus, CheckResult, GatePolicy, ProposedAction
from ..models.core import ModelEscalation, failed_model_calls
from ..models.socket import ModelRequest, Segment, SegmentRole
from ..recovery.agents import VALIDATOR_SCHEMA, verdict_problems
from ..scheduler import BranchStatus, Scheduler
from ..tools.registry import SideEffect, Tool
from ..verify.data import MAX_DESCRIPTION, check_intake
from ..verify.invariants import SplitManifest
from ..verify.paths import DEFAULT_PROTECTED_PATHS
from .catalog import CompositeDatasetCatalog, SQLiteDatasetCatalog, TamperedPendingError

REGISTER_DATASET = "register_dataset"
DATA_ESCALATION = "data_escalation"

DATA_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "dataset_id": {"type": "string", "minLength": 3},
        "feed_id": {"type": "string", "minLength": 1},
        "feed_params": {"type": "object"},
        "column_mapping": {"type": "object"},
        "symbols": {"type": "array", "items": {"type": "string"}},
        "description": {"type": "string", "minLength": 1},
        "rationale": {"type": "string", "minLength": 1},
        "escalate": {"type": "string", "description": "set only if the card cannot be met from approved feeds"},
    },
}

DATA_SYSTEM = f"""You are the data agent in a governed quant research pipeline. Turn the task card into a dataset intake proposal using only host-registered feeds. Deterministic host code fetches, normalizes, canonicalizes, checks, and quarantines the data; an independent reviewer inspects the host profile; a human approves registration.

Rules (checked by code; breaking a rule rejects the attempt):
- Choose only from the feed_id and opaque file_id / series_id entries listed in the Feed Catalog. Never invent paths, URLs, or credentials.
- dataset_id must be lowercase letters, digits, underscores or hyphens (3-40 chars) and must not collide with static catalog IDs.
- Provide feed_id, feed_params, optional column_mapping (mapping source columns to timestamp, symbol, open, close, and optional event_time / availability_time), optional symbols filter (at most {{max_symbols}} symbol(s)), a concise description (at most {MAX_DESCRIPTION} characters), and rationale.
- Do NOT propose split dates: the host derives and freezes the train/test split from the card or policy.
- If the card cannot be met from approved feeds, reply with "escalate" (a reason) and no dataset fields.

Reply with only JSON matching the output schema."""

DATA_REVIEW_SYSTEM = """You are the independent reviewer of dataset intakes in a governed quant research pipeline. The dataset has passed deterministic checks (scope, schema, bar quality, point-in-time & clock, per-symbol coverage/gaps/jumps, and frozen split discipline). Decide before registration whether this dataset matches the task card.

Look for goal drift: the wrong symbol, feed, universe, date horizon, or frequency than the card asks for; misleading descriptions; suspicious anomalies or filtering. You see only the host-computed profile and check results, never raw data rows or the data agent's reasoning.

Give one finding per acceptance criterion on the card (its ID, whether the dataset satisfies it, and why). verdict: "accept" only if every criterion is satisfied; "reject" if it does not match what the card asks; "escalate" if you cannot tell.

Reply with only JSON matching the output schema."""

_SCHEMA = """
CREATE TABLE IF NOT EXISTS data_runs (
    run_id TEXT PRIMARY KEY,
    recipe_key TEXT,
    source TEXT,
    status TEXT NOT NULL,
    reason TEXT NOT NULL,
    dataset_id TEXT,
    dataset_ref TEXT,
    sha256 TEXT,
    split_digest TEXT,
    branch TEXT,
    request_id TEXT,
    model_calls INTEGER NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS data_attempts (
    run_id TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    proposal TEXT,
    stage TEXT NOT NULL,
    problems TEXT NOT NULL,
    outcome TEXT NOT NULL,
    model TEXT,
    PRIMARY KEY (run_id, attempt)
);
CREATE TABLE IF NOT EXISTS data_reviews (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    verdict TEXT NOT NULL,
    reasons TEXT NOT NULL,
    findings TEXT NOT NULL,
    problems TEXT NOT NULL,
    model TEXT
);
CREATE TABLE IF NOT EXISTS data_intake_shapes (
    run_id TEXT PRIMARY KEY,
    intake_key TEXT NOT NULL,
    shape TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS data_recipe_proposals (
    intake_key TEXT NOT NULL,
    shape TEXT NOT NULL,
    intakes INTEGER NOT NULL,
    PRIMARY KEY (intake_key, shape)
);
"""


@dataclass(frozen=True)
class DataOutcome:
    """route: 'registered', 'awaiting_approval', 'unchanged', 'blocked', or 'escalated'."""
    route: str
    run_id: str
    reason: str
    source: str | None = None      # "recipe" or "agent"
    dataset_ref: str | None = None
    sha256: str | None = None
    model_calls: int = 0


def _passed(*_):
    return ActionStatus(CheckResult.PASSED, 0)


def _novelty_key(proposal):
    if not isinstance(proposal, dict):
        return None
    payload = [
        proposal.get("dataset_id"),
        proposal.get("feed_id"),
        proposal.get("feed_params"),
        proposal.get("column_mapping"),
        proposal.get("symbols"),
        proposal.get("description"),
    ]
    return sha256(canonical(payload).encode("utf-8")).hexdigest()


def _base_version(check):
    """Version of the dataset's latest entry when the intake was checked (None for a new ID)."""
    base = (check.profile or {}).get("refresh_of")
    return base.split("@", 1)[1] if base else None


def intake_shape(proposal, bar_close_rule):
    """Host-computed canonical intake key used for 3-agreeing recipe proposals (R2)."""
    return canonical({
        "dataset_id": proposal.get("dataset_id"),
        "feed_id": proposal.get("feed_id"),
        "feed_params": proposal.get("feed_params") or {},
        "column_mapping": proposal.get("column_mapping") or {},
        "symbols": proposal.get("symbols"),
        "description": proposal.get("description"),
        "bar_close_rule": bar_close_rule,
    })


def make_register_tool(catalog, ingestor, *, audit=None, clock=time.time):
    """Guarded, ledger-idempotent tool that publishes verified quarantine bytes (R3, R4)."""
    dynamic = catalog.dynamic if isinstance(catalog, CompositeDatasetCatalog) else catalog
    if not isinstance(dynamic, SQLiteDatasetCatalog):
        raise TypeError("make_register_tool requires SQLiteDatasetCatalog or CompositeDatasetCatalog")

    def handler(action, _key):
        params = action.params
        dataset_id = params["dataset_id"]
        if isinstance(catalog, CompositeDatasetCatalog) and catalog.is_static_id(dataset_id):
            raise PermissionError(f"dataset_id {dataset_id!r} collides with static catalog")
        split = SplitManifest.from_dict(params["split"])
        if split.digest() != params["split_digest"]:
            raise TamperedPendingError("split_digest does not match split payload")
        entry, created = dynamic.publish_pending(
            dataset_id,
            params["sha256"],
            split=split,
            symbols=params["symbols"],
            description=params["description"],
            feed_id=params["feed_id"],
            uri=params["uri"],
            raw_sha256=params["raw_sha256"],
            fetched_at=params["fetched_at"],
            bar_close_rule=params["bar_close_rule"],
            created_at=clock(),
            **({"base_version": params["base_version"]} if "base_version" in params else {}),
        )
        if not created:
            if audit is not None:
                with dynamic.db:
                    audit("dataset_unchanged", entry.dataset_id, {"ref": entry.ref, "sha256": entry.sha256})
            return {"status": "unchanged", "ref": entry.ref, "sha256": entry.sha256, "demoted": []}
        demoted = []
        if ingestor is not None:
            report = ingestor.on_dataset_version(entry.dataset_id, entry.version)
            demoted = [list(r) for r in report.demoted]
        if audit is not None:
            with dynamic.db:
                audit("dataset_registered", entry.dataset_id, {
                    "ref": entry.ref,
                    "sha256": entry.sha256,
                    "split_digest": split.digest(),
                    "demoted": len(demoted),
                })
        return {"status": "registered", "ref": entry.ref, "sha256": entry.sha256, "demoted": demoted}

    return Tool(
        name=REGISTER_DATASET,
        side_effect=SideEffect.IDEMPOTENT_WRITE,
        handler=handler,
    )


class DataService:
    """Governed dataset intake service (roadmap Phase 11, ADR-024)."""

    def __init__(
        self,
        stack,
        *,
        catalog,
        feeds,
        policy,
        agent=None,
        reviewer=None,
        clock=time.time,
    ):
        self.stack = stack
        self.catalog = catalog
        self.dynamic = catalog.dynamic if isinstance(catalog, CompositeDatasetCatalog) else catalog
        self.feeds = feeds
        self.policy = policy
        self.agent = agent
        self.reviewer = reviewer
        self.clock = clock
        self.db = stack.db
        self.audit = stack.audit
        self.db.executescript(_SCHEMA)
        self.db.commit()
        if REGISTER_DATASET not in stack.tool_registry.names():
            stack.tool_registry.register(
                make_register_tool(catalog, stack.ingestor, audit=stack.audit, clock=clock)
            )

    # --- state queries -------------------------------------------------------------------------

    def outcome(self, run_id):
        row = self.db.execute(
            "SELECT status, reason, source, dataset_ref, sha256, model_calls FROM data_runs WHERE run_id=?",
            (run_id,),
        ).fetchone()
        if row is None or row[0] == "open":
            return None
        return DataOutcome(row[0], run_id, row[1], row[2], row[3], row[4], row[5])

    def attempts(self, run_id):
        rows = self.db.execute(
            "SELECT attempt, proposal, stage, problems, outcome, model FROM data_attempts "
            "WHERE run_id=? ORDER BY attempt",
            (run_id,),
        ).fetchall()
        return [
            {
                "attempt": a,
                "proposal": json.loads(p) if p else None,
                "stage": st,
                "problems": json.loads(pr),
                "outcome": o,
                "model": m,
            }
            for a, p, st, pr, o, m in rows
        ]

    def reviews(self, run_id):
        rows = self.db.execute(
            "SELECT verdict, reasons, findings, problems, model FROM data_reviews WHERE run_id=? ORDER BY seq",
            (run_id,),
        ).fetchall()
        return [
            {
                "verdict": v,
                "reasons": json.loads(r),
                "findings": json.loads(f),
                "problems": json.loads(p),
                "model": m,
            }
            for v, r, f, p, m in rows
        ]

    def recipe_proposals(self):
        return [
            {"intake_key": k, "recipe": json.loads(s), "intakes": n}
            for k, s, n in self.db.execute(
                "SELECT intake_key, shape, intakes FROM data_recipe_proposals ORDER BY intake_key"
            )
        ]

    def _calls(self, run_id, n):
        with self.db:
            self.db.execute("UPDATE data_runs SET model_calls=model_calls+? WHERE run_id=?", (n, run_id))

    def _attempt(self, run_id, attempt, proposal, stage, problems, outcome, model):
        with self.db:
            self.db.execute(
                "INSERT INTO data_attempts VALUES (?,?,?,?,?,?,?)",
                (
                    run_id,
                    attempt,
                    None if proposal is None else canonical(proposal),
                    stage,
                    canonical(list(problems)),
                    outcome,
                    model,
                ),
            )
            self.audit(
                "data_attempt",
                run_id,
                {"attempt": attempt, "stage": stage, "outcome": outcome, "problems": list(problems)},
            )

    def _scheduler(self, run_id, *, human_required, evidence):
        policy = GatePolicy(
            allowed_actions=frozenset({REGISTER_DATASET}),
            human_required=frozenset({REGISTER_DATASET}) if human_required else frozenset(),
            protected_paths=DEFAULT_PROTECTED_PATHS,
        )
        return Scheduler(
            self.db,
            run_id=run_id,
            policy=policy,
            tools=self.stack.tools,
            authority=self.stack.authority,
            gate=self.stack.gate,
            status_for=_passed,
            evidence_for=lambda _action: evidence,
            audit=self.audit,
            tracer=self.stack.tracer,
        )

    def _register_action(self, card, proposal, check):
        params = {
            "dataset_id": proposal["dataset_id"],
            "sha256": check.sha256,
            "split_digest": check.split.digest(),
            "split": check.split.to_dict(),
            "symbols": list(check.symbols),
            "description": proposal["description"].strip(),
            "feed_id": proposal["feed_id"],
            "uri": check.uri,
            "raw_sha256": check.raw_sha256,
            "fetched_at": check.fetched_at,
            "bar_close_rule": check.bar_close_rule,
            # The version the checks, R3 comparison and anchored split were computed against; part
            # of the approval fingerprint, re-checked inside the publish transaction.
            "base_version": _base_version(check),
        }
        return ProposedAction(
            REGISTER_DATASET,
            f"dataset:{proposal['dataset_id']}",
            params,
            code_sha=card.code_sha,
        )

    # --- main intake flow ----------------------------------------------------------------------

    def ingest(self, card, *, recipe_key=None, card_split=None, intake_key=None):
        run_id = card.run_id
        done = self.outcome(run_id)
        if done is not None:
            return done
        if self.db.execute("SELECT 1 FROM data_runs WHERE run_id=?", (run_id,)).fetchone() is None:
            with self.db:
                self.db.execute(
                    "INSERT INTO data_runs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (run_id, recipe_key, None, "open", "", None, None, None, None, None, None, 0, self.clock()),
                )
                self.audit("data_started", run_id, {"recipe_key": recipe_key, "code_sha": card.code_sha})

        # Path 1: caller-supplied recipe_key matches a human-approved recipe (0 LLM calls, R2).
        recipe = self.policy.recipe(recipe_key)
        if recipe is not None:
            proposal = {
                "dataset_id": recipe["dataset_id"],
                "feed_id": recipe["feed_id"],
                "feed_params": dict(recipe.get("feed_params") or {}),
                "column_mapping": dict(recipe.get("column_mapping") or {}),
                "symbols": list(recipe["symbols"]) if recipe.get("symbols") is not None else None,
                "description": recipe["description"],
                "rationale": "human-approved intake recipe",
            }
            check = check_intake(
                proposal,
                feeds=self.feeds,
                catalog=self.catalog,
                policy=self.policy,
                card_split=card_split,
                clock=self.clock,
                bar_close_rule_override=recipe.get("bar_close_rule"),
            )
            self._attempt(
                run_id,
                1,
                proposal,
                check.stage,
                check.problems,
                "recipe" if check.passed else "rejected",
                None,
            )
            if not check.passed:
                return self._escalate(
                    run_id,
                    f"recipe {recipe_key} failed data checks: {'; '.join(check.problems)}",
                    {"recipe_key": recipe_key, "problems": list(check.problems)},
                    source="recipe",
                )
            return self._register(
                card,
                proposal,
                check,
                source="recipe",
                human_required=False,
                intake_key=intake_key,
            )

        # Path 2: agent-written intake (always blind-reviewed and REQUEST_HUMAN, R2).
        if self.agent is None:
            return self._escalate(run_id, "no data agent configured and no recipe matched", {}, source="agent")

        feed_view = self._feed_view()
        history, seen = [], {}
        for attempt in range(1, self.policy.max_intake_attempts + 1):
            request = self._agent_request(card, feed_view, history, attempt)
            try:
                result = self.agent.call(request)
            except ModelEscalation as exc:
                self._calls(run_id, failed_model_calls(self.agent, exc))
                self._attempt(run_id, attempt, None, "model", exc.errors, "model_escalated", exc.model)
                return self._escalate(run_id, f"data agent: {exc.reason}", {"attempts": history}, source="agent")
            except RetryableError as exc:
                return self._escalate(run_id, f"data agent unavailable: {exc}", {"attempts": history}, source="agent")
            self._calls(run_id, result.attempts)
            proposal = result.output
            if proposal.get("escalate"):
                self._attempt(run_id, attempt, proposal, "agent", (), "agent_escalated", result.model)
                return self._escalate(
                    run_id,
                    f"data agent escalated: {proposal['escalate']}",
                    {"attempts": history},
                    source="agent",
                )

            key = _novelty_key(proposal)
            if key is not None and key in seen:
                problems = (f"novelty: the proposal repeats attempt {seen[key]} unchanged",)
                self._attempt(run_id, attempt, proposal, "novelty", problems, "rejected", result.model)
                history.append({"attempt": attempt, "stage": "novelty", "problems": list(problems)})
                continue
            if key is not None:
                seen[key] = attempt

            check = check_intake(
                proposal,
                feeds=self.feeds,
                catalog=self.catalog,
                policy=self.policy,
                card_split=card_split,
                clock=self.clock,
            )
            self._attempt(
                run_id,
                attempt,
                proposal,
                check.stage,
                check.problems,
                "passed" if check.passed else "rejected",
                result.model,
            )
            if check.passed:
                # Short-circuit unchanged content before review/approval (R3).
                latest = self.catalog.latest_entry(proposal["dataset_id"])
                if latest is not None and latest.sha256 == check.sha256:
                    return self._unchanged(run_id, latest, source="agent")
                verdict = self._review(card, check)
                if verdict is not None:
                    return self._escalate(
                        run_id,
                        f"data review: {verdict}",
                        {"profile": check.profile, "attempts": history},
                        source="agent",
                    )
                return self._register(
                    card,
                    proposal,
                    check,
                    source="agent",
                    human_required=True,
                    intake_key=intake_key,
                )
            history.append({"attempt": attempt, "stage": check.stage, "problems": list(check.problems)})
        return self._escalate(
            run_id,
            f"no intake passed data checks in {self.policy.max_intake_attempts} attempts",
            {"attempts": history},
            source="agent",
        )

    def _feed_view(self):
        return {
            "feeds": self.feeds.describe(),
            "existing_datasets": [e.describe() for e in self.catalog.latest_entries()],
            "limits": {
                "max_symbols": self.policy.max_symbols,
                "min_total_bars": self.policy.min_total_bars,
                "min_train_bars": self.policy.min_train_bars,
                "min_test_bars": self.policy.min_test_bars,
                "test_fraction_range": [self.policy.min_test_fraction, self.policy.max_test_fraction],
                "max_gap_days": self.policy.max_gap_days,
                "max_abs_daily_return": self.policy.max_abs_daily_return,
            },
        }

    def _agent_request(self, card, feed_view, history, attempt):
        system = DATA_SYSTEM.format(max_symbols=self.policy.max_symbols)
        segments = [
            Segment(SegmentRole.SYSTEM, system, stable=True),
            Segment(SegmentRole.TASK_CARD, card.render(), stable=True, ids=card.criterion_ids),
            Segment(
                SegmentRole.HANDOFF,
                "Feed Catalog (JSON):\n" + json.dumps(feed_view, sort_keys=True, indent=1),
                stable=True,
            ),
        ]
        if history:
            segments.append(
                Segment(
                    SegmentRole.HANDOFF,
                    "Previous attempts (JSON):\n" + json.dumps(history, sort_keys=True, indent=1),
                )
            )
        segments.append(
            Segment(
                SegmentRole.VOLATILE,
                f"Intake attempt {attempt} of {self.policy.max_intake_attempts}. Propose the dataset intake.",
            )
        )
        return ModelRequest(card.run_id, f"{card.task_id}-data-{attempt}", tuple(segments), DATA_SCHEMA, max_output_tokens=2048)

    def _review_request(self, card, check):
        packet = {
            "mode": "data",
            "profile": check.profile,
            "existing_datasets": [e.describe() for e in self.catalog.latest_entries()],
            "checks": {"scope": "passed", "schema": "passed", "quality": "passed", "pit": "passed",
                       "anomaly": "passed", "split": "passed"},
        }
        return ModelRequest(
            card.run_id,
            f"{card.task_id}-data-review",
            (
                Segment(SegmentRole.SYSTEM, DATA_REVIEW_SYSTEM, stable=True),
                Segment(SegmentRole.TASK_CARD, card.render(), stable=True, ids=card.criterion_ids),
                Segment(SegmentRole.HANDOFF, "Review packet (JSON):\n" + json.dumps(packet, sort_keys=True, indent=1)),
                Segment(SegmentRole.VOLATILE, "Mode: data. Give your verdict."),
            ),
            VALIDATOR_SCHEMA,
            max_output_tokens=1500,
        )

    def _review(self, card, check):
        run_id = card.run_id
        if self.reviewer is None:
            return self._review_row(run_id, "escalate", ["no data reviewer configured; agent intake needs review"], [], [], None)
        try:
            result = self.reviewer.call(self._review_request(card, check))
        except ModelEscalation as exc:
            self._calls(run_id, failed_model_calls(self.reviewer, exc))
            return self._review_row(run_id, "escalate", [f"reviewer: {exc.reason}"], [], [], exc.model)
        except RetryableError as exc:
            return self._review_row(run_id, "escalate", [f"reviewer unavailable: {exc}"], [], [], None)
        self._calls(run_id, result.attempts)
        verdict = result.output
        problems = verdict_problems(verdict, card)
        decision = "escalate" if problems else verdict["verdict"]
        return self._review_row(run_id, decision, verdict["reasons"], verdict["criteria"], problems, result.model)

    def _review_row(self, run_id, decision, reasons, findings, problems, model):
        with self.db:
            self.db.execute(
                "INSERT INTO data_reviews (run_id, verdict, reasons, findings, problems, model) VALUES (?,?,?,?,?,?)",
                (
                    run_id,
                    decision,
                    canonical(list(reasons)),
                    canonical(list(findings)),
                    canonical(list(problems)),
                    model,
                ),
            )
            self.audit("data_reviewed", run_id, {"verdict": decision, "problems": list(problems)})
        return None if decision == "accept" else f"{decision}: " + "; ".join(list(problems) + list(reasons))

    # --- quarantine, registration & approval resume -------------------------------------------

    def _unchanged(self, run_id, latest, *, source):
        with self.db:
            self.db.execute(
                "UPDATE data_runs SET source=?, status='unchanged', reason=?, dataset_id=?, dataset_ref=?, "
                "sha256=?, split_digest=? WHERE run_id=?",
                (
                    source,
                    f"canonical content unchanged from {latest.ref}",
                    latest.dataset_id,
                    latest.ref,
                    latest.sha256,
                    latest.split.digest(),
                    run_id,
                ),
            )
            self.audit("dataset_unchanged", latest.dataset_id, {"run_id": run_id, "ref": latest.ref, "sha256": latest.sha256})
        return self.outcome(run_id)

    def _register(self, card, proposal, check, *, source, human_required, intake_key):
        run_id = card.run_id
        # R3: identical canonical SHA-256 to latest -> no-op before quarantine or approval.
        latest = self.catalog.latest_entry(proposal["dataset_id"])
        if latest is not None and latest.sha256 == check.sha256:
            return self._unchanged(run_id, latest, source=source)

        # R4: write canonical bytes to content-addressed quarantine on the same volume.
        self.dynamic.stage_pending(check.canonical_bytes, check.sha256)
        action = self._register_action(card, proposal, check)
        branch = f"register:{proposal['dataset_id']}"
        evidence = {"profile": check.profile, "sha256": check.sha256, "split_digest": check.split.digest()}
        sched = self._scheduler(run_id, human_required=human_required, evidence=evidence)
        try:
            sched.branch(branch)
        except KeyError:
            sched.add_branch(branch, [action])
        sched.run_until_idle()
        state = sched.branch(branch)

        if state.status is BranchStatus.WAITING:
            with self.db:
                self.db.execute(
                    "UPDATE data_runs SET source=?, status='awaiting_approval', reason=?, dataset_id=?, "
                    "sha256=?, split_digest=?, branch=?, request_id=? WHERE run_id=?",
                    (
                        source,
                        "dataset registration waits for signed human approval",
                        proposal["dataset_id"],
                        check.sha256,
                        check.split.digest(),
                        branch,
                        state.request_id,
                        run_id,
                    ),
                )
                if intake_key:
                    self.db.execute(
                        "INSERT OR REPLACE INTO data_intake_shapes VALUES (?,?,?)",
                        (run_id, intake_key, intake_shape(proposal, check.bar_close_rule)),
                    )
            return self.outcome(run_id)

        if state.status is BranchStatus.DONE:
            entry = self.catalog.latest_entry(proposal["dataset_id"])
            unchanged = self._tool_status(run_id) == "unchanged"
            with self.db:
                self.db.execute(
                    "UPDATE data_runs SET source=?, status=?, reason=?, dataset_id=?, dataset_ref=?, "
                    "sha256=?, split_digest=?, branch=? WHERE run_id=?",
                    (
                        source,
                        "unchanged" if unchanged else "registered",
                        f"canonical content unchanged from {entry.ref}" if unchanged else f"registered from {source}",
                        entry.dataset_id,
                        entry.ref,
                        entry.sha256,
                        entry.split.digest(),
                        branch,
                        run_id,
                    ),
                )
            return self.outcome(run_id)

        status = "blocked" if state.status is BranchStatus.BLOCKED else "escalated"
        with self.db:
            self.db.execute(
                "UPDATE data_runs SET source=?, status=?, reason=?, dataset_id=?, sha256=?, split_digest=?, "
                "branch=? WHERE run_id=?",
                (
                    source,
                    status,
                    state.notes or f"registration ended {state.status.value}",
                    proposal["dataset_id"],
                    check.sha256,
                    check.split.digest(),
                    branch,
                    run_id,
                ),
            )
        return self.outcome(run_id)

    def _tool_status(self, run_id):
        """'registered' or 'unchanged' as the register_dataset tool reported it in the ledger."""
        entries = [e for e in self.stack.ledger.entries(run_id=run_id) if e.tool == REGISTER_DATASET]
        result = entries[-1].result if entries and isinstance(entries[-1].result, dict) else {}
        return result.get("status")

    def resume_registration(self, run_id, approval_record_id):
        """Resume a waiting dataset registration with a signed human approval record."""
        row = self.db.execute(
            "SELECT status, source, dataset_id, sha256, split_digest, branch, request_id "
            "FROM data_runs WHERE run_id=?",
            (run_id,),
        ).fetchone()
        if row is None or row[0] != "awaiting_approval" or not row[5]:
            raise ValueError(f"run {run_id!r} is not awaiting dataset registration approval")
        _, source, dataset_id, sha, split_digest, branch, _ = row
        sched = self._scheduler(run_id, human_required=True, evidence={})
        state = sched.resume(branch, {"approval_record_id": approval_record_id})
        if state.status is BranchStatus.WAITING:
            return self.outcome(run_id)
        if state.status is BranchStatus.DONE:
            entry = self.catalog.latest_entry(dataset_id)
            final_status = "unchanged" if self._tool_status(run_id) == "unchanged" else "registered"
            reason = (
                f"canonical content unchanged from {entry.ref}"
                if final_status == "unchanged"
                else "registered after human approval"
            )
            with self.db:
                self.db.execute(
                    "UPDATE data_runs SET status=?, reason=?, dataset_ref=? WHERE run_id=?",
                    (final_status, reason, entry.ref, run_id),
                )
            if final_status == "registered":
                self._maybe_propose_recipe(run_id)
            return self.outcome(run_id)
        status = "blocked" if state.status is BranchStatus.BLOCKED else "escalated"
        with self.db:
            self.db.execute(
                "UPDATE data_runs SET status=?, reason=? WHERE run_id=?",
                (status, state.notes or f"registration ended {state.status.value}", run_id),
            )
            # Do not keep unapproved shape in recipe counter.
            self.db.execute("DELETE FROM data_intake_shapes WHERE run_id=?", (run_id,))
        return self.outcome(run_id)

    def _maybe_propose_recipe(self, run_id):
        row = self.db.execute(
            "SELECT intake_key, shape FROM data_intake_shapes WHERE run_id=?", (run_id,)
        ).fetchone()
        if row is None:
            return
        intake_key, shape = row
        with self.db:
            count = self.db.execute(
                "SELECT COUNT(*) FROM data_intake_shapes s JOIN data_runs r ON s.run_id=r.run_id "
                "WHERE s.intake_key=? AND s.shape=? AND r.status='registered'",
                (intake_key, shape),
            ).fetchone()[0]
            if count >= self.policy.recipe_threshold:
                cur = self.db.execute(
                    "INSERT OR IGNORE INTO data_recipe_proposals VALUES (?,?,?)",
                    (intake_key, shape, count),
                )
                if cur.rowcount:
                    self.audit("data_recipe_proposed", run_id, {"intake_key": intake_key, "intakes": count})

    def _escalate(self, run_id, reason, packet, *, source):
        action = ProposedAction(
            DATA_ESCALATION,
            f"data:{run_id}",
            {"run_id": run_id, "packet_digest": digest(packet)},
        )
        request_id = None
        try:
            request_id = self.stack.gate.open(
                run_id,
                "data",
                action,
                reason=reason[:500],
                evidence=dict(packet, reason=reason),
            ).request_id
        except ValueError as exc:
            reason = f"{reason} (no approval request: {exc})"
        with self.db:
            self.db.execute(
                "UPDATE data_runs SET source=?, status='escalated', reason=?, request_id=? WHERE run_id=?",
                (source, reason, request_id, run_id),
            )
            self.audit("data_escalated", run_id, {"reason": reason, "request_id": request_id})
        return self.outcome(run_id)


__all__ = [
    "DATA_ESCALATION",
    "DATA_REVIEW_SYSTEM",
    "DATA_SCHEMA",
    "DATA_SYSTEM",
    "DataOutcome",
    "DataService",
    "REGISTER_DATASET",
    "intake_shape",
    "make_register_tool",
]
