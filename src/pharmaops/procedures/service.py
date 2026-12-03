"""PharmaOpsService: the three read-only entry points used by the tool router, the UI and the evaluation.

Each call creates a fresh procedure object (one per procedures.yaml procedure) and runs it:

    assess_stockout_risks      -> procedures/assess_stockout_risks.py      AssessStockoutRisks.run
    investigate_and_recommend  -> procedures/investigate_and_recommend.py  InvestigateAndRecommend.run
    validate_transfer          -> procedures/validate_transfer.py          ValidateTransfer.run
"""

from __future__ import annotations

from typing import Any

from pharmaops.models import NetworkRisk, PairRisk, Product, Recommendation, Store, TransferValidation
from pharmaops.ontology.policy import Policy
from pharmaops.procedures.assess_stockout_risks import AssessStockoutRisks
from pharmaops.procedures.base import Catalog, ProcedureContext
from pharmaops.procedures.investigate_and_recommend import InvestigateAndRecommend
from pharmaops.procedures.validate_transfer import ValidateTransfer
from pharmaops.storage.repository import InventoryRepository

PROCEDURES = (AssessStockoutRisks, InvestigateAndRecommend, ValidateTransfer)


class PharmaOpsService:
    def __init__(self, repo: InventoryRepository, policy: Policy) -> None:
        products, stores = repo.products(), repo.stores()
        self.repo = repo
        self.policy = policy
        self.catalog = Catalog(products={p.sku_id: p for p in products.rows},
                               stores={s.store_id: s for s in stores.rows},
                               traces=(products.trace, stores.trace))
        self._ctx = ProcedureContext(repo=repo, policy=policy, catalog=self.catalog)

    @property
    def products(self) -> dict[str, Product]:
        return self.catalog.products

    @property
    def stores(self) -> dict[str, Store]:
        return self.catalog.stores

    @property
    def data_version(self) -> str:
        return self.repo.data_version

    def assess_stockout_risks(self, horizon_days: int | None = None, store_id: str | None = None,
                              sku_id: str | None = None) -> PairRisk | NetworkRisk:
        return AssessStockoutRisks(self._ctx).run(horizon_days, store_id, sku_id)

    def investigate_and_recommend(self, sku_id: str, store_id: str, horizon_days: int | None = None) -> Recommendation:
        return InvestigateAndRecommend(self._ctx).run(sku_id, store_id, horizon_days)

    def validate_transfer(self, sku_id: str, source_store_id: str, destination_store_id: str, quantity: Any,
                          horizon_days: int | None = None) -> TransferValidation:
        return ValidateTransfer(self._ctx).run(sku_id, source_store_id, destination_store_id, quantity, horizon_days)
