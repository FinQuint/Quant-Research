# FinQuint Quant Research

A modular quantitative research framework for standardized data ingestion, validation, normalization, and reusable analytics across asset classes. Fixed income is the first complete reference vertical.

## What is included

- Composable `QuantPipeline`, `PipelineStage`, and shared `PipelineContext`
- Stage timing, structured errors, and optional continue-on-error execution
- Standard `QuantDataset` contract
- CSV, JSON/JSONL, and Parquet providers
- Column normalization, dtype coercion, schema and null validation
- Fixed-rate bond cash flows and pricing
- Yield to maturity (dependency-free bracketed numerical solver)
- Macaulay duration, modified duration, DV01, and convexity
- Reusable bond pricing and risk pipeline stages
- Curve shocks, key-rate DV01, scenario P&L, and portfolio risk aggregation
- Deposit and par-swap calibration with separate discount/projection curves
- Vasicek and CIR pricing, calibration, and reproducible rate simulation
- Historical and parametric VaR, Expected Shortfall, stress tests, and backtesting
- Governed research tasks, experiment lineage, approvals, and immutable audit events
- Capability-scoped specialist agents with isolated workspaces and execution budgets
- Adversarial research checks for leakage, data quality, validation design, and costs
- Daily-bar event-driven backtesting with next-open execution and auditable accounting
- Benchmark-relative performance, drawdown, cost, subperiod, and group attribution
- Unit, integration, and end-to-end example coverage
- GitHub Actions test matrix for Python 3.10–3.12

## Installation

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
python -m pip install --upgrade pip
pip install -e ".[dev]"
pytest
```

## Fixed-income functions

```python
from finquint.fixed_income import Bond, price_bond, yield_to_maturity

bond = Bond(face_value=100, coupon_rate=0.05, maturity_years=5, frequency=2)
price = price_bond(bond, annual_yield=0.04)
ytm = yield_to_maturity(bond, market_price=price)
```

Rates use decimals (`0.05` means 5%). Yield is a nominal annual rate compounded at the bond's coupon frequency. Maturities must resolve to a whole number of coupon periods. DV01 is the positive dollar price change for a one-basis-point fall in yield, calculated with a central difference.

## Pipeline example

```python
pipeline = (
    QuantPipeline(name="bond_analytics")
    .add(LoadDataStage(CSVProvider("bonds.csv")))
    .add(NormalizeDataStage())
    .add(ValidateDataStage(schema))
    .add(BondPricingStage(bond, market_price=100))
    .add(BondRiskStage(bond))
)
result = pipeline.run()
print(result.context.results)
```

Run the complete sample:

```bash
python examples/fixed_income_pipeline.py
```

The context contains `bond_price`, `ytm`, `macaulay_duration`, `modified_duration`, `dv01`, and `convexity`, while stage execution metadata is available in `context.metrics`.

## Repository structure

```text
src/finquint/
├── pipeline/               # Composable QuantPipeline, stages, contracts, metrics
├── data/                   # QuantDataset, CSV/JSON/Parquet providers, normalization, validation
├── fixed_income/           # Bonds, curves, multi-curves, settlement, dated bonds & stages
├── models/                 # Vasicek & CIR short-rate models and stages
├── risk/                   # Portfolio risk, scenarios, historical/parametric VaR, stress tests
├── strategies/             # Reviewed strategy templates (planner catalog & coding-agent scope)
├── backtesting/            # Daily-bar event-driven backtester and BacktestStage
├── performance/            # Return/drawdown/benchmark metrics, group attribution & stages
├── research/               # Phase 10A research governance, experiment lineage, SQLite store
├── agents/                 # Phase 10B capability-scoped specialist agents
├── evaluation/             # Phase 10C adversarial research evaluation checks
├── autonomous/             # Explicit SQLite workflow state machine & method registry
└── orchestration/          # Governed agentic workflow stack (Phases 1–12):
    ├── gate/               #   decide(), signed approvals, capability tokens, human gate
    ├── tools/              #   ToolRegistry, idempotency ledger, GuardedTools, OutboxWorker
    ├── verify/             #   protected paths, lookahead/split invariants, citations, numbers, plans, data
    ├── context/            #   TaskCard, request builder, retrieval, health triggers, rebuild
    ├── knowledge/          #   AST code index, evidence promotion/demotion, placeholder reporting
    ├── models/             #   vendor-agnostic model socket, Claude plug, replay, conformance
    ├── recovery/           #   Phase 8 failure recovery ladder, guards, blind validator, lessons
    ├── planning/           #   Phase 9 dataset catalog, planner, plan review, plan templates
    ├── coding/             #   Phase 10 strategy coding agent, static checks, sandbox, conformance
    ├── data/               #   Phases 11–12 governed data agent, Local/Simulated/HttpMarket/Recorded feeds, SQLite catalog
    ├── evals/              #   protected golden, fault, context, numbers, soak, recovery, planning, coding, data, e2e suites
    └── demos/              #   opt-in real-model runners and offline recordings
