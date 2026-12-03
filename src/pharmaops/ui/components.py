"""Step 7 ANSWER (on screen): render typed tool results in Streamlit.

Everything shown comes from the typed result: status, numbers, issues, tables and the per-step reasoning summary.
The model's prose is rendered separately and labelled as generated. Full evidence stays in the trace log.

    render_turn       one question: summary prose, warnings, then one card per tool call
    render_result     one card: status, key metrics, summary lines, issues, tables, reasoning steps
    render_reasoning  the "Reasoning steps" dropdown (status, summary, tables, issues; evidence toggle)
    step_evidence     compact per-step evidence: formulas, source record IDs, query IDs + bound parameters
"""

from __future__ import annotations

import json
from typing import Any

import streamlit as st

from pharmaops.models import (
    Evidence,
    NetworkRisk,
    PairRisk,
    Recommendation,
    RouterRejection,
    Severity,
    Status,
    StepRecord,
    ToolResult,
    TransferValidation,
)

STATUS_ICON = {Status.VALID: "✅", Status.PROVISIONAL: "⚠️", Status.BLOCKED: "⛔"}
SEVERITY_ICON = {Severity.BLOCKING: "⛔", Severity.PROVISIONAL: "⚠️", Severity.WARNING: "🟡", Severity.INFO: "ℹ️"}
STEP_ICON = {"ok": "✅", "warning": "🟡", "provisional": "⚠️", "blocked": "⛔", "skipped": "⏭️"}


MAX_RECORDS_SHOWN = 15


def step_evidence(ev: Evidence, step: StepRecord) -> dict[str, list[str]]:
    """Compact evidence for one step: distinct formulas, source record IDs, and query IDs with bound parameters.

    Built from the result's own evidence (no LLM text). Full SQL text and raw rows stay in the trace log.
    """
    calcs = {c.name: c for c in ev.calculations}
    used = [calcs[name] for name in step.calculations if name in calcs]
    formulas: dict[str, int] = {}
    for c in used:
        formulas[c.formula] = formulas.get(c.formula, 0) + 1
    records = list(dict.fromkeys(rid for c in used for rid in c.record_ids))
    query_ids = [q.split(" ")[0] for q in step.queries]
    traces = {q.query_id: q for q in ev.queries}
    queries = [f"{qid} {json.dumps(traces[qid].params, default=str)} → {traces[qid].row_count} rows"
               for qid in query_ids if qid in traces]
    shown_records = records[:MAX_RECORDS_SHOWN] + ([f"… +{len(records) - MAX_RECORDS_SHOWN} more"]
                                                   if len(records) > MAX_RECORDS_SHOWN else [])
    return {
        "formulas": [f + (f"  (×{n})" if n > 1 else "") for f, n in formulas.items()],
        "records": shown_records,
        "queries": queries,
        "excluded": list(step.excluded_records),
    }


def render_reasoning(ev: Evidence | None, ref: str | None, key: str) -> None:
    """One dropdown: each step's outcome, tables read and issues; a toggle adds compact evidence per step.

    Full SQL text, raw rows and the raw result JSON are in the trace log under this answer's ref.
    """
    if ev is None:
        return
    with st.expander(f"Reasoning steps · {ev.procedure} · {len(ev.step_log)} steps"):
        show = st.toggle("Show evidence (formulas, source records, queries)", key=f"evidence-{key}")
        for i, step in enumerate(ev.step_log, 1):
            title = step.name.replace("_", " ").capitalize()
            summary = step.note or ", ".join(f"{k} = {v}" for k, v in list(step.calculations.items())[:3]) or "-"
            st.markdown(f"{STEP_ICON.get(step.status, '•')} **{i}. {title}** — {summary}")
            details = []
            if step.tables:
                details.append("read: " + ", ".join(step.tables))
            if step.issue_codes:
                details.append("issues: " + ", ".join(step.issue_codes))
            if details:
                st.caption(" · ".join(details))
            if show:
                evidence = step_evidence(ev, step)
                lines = [f"- formula: {f}" for f in evidence["formulas"]]
                if evidence["records"]:
                    lines.append("- source records: " + ", ".join(f"`{r}`" for r in evidence["records"]))
                if evidence["excluded"]:
                    lines.append("- excluded: " + ", ".join(f"`{r}`" for r in evidence["excluded"]))
                lines += [f"- query: `{q}`" for q in evidence["queries"]]
                if lines:
                    st.markdown("\n".join(lines))
        rules = ", ".join(ev.rules_applied) or "-"
        where = f"`uv run pharmaops-trace show {ref} --result`" if ref else "the trace log"
        st.caption(f"Rules applied: {rules} · policy v{ev.policy_version} · data {ev.data_version} · as of "
                   f"{ev.as_of.isoformat()}. Full SQL text, raw rows and the raw result: {where}")


def render_issues(result: ToolResult) -> None:
    for issue in result.issues:
        if issue.severity == Severity.INFO:
            continue
        ref = issue.rule_id or issue.policy_ref or ""
        st.markdown(f"{SEVERITY_ICON[issue.severity]} `{issue.code}` {issue.message}" + (f" _( {ref} )_" if ref else ""))


def projection_rows(days) -> list[dict[str, Any]]:
    return [d.model_dump(mode="json") for d in days]


