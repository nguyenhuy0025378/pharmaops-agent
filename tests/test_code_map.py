"""Keep docs/CODE_MAP.md and the procedure classes honest."""

from __future__ import annotations

import importlib
import re

import pytest

from pharmaops.config import Paths
from pharmaops.procedures.service import PROCEDURES

ROOT = Paths().root
ROW = re.compile(r"`(src/pharmaops/[\w/]+\.py)` \| `([\w.]+)`")
ENTRIES = sorted(set(ROW.findall((ROOT / "docs" / "CODE_MAP.md").read_text())))


def test_code_map_has_entries():
    assert len(ENTRIES) > 50


@pytest.mark.parametrize(("path", "symbol"), ENTRIES, ids=[f"{p.split('/')[-1]}::{s}" for p, s in ENTRIES])
def test_code_map_entry_exists(path, symbol):
    module = importlib.import_module(path.removeprefix("src/").removesuffix(".py").replace("/", "."))
    obj = module
    for part in symbol.split("."):
        assert hasattr(obj, part), f"{path} has no {symbol}"
        obj = getattr(obj, part)


@pytest.mark.parametrize("procedure", PROCEDURES, ids=[p.name for p in PROCEDURES])
def test_every_yaml_step_has_a_step_method(policy, procedure):
    yaml_steps = list(policy.procedures[procedure.name].steps)
    assert procedure.implemented_steps() == yaml_steps  # same steps, declared in YAML order