configs/                    # Versioned JSON/YAML policies and dataset catalog
datasets/                   # Pinned deterministic datasets and generators
docs/                       # Architecture spec (AGENTIC_WORKFLOW_SPEC.md) & methodology guides
examples/                   # End-to-end runnable examples
tests/                      # Unit, integration, replay, and exit-baseline test suites
.github/workflows/          # Python 3.10–3.12 CI + protected-path gate on agent/* PRs
```

## Phase 5: Dated bonds and settlement analytics

Phase 5 adds regular dated bonds, backward coupon schedule generation, explicit
`ACT/ACT ISDA`, `30/360 US`, and `30E/360` conventions, accrued interest,
clean/dirty conversion, settlement-aware YTM, duration, DV01, convexity, and a
reusable `DatedBondAnalyticsStage`. Existing Phase 1–4 APIs remain available.

```python
from datetime import date
from finquint.fixed_income import DatedBond, DayCount
from finquint.fixed_income.stages import DatedBondAnalyticsStage

bond = DatedBond(100, 0.05, date(2024, 1, 31), date(2029, 1, 31),
                 frequency=2, day_count=DayCount.THIRTY_360_US)
result = QuantPipeline().add(
    DatedBondAnalyticsStage(bond, date(2026, 4, 30), clean_price=101.25)
).run()
```

Run `python examples/dated_bond_analytics.py`. See
[market conventions](docs/MARKET_CONVENTIONS.md) for exact formulas and limits.
This first dated implementation supports only regular, unadjusted fixed-rate
bullet schedules; it explicitly rejects stubs and settlement at/after maturity.

## Roadmap

Phases 1–12 are implemented. Next: constrained portfolio construction.

## Autonomous research workflows

`finquint.autonomous` adds a planner, parallel read-only research and deterministic
execution, host-owned method registries, mandatory supervisor gates, provenance,
extractive analysis reports, bounded retries, risk approval and SQLite resume.
Optional code proposals remain inert text for human review. Existing analytics
and governed task APIs remain available without changes.

Run `python examples/autonomous_research.py`. See the
[design, usage and trust boundaries](docs/AUTONOMOUS_WORKFLOW.md) for method and
pipeline adapters, human interrupts, persistence and deployment constraints.

## Phase 12: Performance measurement and attribution

Phase 12 adds total and annualized return, volatility, Sharpe, Sortino, maximum
drawdown, Calmar, confidence intervals, beta, alpha, tracking error, information
ratio, rolling metrics, and subperiod reports. Arithmetic group attribution
exposes reconciliation residuals, while the gross-to-net bridge separates
transaction, financing, and borrow costs. `PerformanceAnalysisStage` works with
equity tables or Phase 11 backtests.

Run `python examples/performance_attribution.py`. See
[performance and attribution methodology](docs/PERFORMANCE_ATTRIBUTION.md) for
formulas, conventions, reconciliation rules, and limitations.

## Phase 11: Event-driven backtesting

Phase 11 converts research signals into auditable orders, fills, positions, cash,
costs, and daily equity. Strategies decide after a bar closes; market orders
execute only at the next available open. The engine enforces short-sale and cash
policies, records rejected orders, applies fixed and proportional costs, and
publishes complete and summarized results through `PipelineContext`.

Run `python examples/moving_average_backtest.py` and
`python examples/scheduled_rebalance_backtest.py`. See
[backtesting conventions](docs/BACKTESTING.md) for event timing, accounting
identities, assumptions, and current limitations.

## Phase 10C: Adversarial research evaluation

Phase 10C adds deterministic, evidence-bearing checks for point-in-time data,
missing values and duplicate keys, frozen out-of-sample design, benchmarks,
transaction costs, multiple testing, and subperiod stability. Error-level checks
can block pipeline promotion; warning-level checks remain visible for human
review. The same suite can be registered as an approved Phase 10B agent
validation without giving an agent power to alter policy or approve its own work.

Run `python examples/adversarial_research_evaluation.py`. See
[research evaluation](docs/RESEARCH_EVALUATION.md) for severity rules,
integration guidance, and limits.

## Phase 10B: Controlled specialist agents

Phase 10B adds capability-scoped agents, isolated task workspaces, action and
file budgets, approved validation registries, structured execution traces, and
safe failure capture. Independent ready tasks continue while unrelated work
waits for human approval. Agents do not receive arbitrary shell, network, GitHub,
or governance-modification access.

Run `python examples/specialist_agent_workflow.py`. See
[controlled agent execution](docs/AGENT_EXECUTION.md) for capability boundaries,
failure behavior, and extension requirements.

## Phase 10A: Reproducible research governance

Phase 10A adds dependency-aware research plans, controlled task transitions,
independent review, human approval gates, revision without history loss, SQLite
experiment metadata, SHA-256 artifact lineage, retrospective proposals, and an
append-only audit trail. It intentionally does not allow agents to merge code,
change governance, or operate on production systems.

Run `python examples/governed_research_workflow.py`. See
[research governance](docs/RESEARCH_GOVERNANCE.md) for workflow guarantees,
trust boundaries, and the path to controlled multi-agent execution.

## Phase 9: Historical risk and stress testing

Phase 9 adds historical and normal-parametric VaR, Expected Shortfall, historical
changes, rolling volatility, covariance, linear factor-shock replay, named stress
tests, and VaR breach reporting. Reusable pipeline stages publish a consolidated
risk report into `PipelineContext`.

Run `python examples/historical_risk_pipeline.py`. See
[historical risk methodology](docs/HISTORICAL_RISK.md) for sign conventions,
estimators, backtesting rules, and scope boundaries.

## Phase 8: Short-rate models

Phase 8 adds Vasicek and CIR models, analytical zero-coupon pricing, seeded path
simulation, transparent parameter estimators, and reusable calibration and
simulation stages. Vasicek uses exact Gaussian transitions; CIR simulation uses
full-truncation Euler to preserve nonnegative paths.

Run `python examples/short_rate_models.py`. See
[short-rate conventions](docs/SHORT_RATE_MODELS.md) for equations, estimators,
simulation choices, and scope boundaries.

## Phase 7: Market calibration and multi-curves

Phase 7 calibrates log-linear curves from simple deposits and fixed-for-floating
par swaps. `MultiCurveSet` explicitly separates discounting from forward
projection, while `BootstrapMarketCurveStage` and `BuildMultiCurveStage` make the
workflow reusable in the existing pipeline.

Run `python examples/multi_curve_pipeline.py` for the complete CSV-to-multi-curve
example. Exact equations and current product boundaries are documented in
[market curve conventions](docs/MARKET_CURVES.md).

## Phase 6: Curve scenarios and portfolio risk

Phase 6 adds settlement-aware curve pricing for dated bonds, parallel and
key-rate shocks, steepener/flattener/twist scenarios, signed portfolios, and
full-repricing risk aggregation. Reports include position and portfolio market
values, parallel DV01, key-rate DV01, effective duration, effective convexity,
and scenario P&L.

Run `python examples/portfolio_risk_pipeline.py` for the complete CSV-to-risk
pipeline. See [portfolio risk conventions](docs/PORTFOLIO_RISK.md) for exact
shock definitions, sign conventions, formulas, and scope boundaries.

## Phase 4: Yield curves and bootstrapping

This release adds an immutable log-linear `DiscountCurve`, continuous zero and
forward rates, sequential calibration to bond prices, and curve-based pricing.
All Phase 3 APIs, including `generate_cashflows`, are preserved.

```python
from finquint.fixed_income import (
    Bond, BondQuote, bootstrap_bond_curve, price_bond_with_curve,
)

