"""Post-hoc check that every number in the LLM's prose appears in a tool result.

The LLM is not the source of any number, but it rewrites results into prose and could
mis-copy one. This check flags any standalone number in the reply that does not occur
anywhere in the typed results (values, evidence, dates). It cannot catch numbers written
as words or a correct number attached to the wrong thing - it is a tripwire, not a proof.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable

from pydantic import BaseModel

_PROSE_NUMBER = re.compile(r"(?<![\w.\-/])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?![\w\-/])")
# Numbers inside results: digit runs not glued to letters (so hashes like '4b0e75fa' and times like
# '01T09' do not leak in), but date parts and ID suffixes separated by '-' do count.
_ANY_NUMBER = re.compile(r"(?<![A-Za-z\d.])\d+(?:\.\d+)?(?![A-Za-z\d])")


def _to_float(whole: str, frac: str | None) -> float:
    return float(whole.replace(",", "") + (frac or ""))


def numbers_in_prose(text: str) -> list[float]:
    return [_to_float(m.group(1), m.group(2)) for m in _PROSE_NUMBER.finditer(text)]


def allowed_numbers(results: Iterable[BaseModel], extra: Iterable[float] = ()) -> set[float]:
    allowed = set(extra)
    for result in results:
        dumped = json.dumps(result.model_dump(mode="json"))
        allowed.update(float(x) for x in _ANY_NUMBER.findall(dumped))
    return allowed


def ungrounded_numbers(text: str, results: Iterable[BaseModel], extra: Iterable[float] = ()) -> list[float]:
    allowed = allowed_numbers(results, extra)
    seen: list[float] = []
    for n in numbers_in_prose(text):
        if n not in allowed and n not in seen:
            seen.append(n)
    return seen
