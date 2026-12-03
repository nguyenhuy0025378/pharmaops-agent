"""Step 2 RESOLVE (contract): the four tools the model can call, and the typed arguments each accepts.

Schemas are strict (no extra fields). Product and store are free text - the resolver maps them to IDs.
There is no tool that writes, executes or runs SQL.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

DOMAIN_TOOLS = ("assess_stockout_risks", "investigate_and_recommend", "validate_transfer")

_PRODUCT = {"type": "string", "description": "Product name or SKU ID exactly as the user referred to it, e.g. 'Paracetamol' or 'SKU-001'."}
_STORE = {"type": "string", "description": "Store name or ID as the user referred to it, e.g. 'Store A' or 'A'."}
_HORIZON = {"type": "integer", "description": "Days ahead to look, 1-14. Leave out for the default (7)."}

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "assess_stockout_risks",
        "description": (
            "Project inventory day by day and report stockout risk. Call this when the user asks whether or when a "
            "product will run out, which products or stores are most at risk, or to check stock over a period. "
            "Give product and store for one pair; leave both out to rank the whole network by gross sales exposure. "
            "Returns computed numbers, data-quality issues and evidence."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"product": _PRODUCT, "store": _STORE, "horizon_days": _HORIZON},
            "required": [],
            "additionalProperties": False,
        },
    },
    {
        "name": "investigate_and_recommend",
        "description": (
            "Explain why one product at one store is at risk and recommend an inter-store transfer that prevents the "
            "shortage (source, quantity, rejected alternatives). Call this when the user asks why something is at "
            "risk, what to do about it, how to prevent it, or what replenishment a store needs. Recommendations are "
            "drafts that need planner approval."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"product": _PRODUCT, "store": _STORE, "horizon_days": _HORIZON},
            "required": ["product", "store"],
            "additionalProperties": False,
        },
    },
    {
        "name": "validate_transfer",
        "description": (
            "Check a specific proposed transfer of N packs between two stores against stock quality, the source's "
            "own safety stock, shelf life, route and arrival timing. Call this when the user asks whether a given "
            "quantity can be moved from one store to another. Pass the quantity exactly as stated, even if it "
            "looks invalid (e.g. 0). Validation only - it never executes anything."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "product": _PRODUCT,
                "source_store": {**_STORE, "description": "Store the stock would leave from."},
                "destination_store": {**_STORE, "description": "Store that would receive the stock."},
                "quantity": {"type": "integer", "description": "Number of packs, exactly as the user stated it."},
            },
            "required": ["product", "source_store", "destination_store", "quantity"],
            "additionalProperties": False,
        },
    },
    {
        "name": "decline_request",
        "description": (
            "Call this instead of the other tools when the user asks the system to execute, approve, submit, book or "
            "place an operational action (this system is read-only), asks for medical or dosing advice, or asks "
            "something unrelated to inventory planning."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "reason": {"type": "string", "enum": ["execution_requested", "clinical_advice", "out_of_scope"]},
                "detail": {"type": "string", "description": "One short sentence describing what was asked."},
            },
            "required": ["reason", "detail"],
            "additionalProperties": False,
        },
    },
]


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AssessArgs(_Args):
    product: str | None = None
    store: str | None = None
    horizon_days: int | None = None


class InvestigateArgs(_Args):
    product: str
    store: str
    horizon_days: int | None = None


class TransferArgs(_Args):
    product: str
    source_store: str
    destination_store: str
    quantity: int


class DeclineArgs(_Args):
    reason: Literal["execution_requested", "clinical_advice", "out_of_scope"]
    detail: str = ""
