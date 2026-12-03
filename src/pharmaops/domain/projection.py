"""Step 5 SIMULATE: the day-by-day inventory projection. Pure functions.

Order within a day: drop expired lots, receive arrivals, sell first-expired-first-out (FEFO).
Unmet demand is a lost sale, not a backorder; stock never goes negative.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from pharmaops.domain.reconcile import Lot
from pharmaops.models import DayProjection

NEVER_EXPIRES = date.max  # confirmed POs are modelled as fresh stock beyond the horizon (demo assumption)


@dataclass(frozen=True)
class Arrival:
    day: int
    quantity: int
    expiry_date: date
    source_id: str  # purchase order id or transferred batch id


@dataclass(frozen=True)
class Projection:
    days: tuple[DayProjection, ...]
    first_shortage_day: int | None
    unmet_packs: int

    def unmet_through(self, last_day: int) -> int:
        return sum(d.unmet for d in self.days if d.day <= last_day)

    @property
    def closing_stock(self) -> int:
        return self.days[-1].closing if self.days else 0


def project(
    lots: Sequence[Lot],
    arrivals: Sequence[Arrival],
    demand: Mapping[int, int],
    horizon: int,
    as_of_date: date,
) -> Projection:
    """Simulate stock day by day. Order within a day: expire, receive, sell (FEFO).

    Unmet demand is a lost sale, not a backorder; stock never goes negative.
    """
    stock: list[list] = [[lot.expiry_date, lot.batch_id, lot.quantity] for lot in lots if lot.quantity > 0]
    rows: list[DayProjection] = []
    first_shortage: int | None = None
    total_unmet = 0
    for day in range(1, horizon + 1):
        today = as_of_date + timedelta(days=day)
        opening = sum(s[2] for s in stock)
        expired = sum(s[2] for s in stock if s[0] < today)
        stock = [s for s in stock if s[0] >= today]
        received = 0
        for a in arrivals:
            if a.day == day and a.quantity > 0:
                stock.append([a.expiry_date, a.source_id, a.quantity])
                received += a.quantity
        stock.sort(key=lambda s: (s[0], s[1]))
        available = sum(s[2] for s in stock)
        want = demand[day]
        sold = min(available, want)
        remaining = sold
        for s in stock:  # FEFO
            take = min(s[2], remaining)
            s[2] -= take
            remaining -= take
        stock = [s for s in stock if s[2] > 0]
        unmet = want - sold
        if unmet > 0 and first_shortage is None:
            first_shortage = day
        total_unmet += unmet
        rows.append(DayProjection(day=day, date=today, opening=opening, expired=expired, arrivals=received,
                                  demand=want, consumed=sold, unmet=unmet, closing=available - sold))
    return Projection(tuple(rows), first_shortage, total_unmet)
