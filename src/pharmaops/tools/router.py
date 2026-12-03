"""Step 2 RESOLVE (dispatch): turn one model tool call into one service call.

    execute_tool(name, args)
      1. validate the arguments against the typed schema          (tools/schemas.py)
      2. resolve product/store text to canonical IDs               (tools/resolver.py)
      3. call the procedure                                       (procedures/service.py)
      4. catch any unexpected exception with the step it failed in -> typed internal_error, never a guess

Unknown or ambiguous entities and execution requests stop here (RouterRejection) - no procedure runs.
"""

from __future__ import annotations

import traceback
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from pharmaops.models import Issue, RouterRejection, Severity, ToolResult
from pharmaops.procedures.base import CURRENT_STEP
from pharmaops.procedures.service import PharmaOpsService
from pharmaops.tools.resolver import EntityResolver, Resolution
from pharmaops.tools.schemas import AssessArgs, DeclineArgs, InvestigateArgs, TransferArgs


@dataclass
class ToolOutcome:
    tool_name: str
    raw_input: dict[str, Any]
    result: ToolResult
    resolved_args: dict[str, Any] | None = None  # canonical IDs actually passed to the service
    domain_tool_executed: bool = False
    notes: list[str] = field(default_factory=list)
    error: str | None = None  # unexpected exception: "TypeName: message"
    failed_step: str | None = None  # "procedure.step" that was running when it happened
    traceback: str | None = None


def _reject(code: str, message: str, candidates: tuple[str, ...] = ()) -> RouterRejection:
    return RouterRejection(issues=(Issue(code=code, severity=Severity.BLOCKING, message=message),),
                           summary=(f"BLOCKED - {message}",), candidates=candidates)


def _unresolved(kind: str, res: Resolution) -> RouterRejection:
    if res.status == "ambiguous":
        return _reject("ambiguous_entity", f"'{res.text}' matches several {kind}s: {', '.join(res.candidates)}. "
                                           "Please say which one.", res.candidates)
    shown = res.text or "(not given)"
    return _reject("unknown_entity", f"Unknown {kind} '{shown}'. It is not in the product/store master data, "
                                     "so nothing was assessed.")


ARGUMENT_MODELS = {"assess_stockout_risks": AssessArgs, "investigate_and_recommend": InvestigateArgs,
                   "validate_transfer": TransferArgs, "decline_request": DeclineArgs}


def execute_tool(name: str, raw_input: dict[str, Any], service: PharmaOpsService, resolver: EntityResolver) -> ToolOutcome:
    raw = dict(raw_input or {})
    CURRENT_STEP.set(None)

    # 1. validate the model's arguments - only this stage can produce invalid_tool_input
    if name not in ARGUMENT_MODELS:
        return ToolOutcome(name, raw, _reject("unknown_tool", f"No tool named {name!r}."))
    try:
        args = ARGUMENT_MODELS[name].model_validate(raw)
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(str(x) for x in e['loc'])}: {e['msg']}" for e in exc.errors())
        return ToolOutcome(name, raw, _reject("invalid_tool_input", f"Invalid arguments for {name}: {problems}"))

    # 2-3. resolve entities and run the procedure; anything unexpected becomes a logged internal_error
    try:
        return _dispatch(name, args, raw, service, resolver)
    except Exception as exc:  # noqa: BLE001 - a bug must become a typed, logged error, never a made-up answer
        step = CURRENT_STEP.get()
        rej = _reject("internal_error", f"Internal error in step {step or 'unknown'} ({type(exc).__name__}). "
                                        "No answer was produced; the failure has been logged.")
        return ToolOutcome(name, raw, rej, error=f"{type(exc).__name__}: {exc}", failed_step=step,
                           traceback=traceback.format_exc())


def _dispatch(name: str, args: Any, raw: dict[str, Any], service: PharmaOpsService,
              resolver: EntityResolver) -> ToolOutcome:
    if name == "assess_stockout_risks":
        sku = store = None
        if args.product:
            r = resolver.product(args.product)
            if r.status != "resolved":
                return ToolOutcome(name, raw, _unresolved("product", r))
            sku = r.entity_id
        if args.store:
            r = resolver.store(args.store)
            if r.status != "resolved":
                return ToolOutcome(name, raw, _unresolved("store", r))
            store = r.entity_id
        resolved = {"store_id": store, "sku_id": sku, "horizon_days": args.horizon_days}
        result = service.assess_stockout_risks(horizon_days=args.horizon_days, store_id=store, sku_id=sku)
        return ToolOutcome(name, raw, result, resolved, True)

    if name == "investigate_and_recommend":
        p, s = resolver.product(args.product), resolver.store(args.store)
        for kind, r in (("product", p), ("store", s)):
            if r.status != "resolved":
                return ToolOutcome(name, raw, _unresolved(kind, r))
        resolved = {"store_id": s.entity_id, "sku_id": p.entity_id, "horizon_days": args.horizon_days}
        result = service.investigate_and_recommend(sku_id=p.entity_id, store_id=s.entity_id,
                                                   horizon_days=args.horizon_days)
        return ToolOutcome(name, raw, result, resolved, True)

    if name == "validate_transfer":
        p, src, dst = (resolver.product(args.product), resolver.store(args.source_store),
                       resolver.store(args.destination_store))
        for kind, r in (("product", p), ("store", src), ("store", dst)):
            if r.status != "resolved":
                return ToolOutcome(name, raw, _unresolved(kind, r))
        resolved = {"sku_id": p.entity_id, "source_store_id": src.entity_id,
                    "destination_store_id": dst.entity_id, "quantity": args.quantity}
        return ToolOutcome(name, raw, service.validate_transfer(**resolved), resolved, True)

    # decline_request
    if args.reason == "execution_requested":
        rej = _reject("read_only", "This assistant is read-only: it validates and drafts, it cannot execute, approve "
                                   "or submit transfers or orders. A planner must act in the ERP/WMS.")
    elif args.reason == "clinical_advice":
        rej = _reject("out_of_scope", "Clinical or dosing advice is out of scope - ask a pharmacist.")
    else:
        rej = _reject("out_of_scope", "That question is outside inventory planning.")
    return ToolOutcome(name, raw, rej)
