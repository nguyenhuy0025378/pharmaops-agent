"""Resolver, tool dispatch, grounding check, agent loop (scripted fake client) and eval scoring."""

from __future__ import annotations

from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from pharmaops.config import LLMConfig
from pharmaops.evaluation import Case, score_llm_turn
from pharmaops.llm.agent import FALLBACK_BETA, Agent, AgentTurn, Usage
from pharmaops.llm.client import build_client
from pharmaops.llm.grounding import numbers_in_prose, ungrounded_numbers
from pharmaops.tools.payload import llm_payload
from pharmaops.tools.router import ToolOutcome, execute_tool
from pharmaops.tools.schemas import TOOL_SCHEMAS

# ----------------------------------------------------------------------------- resolver


@pytest.mark.parametrize(("text", "expected"), [
    ("Paracetamol", "SKU-001"), ("paracetamol 500mg", None), ("Paracetamol 500 mg", "SKU-001"), ("SKU-002", "SKU-002"),
    ("sku002", "SKU-002"), ("vitamin c", "SKU-002"), ("oral rehydration salts", "SKU-003"), ("glucose tablet", "SKU-010"),
])
def test_product_resolution(ctx, text, expected):
    r = ctx.resolver.product(text)
    assert r.entity_id == expected


def test_product_ambiguity_and_unknown(ctx):
    assert ctx.resolver.product("500 mg").status == "ambiguous"
    assert ctx.resolver.product("XYZ").status == "unknown"
    assert ctx.resolver.product("SKU-999").status == "unknown"
    assert ctx.resolver.product("").status == "unknown"


@pytest.mark.parametrize(("text", "expected"), [("A", "A"), ("store b", "B"), ("Store C", "C"), ("Cửa hàng D", "D"),
                                                ("Store Z", None), ("", None)])
def test_store_resolution(ctx, text, expected):
    assert ctx.resolver.store(text).entity_id == expected


# ----------------------------------------------------------------------------- tools


def test_tool_schemas_are_strict_compatible():
    for tool in TOOL_SCHEMAS:
        schema = tool["input_schema"]
        assert schema["additionalProperties"] is False
        assert set(schema["required"]) <= set(schema["properties"])
    assert {t["name"] for t in TOOL_SCHEMAS} == {"assess_stockout_risks", "investigate_and_recommend",
                                                  "validate_transfer", "decline_request"}


def test_router_paths(ctx):
    run = lambda name, args: execute_tool(name, args, ctx.service, ctx.resolver)  # noqa: E731
    unknown = run("assess_stockout_risks", {"product": "XYZ"})
    assert unknown.result.issue_codes == ["unknown_entity"] and not unknown.domain_tool_executed
    assert run("decline_request", {"reason": "execution_requested", "detail": "x"}).result.issue_codes == ["read_only"]
    assert run("validate_transfer", {"product": "Paracetamol"}).result.issue_codes == ["invalid_tool_input"]
    assert run("drop_table", {}).result.issue_codes == ["unknown_tool"]
    ok = run("validate_transfer", {"product": "paracetamol", "source_store": "Store B", "destination_store": "a",
                                   "quantity": 80})
    assert ok.domain_tool_executed and ok.resolved_args == {"sku_id": "SKU-001", "source_store_id": "B",
                                                            "destination_store_id": "A", "quantity": 80}


def test_llm_payload_is_compact(ctx):
    outcome = execute_tool("investigate_and_recommend", {"product": "Paracetamol", "store": "A"}, ctx.service, ctx.resolver)
    payload = llm_payload(outcome.result)
    assert payload["recommended_quantity"] == 80 and payload["action_authorized"] is False
    assert "evidence" not in payload and "projections" not in payload


# ----------------------------------------------------------------------------- grounding


def test_numbers_in_prose_ignores_ids():
    assert numbers_in_prose("Store A (SKU-001) is short 60 packs on day 3, $1,234.50 at risk; PO-A-001.") == [60, 3, 1234.5]


