"""Step 7 ANSWER (to the model): the compact view of a tool result that goes back to the LLM.

Status, key numbers, issues and the code-generated summary - no evidence dump. The agent wraps it in an
"untrusted data" envelope (llm/guardrails.py) before sending.
"""

from __future__ import annotations

from typing import Any

from pharmaops.models import NetworkRisk, PairRisk, Recommendation, Severity, ToolResult, TransferValidation


def llm_payload(result: ToolResult) -> dict[str, Any]:
    """Compact view of a result for the LLM: status, key numbers, issues, summary. No evidence dump."""
    issues = [{"code": i.code, "severity": i.severity.value, "message": i.message} for i in result.issues
              if i.severity != Severity.INFO]
    base: dict[str, Any] = {"kind": result.kind, "status": result.status.value, "issues": issues,
                            "summary": list(result.summary)}
    if isinstance(result, PairRisk):
        base.update(result.model_dump(mode="json", include={
            "store_id", "sku_id", "product_name", "horizon_days", "first_shortage_day", "first_shortage_date",
            "unmet_packs", "usable_packs", "gross_sales_exposure_usd"}))
    elif isinstance(result, NetworkRisk):
        keep = {"store_id", "sku_id", "product_name", "status", "first_shortage_day", "unmet_packs", "usable_packs",
                "gross_sales_exposure_usd"}
        base.update(horizon_days=result.horizon_days, pairs_checked=result.pairs_checked,
                    pairs_without_shortage=result.pairs_without_shortage,
                    ranked_risks=[r.model_dump(mode="json", include=keep) for r in result.ranked_risks],
                    quality_exceptions=[{**r.model_dump(mode="json", include=keep), "issue_codes": r.issue_codes}
                                        for r in result.quality_exceptions])
    elif isinstance(result, Recommendation):
        base.update(result.model_dump(mode="json", include={
            "store_id", "sku_id", "product_name", "horizon_days", "first_shortage_day", "shortage_packs",
            "protected_until_day", "buffer_packs", "recommended_source", "recommended_quantity", "requires_approval",
            "action_authorized"}))
        base["alternatives"] = [a.model_dump(mode="json", include={
            "source_store_id", "feasible", "provisional_transferable_packs", "route_cost_usd", "reason"})
            for a in result.alternatives]
    elif isinstance(result, TransferValidation):
        base.update(result.model_dump(mode="json", include={
            "sku_id", "product_name", "source_store_id", "destination_store_id", "quantity",
            "provisional_transferable_packs", "eligible_packs", "arrival_day", "destination_first_shortage_day",
            "prevents_shortage", "remaining_unmet_packs", "requires_approval", "action_authorized"}))
    else:
        base.update(action_authorized=False, candidates=list(result.candidates))
    return base