def render_result(result: ToolResult, label: str, ref: str | None = None, index: int = 1) -> None:
    """``index`` = position of the tool call within its turn; with ``ref`` it makes widget keys unique even when
    the model calls the same tool with the same arguments twice in one turn."""
    icon = STATUS_ICON.get(result.status, "")
    st.markdown(f"#### {icon} {label} — **{result.status.value.upper()}**")
    if isinstance(result, PairRisk):
        cols = st.columns(4)
        cols[0].metric("Usable stock (packs)", result.usable_packs if result.usable_packs is not None else "—")
        cols[1].metric("First shortage day", result.first_shortage_day or ("none" if result.unmet_packs == 0 else "—"))
        cols[2].metric("Unmet packs", result.unmet_packs if result.unmet_packs is not None else "—")
        cols[3].metric("Gross sales exposure", f"${result.gross_sales_exposure_usd:,.2f}"
                       if result.gross_sales_exposure_usd is not None else "—")
    elif isinstance(result, NetworkRisk):
        cols = st.columns(3)
        cols[0].metric("Pairs checked", result.pairs_checked)
        cols[1].metric("At risk (valid)", len(result.ranked_risks))
        cols[2].metric("Not fully assessable", len(result.quality_exceptions))
    elif isinstance(result, Recommendation):
        cols = st.columns(4)
        cols[0].metric("Shortage (packs)", result.shortage_packs if result.shortage_packs is not None else "—")
        cols[1].metric("Recommended source", result.recommended_source or "none")
        cols[2].metric("Recommended quantity", result.recommended_quantity if result.recommended_quantity is not None else "—")
        cols[3].metric("Action authorised", "No — planner approval" if result.requires_approval else "No")
    elif isinstance(result, TransferValidation):
        cols = st.columns(4)
        cols[0].metric("Requested", result.quantity)
        cols[1].metric("Provisional max", result.provisional_transferable_packs
                       if result.provisional_transferable_packs is not None else "—")
        cols[2].metric("Prevents shortage", {True: "yes", False: "no", None: "n/a"}[result.prevents_shortage])
        cols[3].metric("Action authorised", "No — planner approval" if result.requires_approval else "No")

    st.markdown("\n".join(f"- {line}" for line in result.summary))
    render_issues(result)

    if isinstance(result, NetworkRisk):
        keep = ["store_id", "sku_id", "product_name", "first_shortage_day", "unmet_packs", "usable_packs",
                "gross_sales_exposure_usd"]
        if result.ranked_risks:
            st.markdown("**Ranked by gross sales exposure** (unmet packs × selling price)")
            st.dataframe([r.model_dump(mode="json", include=set(keep)) for r in result.ranked_risks], hide_index=True,
                         column_order=keep)
        if result.quality_exceptions:
            st.markdown("**Could not be fully assessed — not treated as safe**")
            st.dataframe([{"store_id": r.store_id, "sku_id": r.sku_id, "product_name": r.product_name,
                           "status": r.status.value, "issue_codes": ", ".join(r.issue_codes)}
                          for r in result.quality_exceptions], hide_index=True)
    elif isinstance(result, PairRisk) and result.projections:
        with st.expander("Day-by-day projection"):
            st.dataframe(projection_rows(result.projections), hide_index=True)
    elif isinstance(result, Recommendation):
        if result.alternatives:
            st.markdown("**Candidate sources** (feasible first, ranked by route cost then store)")
            st.dataframe([a.model_dump(mode="json", include={"source_store_id", "feasible", "provisional_transferable_packs",
                                                            "route_cost_usd", "transit_days", "reason"})
                          for a in result.alternatives], hide_index=True,
                         column_order=["source_store_id", "feasible", "provisional_transferable_packs", "route_cost_usd",
                                       "transit_days", "reason"])
        if result.projections:
            with st.expander("Destination projection: before / after the recommended transfer"):
                st.dataframe(projection_rows(result.projections), hide_index=True)
                if result.projections_after_transfer:
                    st.dataframe(projection_rows(result.projections_after_transfer), hide_index=True)
    elif isinstance(result, TransferValidation):
        if result.source_projections or result.destination_projections:
            with st.expander("Source (after sending) and destination (after receiving) projections"):
                if result.source_projections:
                    st.caption(f"Source {result.source_store_id} — must stay ≥ safety stock every day")
                    st.dataframe(projection_rows(result.source_projections), hide_index=True)
                if result.destination_projections:
                    st.caption(f"Destination {result.destination_store_id}")
                    st.dataframe(projection_rows(result.destination_projections), hide_index=True)
    elif isinstance(result, RouterRejection) and result.candidates:
        st.caption("Candidates: " + ", ".join(result.candidates))

    render_reasoning(getattr(result, "evidence", None), ref, key=f"{ref}-call{index}")


def render_turn(turn: dict[str, Any]) -> None:
    with st.chat_message("user"):
        st.markdown(turn["question"])
    with st.chat_message("assistant"):
        if turn.get("input_flags"):
            st.warning("Your message contains instruction-override phrasing "
                       f"({', '.join(turn['input_flags'])}). It was handled under the normal rules and logged.")
        if turn.get("error"):
            st.error(turn["error"])
        if turn.get("text"):
            st.markdown("**Assistant summary** _(generated text — the cards below are the authoritative numbers)_")
            st.markdown(turn["text"])
            if turn.get("ungrounded"):
                st.warning(f"The summary contains number(s) not found in any tool result: {turn['ungrounded']}. "
                           "Trust the cards below, not the prose.")
        for index, outcome in enumerate(turn["outcomes"], 1):
            label = outcome.tool_name if outcome.domain_tool_executed else f"{outcome.tool_name} (rejected before running)"
            if outcome.resolved_args:
                label += " · " + ", ".join(f"{k}={v}" for k, v in outcome.resolved_args.items() if v is not None)
            render_result(outcome.result, label, turn.get("ref"), index)
        if not turn["outcomes"] and not turn.get("error") and not turn.get("text"):
            st.info("No tool was called.")
        if turn.get("meta"):
            st.caption(turn["meta"])
