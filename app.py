"""PharmaOps Streamlit UI.

    uv run streamlit run app.py                         # provider from .env (default: anthropic)
    uv run streamlit run app.py -- --provider litellm   # LiteLLM gateway with a virtual key

Status, numbers and authorisation are rendered from typed tool results. The LLM's prose is
shown separately, labelled, and checked for numbers that do not appear in those results.
"""

from __future__ import annotations

import argparse
import json
import sys

import streamlit as st

from pharmaops.bootstrap import AppContext, build_context
from pharmaops.config import PROVIDERS, LLMConfig, load_llm_config
from pharmaops.llm.agent import Agent, AgentTurn
from pharmaops.models import DataQualityReport, Severity
from pharmaops.observability.audit import AuditLog
from pharmaops.observability.tracing import TraceLog, new_session_id, new_turn_id, traced_execute
from pharmaops.ontology.integrity import data_quality_report
from pharmaops.tools.router import ToolOutcome
from pharmaops.ui.components import SEVERITY_ICON, render_turn

SUGGESTED = [
    "Which products are most at risk of stocking out in the next 7 days?",
    "Why is Paracetamol at Store A at risk and what can prevent it?",
    "Can we transfer 100 packs of Vitamin C from Store C to Store D?",
]


def _cli_provider() -> str | None:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--provider", choices=PROVIDERS, default=None)
    known, _ = parser.parse_known_args(sys.argv[1:])
    return known.provider


@st.cache_resource(show_spinner="Loading data and ontology…")
def get_context() -> AppContext:
    return build_context()


@st.cache_resource(show_spinner=False)
def get_health(_ctx: AppContext) -> DataQualityReport:
    return data_quality_report(_ctx.service)


@st.cache_resource(show_spinner=False)
def get_agent(_ctx: AppContext, cfg: LLMConfig) -> Agent | None:
    if not cfg.is_configured:
        return None
    return Agent(cfg, _ctx.service, _ctx.resolver, _ctx.policy, log_dir=_ctx.paths.log_dir)


# ---------------------------------------------------------------------------- rendering


# ---------------------------------------------------------------------------- app


def main() -> None:
    st.set_page_config(page_title="PharmaOps agent", page_icon="💊", layout="wide")
    ctx = get_context()
    cfg = load_llm_config(_cli_provider())
    agent = get_agent(ctx, cfg)
    state = st.session_state
    state.setdefault("turns", [])
    state.setdefault("history", [])
    state.setdefault("session_id", new_session_id())  # new per browser session and on "Reset conversation"

    st.title("PharmaOps — inventory exception agent")
    st.info(f"**Synthetic data demo** (fictional VitaCare Pharmacy Group). Fixed snapshot as of "
            f"**{ctx.policy.as_of.isoformat()}** · read-only · nothing is ever executed · "
            f"policy v{ctx.policy.version} · data {ctx.service.data_version}")

    with st.sidebar:
        st.subheader("LLM")
        if agent:
            st.success(cfg.describe())
        else:
            st.warning(f"No credentials for provider '{cfg.provider}'. Chat is off; use the direct tool panel below. "
                       "Set ANTHROPIC_API_KEY, or LITELLM_BASE_URL + LITELLM_API_KEY, in .env.")
        if st.button("Reset conversation", width="stretch"):
            state.turns, state.history, state.session_id = [], [], new_session_id()
            st.rerun()

        st.subheader("Suggested questions")
        for q in SUGGESTED:
            if st.button(q, width="stretch", disabled=agent is None):
                state.pending = q

        health = get_health(ctx)
        st.subheader("Data health")
        counts = {s: sum(1 for f in health.findings if f.severity == s) for s in Severity}
        st.caption(" · ".join(f"{SEVERITY_ICON[s]} {n} {s.value}" for s, n in counts.items()))
        with st.expander("Findings"):
            for f in health.findings:
                st.markdown(f"{SEVERITY_ICON[f.severity]} **{f.check}** — {f.entity}: {f.message}")
            st.caption("Row counts: " + ", ".join(f"{k} {v}" for k, v in health.row_counts.items()))

        st.subheader("Direct tool mode (no LLM)")
        tool = st.selectbox("Tool", ["assess_stockout_risks", "investigate_and_recommend", "validate_transfer"])
        products = ["(all)"] + [f"{p.sku_id} · {p.name}" for p in ctx.service.products.values()]
        stores = ["(all)"] + list(ctx.service.stores)
        product = st.selectbox("Product", products if tool == "assess_stockout_risks" else products[1:])
        if tool == "validate_transfer":
            source = st.selectbox("Source store", stores[1:], index=1)
            dest = st.selectbox("Destination store", stores[1:], index=0)
            qty = st.number_input("Quantity (packs)", value=80, step=1)
            args = {"product": product.split(" · ")[0], "source_store": source, "destination_store": dest, "quantity": int(qty)}
        else:
            store = st.selectbox("Store", stores if tool == "assess_stockout_risks" else stores[1:])
            horizon = st.number_input("Horizon (days)", value=ctx.policy.planning.default_horizon_days, step=1)
            args = {"product": None if product == "(all)" else product.split(" · ")[0],
                    "store": None if store == "(all)" else store, "horizon_days": int(horizon)}
        if st.button("Run tool", width="stretch"):
            args = {k: v for k, v in args.items() if v is not None}
            turn_id = new_turn_id()
            ids = {"session_id": state.session_id, "turn_id": turn_id, "channel": "direct_tool"}
            outcome: ToolOutcome = traced_execute(tool, args, ctx.service, ctx.resolver,
                                                  TraceLog(ctx.paths.log_dir / "trace.jsonl"), **ids, index=1)
            AuditLog(ctx.paths.log_dir / "audit.jsonl").write(
                **ids, question=f"{tool}({json.dumps(args)})", outcomes=[outcome],
                policy_version=ctx.policy.version, data_version=ctx.service.data_version)
            state.turns.append({"question": f"[direct] {tool}({json.dumps(args)})", "outcomes": [outcome], "ref": turn_id,
                                "meta": f"Direct call - no LLM involved · ref {turn_id}"})

    for turn in state.turns:
        render_turn(turn)

    question = st.chat_input("Ask about stockout risk, a recommendation or a transfer…", disabled=agent is None)
    question = question or state.pop("pending", None)
    if question and agent:
        with st.spinner("Thinking and running tools…"):
            result: AgentTurn = agent.run(question, history=state.history, session_id=state.session_id)
        if not result.error:
            state.history = result.messages  # keep full content blocks so follow-ups replay correctly
        state.turns.append({
            "question": question, "text": result.text, "outcomes": result.outcomes, "error": result.error,
            "ref": result.turn_id,
            "ungrounded": result.ungrounded_numbers, "input_flags": result.input_flags,
            "meta": f"{cfg.model} · {result.latency_s:.1f}s · {result.usage.model_calls} model call(s) · "
                    f"{len(result.outcomes)} tool call(s) · ~${result.usage.cost_usd(cfg):.4f} · ref {result.turn_id}",
        })
        st.rerun()


main()