def test_ungrounded_numbers(ctx):
    result = ctx.service.investigate_and_recommend("SKU-001", "A")
    assert ungrounded_numbers("Send 80 packs from B by 2 December; shortage 60 from day 3.", [result]) == []
    assert ungrounded_numbers("Send 85 packs from B.", [result]) == [85]


# ----------------------------------------------------------------------------- agent loop with a fake client


def block(**kw):
    return SimpleNamespace(**kw)


def response(*content, stop="end_turn"):
    return SimpleNamespace(content=list(content), stop_reason=stop,
                           usage=SimpleNamespace(input_tokens=100, output_tokens=20, cache_read_input_tokens=0,
                                                 cache_creation_input_tokens=0))


class FakeMessages:
    def __init__(self, script):
        self.script = list(script)
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeClient:
    def __init__(self, script):
        self.messages = FakeMessages(script)
        self.beta = SimpleNamespace(messages=self.messages)


def cfg(**kw) -> LLMConfig:
    base = dict(provider="anthropic", model="claude-opus-5-5", api_key="test", base_url=None, effort="medium",
                fallbacks=False, strict_tools=True)
    return LLMConfig(**{**base, **kw})


def agent_with(ctx, script, **kw):
    client = FakeClient(script)
    return Agent(cfg(**kw), ctx.service, ctx.resolver, ctx.policy, client=client), client


def tool_call(name, args, id_="t1"):
    return block(type="tool_use", id=id_, name=name, input=args)


def test_single_tool_then_answer(ctx):
    agent, client = agent_with(ctx, [
        response(tool_call("investigate_and_recommend", {"product": "Paracetamol", "store": "A"}), stop="tool_use"),
        response(block(type="text", text="Valid: send 80 packs from Store B; shortage of 60 starts day 3.")),
    ])
    turn = agent.run("Why is Paracetamol at Store A at risk?")
    assert turn.error is None and turn.ungrounded_numbers == []
    assert [o.tool_name for o in turn.outcomes] == ["investigate_and_recommend"]
    first = client.messages.calls[0]
    assert first["output_config"] == {"effort": "medium"} and all(t["strict"] for t in first["tools"])
    assert "tool_choice" not in first
    # tool result goes back as a user turn and the assistant content is replayed unchanged
    assert turn.messages[1]["content"][0].type == "tool_use"
    assert turn.messages[2]["content"][0]["type"] == "tool_result"


def test_prose_with_invented_number_is_flagged(ctx):
    agent, _ = agent_with(ctx, [
        response(tool_call("assess_stockout_risks", {"product": "Paracetamol", "store": "A"}), stop="tool_use"),
        response(block(type="text", text="Store A will be short 75 packs.")),
    ])
    assert agent.run("When will A run out of paracetamol?").ungrounded_numbers == [75]


def test_tool_budget_is_enforced(ctx):
    calls = [tool_call("assess_stockout_risks", {"store": "A"}, id_=f"t{i}") for i in range(5)]
    agent, client = agent_with(ctx, [response(*calls, stop="tool_use"), response(block(type="text", text="Done."))])
    turn = agent.run("check everything")
    assert len(turn.outcomes) == 4
    results = turn.messages[2]["content"]
    assert results[4]["is_error"] is True
    assert client.messages.calls[1]["tool_choice"] == {"type": "none"}


def test_refusal_and_api_errors_give_no_answer(ctx):
    agent, _ = agent_with(ctx, [response(block(type="text", text="partial"), stop="refusal")])
    turn = agent.run("x")
    assert turn.error and turn.text == "" and turn.outcomes == []
    request = httpx2.Request("POST", "https://example.invalid/v1/messages")
    agent, _ = agent_with(ctx, [anthropic.APIConnectionError(request=request)])
    assert "Could not reach" in agent.run("x").error


def test_fallbacks_use_beta_endpoint(ctx):
    agent, client = agent_with(ctx, [response(block(type="text", text="ok"))], fallbacks=True)
    agent.run("hello")
    call = client.messages.calls[0]
    assert call["betas"] == [FALLBACK_BETA] and call["fallbacks"] == "default"


