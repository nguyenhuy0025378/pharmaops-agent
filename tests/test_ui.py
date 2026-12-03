"""Streamlit rendering, run headlessly with AppTest."""

from __future__ import annotations

from streamlit.testing.v1 import AppTest

SCRIPT = '''
from pharmaops.bootstrap import build_context
from pharmaops.tools.router import execute_tool
from pharmaops.ui.components import render_turn

ctx = build_context()
call = execute_tool("assess_stockout_risks", {"product": "Paracetamol", "store": "A"}, ctx.service, ctx.resolver)
render_turn({"question": "q", "text": "", "outcomes": [call, call], "ref": "t-same"})
'''


def test_same_tool_call_twice_in_one_turn_renders(tmp_path):
    script = tmp_path / "page.py"
    script.write_text(SCRIPT)
    at = AppTest.from_file(str(script), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    assert len(at.toggle) == 2  # one evidence toggle per call, distinct keys
    at.toggle[1].set_value(True).run()
    assert not at.exception and any(m.value.startswith("- formula") for m in at.markdown)
