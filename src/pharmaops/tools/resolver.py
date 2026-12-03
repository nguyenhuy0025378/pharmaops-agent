"""Deterministic entity resolution: free-text product/store mentions -> canonical IDs.

The LLM passes what the user wrote; this code decides what it means. Unknown or ambiguous
mentions are never guessed - they come back as ``unknown`` / ``ambiguous`` with candidates.
At 10,000 SKUs this becomes a search index; the contract stays the same.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

from pharmaops.models import Product, Store

_STORE_PREFIXES = ("store", "shop", "branch", "pharmacy", "cua hang", "nha thuoc", "chi nhanh")


def _fold(text: str) -> str:
    """Lowercase, strip accents (Vietnamese included) and punctuation, collapse spaces."""
    text = unicodedata.normalize("NFKD", text.replace("đ", "d").replace("Đ", "D"))
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).lower()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", text)).strip()


def _stem(token: str) -> str:
    return token[:-1] if len(token) > 3 and token.endswith("s") else token


@dataclass(frozen=True)
class Resolution:
    status: Literal["resolved", "ambiguous", "unknown"]
    text: str
    entity_id: str | None = None
    candidates: tuple[str, ...] = ()


class EntityResolver:
    def __init__(self, products: list[Product], stores: list[Store]) -> None:
        self._products = {p.sku_id: p for p in products}
        self._stores = {s.store_id: s for s in stores}

    def product(self, text: str | None) -> Resolution:
        raw = (text or "").strip()
        folded = _fold(raw)
        if not folded:
            return Resolution("unknown", raw)
        compact = folded.replace(" ", "")
        digits = re.fullmatch(r"sku0*(\d+)", compact)
        if digits:
            sku = f"SKU-{int(digits.group(1)):03d}"
            return Resolution("resolved", raw, sku) if sku in self._products else Resolution("unknown", raw)
        exact = [p.sku_id for p in self._products.values() if _fold(p.name) == folded]
        if len(exact) == 1:
            return Resolution("resolved", raw, exact[0])
        wanted = {_stem(t) for t in folded.split()}
        matches = [p.sku_id for p in self._products.values()
                   if wanted <= {_stem(t) for t in _fold(p.name).split()}]
        if len(matches) == 1:
            return Resolution("resolved", raw, matches[0])
        if matches:
            return Resolution("ambiguous", raw, candidates=tuple(f"{m} ({self._products[m].name})" for m in matches))
        return Resolution("unknown", raw)

    def store(self, text: str | None) -> Resolution:
        raw = (text or "").strip()
        folded = _fold(raw)
        for prefix in _STORE_PREFIXES:
            if folded.startswith(prefix + " "):
                folded = folded[len(prefix) + 1:]
        if not folded:
            return Resolution("unknown", raw)
        by_id = [s for s in self._stores if s.lower() == folded]
        by_name = [s.store_id for s in self._stores.values() if _fold(s.name) == _fold(raw)]
        hits = sorted(set(by_id + by_name))
        if len(hits) == 1:
            return Resolution("resolved", raw, hits[0])
        if hits:
            return Resolution("ambiguous", raw, candidates=tuple(hits))
        return Resolution("unknown", raw)