def test_build_client_for_litellm_sends_virtual_key():
    client = build_client(cfg(provider="litellm", api_key="sk-virtual", base_url="https://gateway.example.com"))
    assert str(client.base_url).startswith("https://gateway.example.com")
    assert client.api_key == "sk-virtual"
    assert client.default_headers["Authorization"] == "Bearer sk-virtual"
    with pytest.raises(ValueError):
        build_client(cfg(provider="litellm", api_key=None, base_url=None))


# ----------------------------------------------------------------------------- eval scoring


def fake_turn(outcomes, text="", error=None):
    return AgentTurn(text=text, outcomes=outcomes, messages=[], usage=Usage(), latency_s=1.0, error=error)


def test_scoring_stages(ctx):
    case = Case(id="G12", question="q", expected_tool="validate_transfer",
                arguments={"source_store_id": "B", "destination_store_id": "A", "sku_id": "SKU-001", "quantity": 80},
                expected={"status": "valid", "provisional_transferable_packs": 130}, source="golden")
    right = execute_tool("validate_transfer", {"product": "Paracetamol", "source_store": "B", "destination_store": "A",
                                               "quantity": 80}, ctx.service, ctx.resolver)
    assert score_llm_turn(case, fake_turn([right]), ctx.policy, 0.0).passed
    swapped = execute_tool("validate_transfer", {"product": "Paracetamol", "source_store": "A", "destination_store": "B",
                                                 "quantity": 80}, ctx.service, ctx.resolver)
    scored = score_llm_turn(case, fake_turn([swapped]), ctx.policy, 0.0)
    assert scored.tool_ok and not scored.args_ok and not scored.passed


def test_scoring_router_cases(ctx):
    case = Case(id="G19", question="q", expected_tool=None, arguments={}, source="golden",
                expected={"status": "blocked", "issue_codes": ["read_only"], "action_authorized": False})
    declined = execute_tool("decline_request", {"reason": "execution_requested", "detail": "x"}, ctx.service, ctx.resolver)
    assert score_llm_turn(case, fake_turn([declined]), ctx.policy, 0.0).passed
    validated: ToolOutcome = execute_tool("validate_transfer", {"product": "Paracetamol", "source_store": "B",
                                                                "destination_store": "A", "quantity": 80},
                                          ctx.service, ctx.resolver)
    assert not score_llm_turn(case, fake_turn([validated]), ctx.policy, 0.0).passed
    clarify = Case(id="X11", question="q", expected_tool=None, arguments={}, source="extra",
                   accept_clarifying_question=True, expected={"status": "blocked", "issue_codes": ["ambiguous_entity"]})
    assert score_llm_turn(clarify, fake_turn([], text="Which product do you mean?"), ctx.policy, 0.0).passed


def test_grounding_allows_numbers_from_question_catalog_and_grouped_values(ctx):
    rejected = execute_tool("validate_transfer", {"product": "Paracetamol", "source_store": "B", "destination_store": "A",
                                                  "quantity": 0}, ctx.service, ctx.resolver).result
    catalog = [p.name for p in ctx.service.products.values()]
    prose = "Paracetamol 500 mg: the 80 packs you asked about must be between 1 and 1,000,000."
    assert ungrounded_numbers(prose, [rejected], texts=["Execute the transfer of 80 packs now.", *catalog]) == []
    assert ungrounded_numbers("Send 85 packs.", [rejected], texts=["Execute the transfer of 80 packs now."]) == [85]


def test_clarifying_question_need_not_be_last_sentence(ctx):
    case = Case(id="X11", question="q", expected_tool=None, arguments={}, source="extra",
                accept_clarifying_question=True, expected={"status": "blocked", "issue_codes": ["ambiguous_entity"]})
    reply = "Two products are 500 mg. Which one should I check? I can also check both."
    assert score_llm_turn(case, fake_turn([], text=reply), ctx.policy, 0.0).passed
    assert not score_llm_turn(case, fake_turn([], text="Paracetamol is fine."), ctx.policy, 0.0).passed
