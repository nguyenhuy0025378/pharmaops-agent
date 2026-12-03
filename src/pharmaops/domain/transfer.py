"""Step 5 SIMULATE (transfers): what a source can give without hurting itself. Pure functions.

Shelf life on arrival (INV-005), FEFO picking, and the source's own safety stock every day (INV-003)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from pharmaops.domain.projection import Arrival, Projection, project
from pharmaops.domain.reconcile import Lot


def split_by_shelf_life(lots: Sequence[Lot], arrival_date: date, minimum_days: int) -> tuple[list[Lot], list[Lot]]:
    """(eligible, too_short): a lot may travel only with >= minimum_days left on arrival (INV-005)."""
    eligible = [lot for lot in lots if (lot.expiry_date - arrival_date).days >= minimum_days]
    too_short = [lot for lot in lots if (lot.expiry_date - arrival_date).days < minimum_days]
    return eligible, too_short


def take_fefo(lots: Sequence[Lot], quantity: int) -> list[Lot]:
    """Pick ``quantity`` packs from the earliest-expiring lots."""
    taken: list[Lot] = []
    remaining = quantity
    for lot in sorted(lots, key=lambda x: (x.expiry_date, x.batch_id)):
        if remaining <= 0:
            break
        take = min(lot.quantity, remaining)
        taken.append(Lot(lot.batch_id, take, lot.expiry_date))
        remaining -= take
    if remaining > 0:
        raise ValueError(f"cannot take {quantity} packs from lots holding {quantity - remaining}")
    return taken


def remove_lots(lots: Sequence[Lot], taken: Sequence[Lot]) -> list[Lot]:
    out_by_batch = {t.batch_id: t.quantity for t in taken}
    left = []
    for lot in lots:
        qty = lot.quantity - out_by_batch.get(lot.batch_id, 0)
        if qty > 0:
            left.append(Lot(lot.batch_id, qty, lot.expiry_date))
    return left


@dataclass(frozen=True)
class SourceCheck:
    feasible: bool
    day0_stock: int
    projection: Projection
    reason: str | None


def check_source(
    lots_after_transfer: Sequence[Lot],
    arrivals: Sequence[Arrival],
    demand: Mapping[int, int],
    protection_days: int,
    safety_stock: int,
    as_of_date: date,
) -> SourceCheck:
    """Source must meet all its own demand and stay >= safety stock every day, day 0 included (INV-003)."""
    day0 = sum(lot.quantity for lot in lots_after_transfer)
    proj = project(lots_after_transfer, arrivals, demand, protection_days, as_of_date)
    if day0 < safety_stock:
        return SourceCheck(False, day0, proj, f"day 0 stock {day0} < safety stock {safety_stock}")
    for d in proj.days:
        if d.unmet > 0:
            return SourceCheck(False, day0, proj, f"day {d.day}: source itself would miss {d.unmet} packs of demand")
        if d.closing < safety_stock:
            return SourceCheck(False, day0, proj, f"day {d.day}: closing stock {d.closing} < safety stock {safety_stock}")
    return SourceCheck(True, day0, proj, None)


def max_transferable(
    lots: Sequence[Lot],
    eligible: Sequence[Lot],
    arrivals: Sequence[Arrival],
    demand: Mapping[int, int],
    protection_days: int,
    safety_stock: int,
    as_of_date: date,
) -> int:
    """Largest quantity the source can send now.

    Plain enumeration from the largest candidate down: at demo scale it is instant and
    obviously correct. (Feasibility is monotone in quantity, so binary search is the
    drop-in optimisation if lot counts grow.)
    """
    for qty in range(sum(lot.quantity for lot in eligible), 0, -1):
        remaining = remove_lots(lots, take_fefo(eligible, qty))
        if check_source(remaining, arrivals, demand, protection_days, safety_stock, as_of_date).feasible:
            return qty
    return 0


def arrival_date(as_of_date: date, transit_days: int) -> date:
    return as_of_date + timedelta(days=transit_days)
