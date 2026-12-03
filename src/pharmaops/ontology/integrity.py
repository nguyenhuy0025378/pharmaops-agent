"""Dataset health report driven by ontology/entities.yaml.

* Key uniqueness for every entity (e.g. one batch per batch_id).
* Referential integrity for every relationship (e.g. every WMS raw SKU has a mapping,
  every route points at a real store) - checks are generated from the YAML, so adding a
  relationship to the ontology adds a check without code changes.
* Domain checks (conflicts, expired stock, missing forecasts...) from running the
  assessment procedure over every store/product pair at the maximum horizon.
"""

from __future__ import annotations

import re

from pharmaops.llm.guardrails import flag_instructions
from pharmaops.models import DataQualityFinding, DataQualityReport, NetworkRisk, Severity
from pharmaops.ontology.policy import Policy
from pharmaops.procedures.service import PharmaOpsService
from pharmaops.storage.repository import InventoryRepository

_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")


def _q(name: str) -> str:
    if not _IDENT.match(name):
        raise ValueError(f"unsafe identifier in ontology: {name!r}")
    return f'"{name}"'


def _structural_checks(repo: InventoryRepository, policy: Policy) -> tuple[dict[str, int], list[DataQualityFinding]]:
    findings: list[DataQualityFinding] = []
    counts: dict[str, int] = {}
    for name, ent in policy.entities.items():
        table = _q(ent.table)
        counts[ent.table] = repo.scalar_rows("COUNT", f"SELECT count(*) FROM {table}", {})[0][0]
        keys = ", ".join(_q(k) for k in ent.key)
        dupes = repo.scalar_rows("KEY_UNIQUE", f"SELECT {keys}, count(*) FROM {table} GROUP BY {keys} HAVING count(*) > 1", {})
        for row in dupes:
            findings.append(DataQualityFinding(
                check="key_uniqueness", entity=name, severity=Severity.BLOCKING,
                message=f"{ent.table}: key {dict(zip(ent.key, row[:-1]))} appears {row[-1]} times.",
                record_ids=(str(row[0]),)))

    for rel in policy.relationships:
        src, dst = policy.entities[rel.from_entity], policy.entities[rel.to_entity]
        src_id = _q(src.key[0])
        if "+" in rel.via:  # composite: constant source system + column, e.g. 'WMS + raw_sku'
            const, col = (part.strip() for part in rel.via.split("+"))
            sql = (f"SELECT f.{src_id}, f.{_q(col)} FROM {_q(src.table)} f WHERE NOT EXISTS (SELECT 1 FROM {_q(dst.table)} t "
                   f"WHERE t.{_q(dst.key[0])} = $const AND t.{_q(dst.key[1])} = f.{_q(col)}) ORDER BY 1")
            orphans = repo.scalar_rows("REF_INTEGRITY", sql, {"const": const})
        else:
            col = rel.via
            sql = (f"SELECT f.{src_id}, f.{_q(col)} FROM {_q(src.table)} f WHERE f.{_q(col)} IS NULL OR NOT EXISTS "
                   f"(SELECT 1 FROM {_q(dst.table)} t WHERE t.{_q(dst.key[0])} = f.{_q(col)}) ORDER BY 1")
            orphans = repo.scalar_rows("REF_INTEGRITY", sql, {})
        if orphans:
            findings.append(DataQualityFinding(
                check="referential_integrity", entity=rel.from_entity, severity=Severity.BLOCKING,
                message=f"{len(orphans)} {src.table} row(s) have {rel.via} with no matching {rel.to_entity}: "
                        + ", ".join(f"{r[0]} ({r[1]})" for r in orphans[:10]),
                record_ids=tuple(str(r[0]) for r in orphans)))

    # Free-text fields that reach the LLM prompt: flag instruction-like content (prompt injection via data).
    text_fields = repo.scalar_rows("TEXT_FIELDS", "SELECT 'Product', sku_id, name FROM products UNION ALL "
                                   "SELECT 'Store', store_id, name FROM stores UNION ALL "
                                   "SELECT 'SKUIdentity', source || ':' || raw_sku, raw_sku FROM sku_mapping", {})
    for entity, key, text in text_fields:
        hits = flag_instructions(text)
        if hits:
            findings.append(DataQualityFinding(
                check="suspicious_text", entity=entity, severity=Severity.WARNING,
                message=f"{key}: text looks like an instruction ({', '.join(hits)}); it is redacted before reaching the LLM.",
                record_ids=(str(key),)))

    aliased = repo.scalar_rows("ALIASES", "SELECT m.source, count(*), min(i.raw_sku), min(m.sku_id) FROM "
                               "(SELECT 'ERP' AS source, raw_sku FROM inventory_erp UNION ALL "
                               "SELECT 'WMS', raw_sku FROM inventory_wms) i JOIN sku_mapping m "
                               "ON m.source = i.source AND m.raw_sku = i.raw_sku WHERE m.raw_sku <> m.sku_id "
                               "GROUP BY m.source ORDER BY m.source", {})
    for source, n, example_raw, example_sku in aliased:
        findings.append(DataQualityFinding(
            check="sku_format", entity="SKUIdentity", severity=Severity.INFO,
            message=f"{n} {source} rows use a different SKU format (e.g. '{example_raw}' -> {example_sku}); "
                    "normalised through sku_mapping, raw values preserved."))
    return counts, findings


def data_quality_report(service: PharmaOpsService) -> DataQualityReport:
    policy = service.policy
    counts, findings = _structural_checks(service.repo, policy)
    network = service.assess_stockout_risks(horizon_days=policy.planning.maximum_horizon_days)
    assert isinstance(network, NetworkRisk)
    for row in network.quality_exceptions:
        for issue in row.issues:
            if issue.severity in (Severity.BLOCKING, Severity.PROVISIONAL):
                findings.append(DataQualityFinding(
                    check=issue.code, entity=f"Store {row.store_id} / {row.sku_id}", severity=issue.severity,
                    message=issue.message, record_ids=issue.record_ids))
    seen: set[tuple[str, str]] = set()
    for row in (*network.ranked_risks, *network.quality_exceptions):
        for issue in row.issues:
            if issue.severity == Severity.WARNING and (issue.code, row.store_id + row.sku_id) not in seen:
                seen.add((issue.code, row.store_id + row.sku_id))
                findings.append(DataQualityFinding(
                    check=issue.code, entity=f"Store {row.store_id} / {row.sku_id}", severity=issue.severity,
                    message=issue.message, record_ids=issue.record_ids))
    order = {Severity.BLOCKING: 0, Severity.PROVISIONAL: 1, Severity.WARNING: 2, Severity.INFO: 3}
    findings.sort(key=lambda f: (order[f.severity], f.check, f.entity))
    return DataQualityReport(as_of=policy.as_of, data_version=service.data_version, row_counts=counts,
                             findings=tuple(findings))
