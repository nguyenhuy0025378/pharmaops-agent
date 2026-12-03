"""Load the versioned ontology (policies, procedures, entities) into typed objects.

Policy-as-code: every threshold the domain uses is read from ontology/policies.yaml.
Settings the code does not implement are pinned with ``Literal`` types, so a YAML edit
that asks for unsupported behaviour (e.g. ERP as the authoritative source, or
``execute: true``) fails at load time instead of being silently ignored.
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, model_validator


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class PlanningPolicy(_Frozen):
    default_horizon_days: int
    maximum_horizon_days: int
    destination_buffer_days: int
    source_protection_days: int
    arrivals_before_daily_demand: Literal[True]


class InventoryPolicy(_Frozen):
    authoritative_source: Literal["WMS"]
    max_snapshot_age_hours: int
    discrepancy_threshold_pct: float
    discrepancy_denominator: Literal["ERP_quantity"]
    on_material_conflict: Literal["block_action"]
    exclude_expired: Literal[True]
    exclude_non_sellable: Literal[True]
    exclude_reserved: Literal[True]


class ForecastPolicy(_Frozen):
    on_missing: Literal["abstain"]
    allow_zero: bool


class PurchaseOrderPolicy(_Frozen):
    eligible_statuses: tuple[str, ...]


class TransferPolicy(_Frozen):
    minimum_remaining_shelf_life_days: int
    preserve_source_safety_stock: Literal[True]
    require_human_approval: Literal[True]
    execute: Literal[False]


class Procedure(_Frozen):
    steps: tuple[str, ...]
    rules: tuple[str, ...]


class Relationship(_Frozen):
    from_entity: str
    to_entity: str
    via: str
    cardinality: str


class EntityDef(_Frozen):
    table: str
    key: tuple[str, ...]


class Policy(_Frozen):
    version: str
    as_of: datetime
    planning: PlanningPolicy
    inventory: InventoryPolicy
    forecast: ForecastPolicy
    purchase_orders: PurchaseOrderPolicy
    transfer: TransferPolicy
    rules: dict[str, str]
    procedures: dict[str, Procedure]
    procedures_version: str
    entities: dict[str, EntityDef]
    relationships: tuple[Relationship, ...]
    entities_version: str

    @model_validator(mode="after")
    def _procedure_rules_exist(self) -> Policy:
        for name, proc in self.procedures.items():
            unknown = set(proc.rules) - set(self.rules)
            if unknown:
                raise ValueError(f"procedure {name} references unknown rules {sorted(unknown)}")
        for rel in self.relationships:
            for ent in (rel.from_entity, rel.to_entity):
                if ent not in self.entities:
                    raise ValueError(f"relationship references unknown entity {ent}")
        if self.as_of.tzinfo is None:
            raise ValueError("as_of must carry a timezone offset")
        return self

    @property
    def as_of_date(self) -> date:
        """Calendar date of the snapshot in the snapshot's own timezone."""
        return self.as_of.date()

    def describe_rule(self, rule_id: str) -> str:
        return f"{rule_id}: {self.rules[rule_id]}"


def load_policy(ontology_dir: Path) -> Policy:
    policies = yaml.safe_load((ontology_dir / "policies.yaml").read_text())
    procedures = yaml.safe_load((ontology_dir / "procedures.yaml").read_text())
    entities = yaml.safe_load((ontology_dir / "entities.yaml").read_text())
    return Policy(
        version=str(policies["version"]),
        as_of=datetime.fromisoformat(policies["as_of"]),
        planning=policies["planning"],
        inventory=policies["inventory"],
        forecast=policies["forecast"],
        purchase_orders={"eligible_statuses": tuple(policies["purchase_orders"]["eligible_statuses"])},
        transfer=policies["transfer"],
        rules=policies["rules"],
        procedures=procedures["procedures"],
        procedures_version=str(procedures["version"]),
        entities=entities["entities"],
        relationships=tuple(
            Relationship(from_entity=r["from"], to_entity=r["to"], via=r["via"], cardinality=r["cardinality"])
            for r in entities["relationships"]
        ),
        entities_version=str(entities["version"]),
    )