curve = bootstrap_bond_curve([
    BondQuote(Bond(100, 0.00, 0.5, 2), 98),
    BondQuote(Bond(100, 0.04, 1.0, 2), 99),
])
print(curve.discount_factor(0.75))
print(curve.zero_rate(1.0))
print(curve.forward_rate(0.5, 1.0))
print(price_bond_with_curve(Bond(100, 0.03, 1.0, 2), curve))
```

Run `python examples/yield_curve_pipeline.py` for the complete CSV-to-curve example.
`BootstrapYieldCurveStage()` consumes a `QuantDataset` with `face_value`,
`coupon_rate`, `maturity_years`, `frequency`, and `market_price` columns.
Alternatively, pass a list of `BondQuote` objects to its constructor.
It preserves the dataset and stores `yield_curve` and `curve_calibration` in
the context. `CurveBondPricingStage(bond)` stores `curve_bond_price`.

Curve zero/forward rates use continuous annual compounding; Phase 3 YTMs retain
nominal annual compounding at coupon frequency. Do not interchange them.
Times are years from a coupon date. Prices are dirty prices in face-value currency
units; accrued interest is zero under this regular coupon-date valuation model.
Negative rates are supported; extrapolation after the last pillar is rejected.
There must be one bond per maturity. Sparse maturities are supported.

Not included: settlement calendars, stubs, accrued-interest conversion, floating
rates, deposit/swap conventions, credit modeling, or multi-curve discounting.
Examples are synthetic research inputs, not investment advice.

See [conventions and algorithm](docs/YIELD_CURVES.md), [validation](VALIDATION.md),
and [upload instructions](PUSH_NOTES.md).

## License

MIT
