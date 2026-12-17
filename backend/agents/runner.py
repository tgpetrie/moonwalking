from __future__ import annotations

from typing import Iterable
from copy import deepcopy
import os
import time

from .audit_triage import AuditTriageAgent
from .cycle_context import evaluate_smart_alerts
from .cycle_strategist import CycleStrategistAgent
from .trading_costs import configured_cost_model
from .data_quality import DataQualityAgent
from .development_efficiency import DevelopmentEfficiencyAgent
from .portfolio_watch import PortfolioWatchAgent
from .store import AgentStore
from .tape_scout import TapeScoutAgent

try:
    from ..coinbase_execution_agent import CoinbaseExecutionAgent
    from ..catalyst_sentiment import CatalystSentimentAgent
except ImportError:
    from coinbase_execution_agent import CoinbaseExecutionAgent
    from catalyst_sentiment import CatalystSentimentAgent


# The other agents take explicit audit, repository, or trade-intent input.
DESK_SUPPORT_FACTORIES = (
    DataQualityAgent,
    TapeScoutAgent,
    CatalystSentimentAgent,
    PortfolioWatchAgent,
)
DESK_AGENT_NAMES = tuple(
    factory.name for factory in (*DESK_SUPPORT_FACTORIES, CycleStrategistAgent)
)


DEFAULT_AGENT_FACTORIES = (
    DataQualityAgent,
    AuditTriageAgent,
    TapeScoutAgent,
    PortfolioWatchAgent,
    DevelopmentEfficiencyAgent,
    CoinbaseExecutionAgent,
    CatalystSentimentAgent,
    CycleStrategistAgent,
)


def run_paper_loop_pass(context: dict | None, *, env=None) -> dict | None:
    """Opt-in paper decision pass (``COINBASE_PAPER_LOOP_ENABLED``, default off).

    Returns ``None`` when the loop is disabled, so a scheduled run is unchanged
    until it is turned on. Reads ``trade_evidence`` envelopes from the context
    and never submits a Coinbase order. A failure is reported, not raised, so
    it cannot stop the other agents' results from being returned.
    """
    env = os.environ if env is None else env
    if str(env.get("COINBASE_PAPER_LOOP_ENABLED") or "").strip().lower() not in {
        "1",
        "true",
        "yes",
        "on",
    }:
        return None
    try:
        try:
            from .. import paper_decision_loop
        except ImportError:
            import paper_decision_loop

        try:
            config = paper_decision_loop.LoopConfig.from_env(env)
        except paper_decision_loop.LoopConfigError as exc:
            # A malformed setting stops the pass before any ledger write.
            return {
                "status": "error",
                "reason": "invalid_config",
                "error": str(exc)[:300],
                "order_submitted": False,
            }
        context = context or {}
        envelopes = context.get("trade_evidence") or []
        if not isinstance(envelopes, list) or not envelopes:
            return {
                "status": "idle",
                "reason": "no_trade_evidence",
                "order_submitted": False,
            }
        # No ``now``: context["now_ts"] was sampled before this pass and the
        # agents ran, so passing it would freeze a stale clock. Each
        # evaluation reads the wall clock once it holds the ledger's lock.
        summary = paper_decision_loop.run_paper_decision_pass(
            envelopes,
            config=config,
            sentiment_postures=context.get("sentiment_postures"),
            sentiment_snapshots=context.get("sentiment_snapshots"),
        )
        # The scheduled summary stays small; the ledger holds every decision.
        summary.pop("decisions", None)
        return summary
    except Exception as exc:
        return {"status": "error", "error": str(exc)[:300], "order_submitted": False}


def run_once(
    context: dict | None,
    *,
    store: AgentStore | None = None,
    agents: Iterable[object] | None = None,
    smart_alert_engine: object | None = None,
) -> dict:
    store = store or AgentStore()
    context = deepcopy(context or {})
    started = time.monotonic()
    active_agents = (
        [
            (
                factory(costs=configured_cost_model())
                if factory is CycleStrategistAgent
                else factory()
            )
            for factory in DEFAULT_AGENT_FACTORIES
        ]
        if agents is None
        else list(agents)
    )
    runs = []
    total_observations = 0
    for agent in active_agents:
        name = getattr(agent, "name", agent.__class__.__name__)
        bind_store = getattr(agent, "bind_store", None)
        if callable(bind_store):
            # Agents that persist state (e.g. trade proposals) share the run's ledger.
            bind_store(store)
        run_id = store.begin_run(
            name, model_version=getattr(agent, "model_version", None)
        )
        try:
            observations = list(agent.run(deepcopy(context)))
            recorded = store.record_observations(run_id, observations)
            store.finish_run(run_id, status="ok", observation_count=recorded)
            total_observations += recorded
            runs.append({"agent": name, "status": "ok", "observations": recorded})
        except Exception as exc:
            store.finish_run(
                run_id, status="error", error=str(exc), observation_count=0
            )
            runs.append({"agent": name, "status": "error", "error": str(exc)[:300]})
    result = {"status": "ok", "runs": runs, "observation_count": total_observations}
    paper_loop = run_paper_loop_pass(context)
    if paper_loop is not None:
        result["paper_decision_loop"] = paper_loop
    if smart_alert_engine is not None:
        # Alerts read the same cycle scan as the strategist, after it has run.
        try:
            if isinstance(context.get("now_ts"), (int, float)):
                context["now_ts"] += time.monotonic() - started
            alerts = evaluate_smart_alerts(context or {}, smart_alert_engine)
            result["smart_alerts"] = {
                "status": alerts["status"],
                "fired": len(alerts["fired"]),
                "reason": alerts.get("reason"),
            }
        except Exception as exc:
            result["smart_alerts"] = {"status": "error", "error": str(exc)[:300]}
    return result
