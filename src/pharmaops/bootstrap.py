"""Composition root: wires configuration, ontology, repository, service and resolver together."""

from __future__ import annotations

from dataclasses import dataclass

from pharmaops.config import Paths
from pharmaops.ontology.policy import Policy, load_policy
from pharmaops.procedures.service import PharmaOpsService
from pharmaops.storage.importer import ensure_database
from pharmaops.storage.repository import DuckDBRepository
from pharmaops.tools.resolver import EntityResolver


@dataclass(frozen=True)
class AppContext:
    paths: Paths
    policy: Policy
    service: PharmaOpsService
    resolver: EntityResolver


def build_context(paths: Paths | None = None, rebuild_db: bool = False) -> AppContext:
    paths = paths or Paths()
    policy = load_policy(paths.ontology_dir)
    database = ensure_database(paths, rebuild=rebuild_db)
    repo = DuckDBRepository(database, display_tz=policy.as_of.tzinfo)
    service = PharmaOpsService(repo, policy)
    resolver = EntityResolver(list(service.products.values()), list(service.stores.values()))
    return AppContext(paths=paths, policy=policy, service=service, resolver=resolver)
