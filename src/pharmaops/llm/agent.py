"""Steps 1 UNDERSTAND + 7 ANSWER: the bounded tool-use loop over the Anthropic Messages API.

The model reads the question, picks one of four strict-schema tools and fills arguments
with what the user said. Code resolves entities, computes every number and builds the
evidence. The model's closing prose is optional and non-authoritative: the UI renders
status, numbers and authorisation from the typed results, and every number in the prose
is checked against them (llm/grounding.py).

Hosting note: we run the loop ourselves (not Managed Agents) because the tools read a
local read-only DuckDB file and the loop must work through a LiteLLM gateway.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anthropic

from pharmaops.config import LLMConfig
from pharmaops.llm.client import build_client
from pharmaops.llm.grounding import ungrounded_numbers
from pharmaops.llm.guardrails import flag_instructions, wrap_untrusted
from pharmaops.llm.prompt import build_system_prompt
from pharmaops.observability.audit import AuditLog
from pharmaops.observability.tracing import TraceLog, new_turn_id, traced_execute
from pharmaops.ontology.policy import Policy
from pharmaops.procedures.service import PharmaOpsService
from pharmaops.tools.payload import llm_payload
from pharmaops.tools.resolver import EntityResolver
from pharmaops.tools.router import ToolOutcome
from pharmaops.tools.schemas import DOMAIN_TOOLS, TOOL_SCHEMAS

log = logging.getLogger("pharmaops.agent")

FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_MODEL_CALLS = 6
TURN_BUDGET_S = 120.0



@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    model_calls: int = 0

    def add(self, usage: Any) -> None:
        self.model_calls += 1
        if usage is None:
            return
        self.input_tokens += getattr(usage, "input_tokens", 0) or 0
        self.output_tokens += getattr(usage, "output_tokens", 0) or 0
        self.cache_read_input_tokens += getattr(usage, "cache_read_input_tokens", 0) or 0
        self.cache_creation_input_tokens += getattr(usage, "cache_creation_input_tokens", 0) or 0

    def cost_usd(self, cfg: LLMConfig) -> float:
        """Rough estimate at configured list prices (cache writes ~1.25x, reads ~0.1x of input)."""
        input_cost = (self.input_tokens + 1.25 * self.cache_creation_input_tokens + 0.1 * self.cache_read_input_tokens)
        return round((input_cost * cfg.input_usd_per_mtok + self.output_tokens * cfg.output_usd_per_mtok) / 1e6, 5)


@dataclass
class AgentTurn:
    text: str
    outcomes: list[ToolOutcome]
    messages: list[dict[str, Any]]  # full history to pass into the next turn
    usage: Usage
    latency_s: float
    error: str | None = None
    ungrounded_numbers: list[float] = field(default_factory=list)
    stop_reason: str | None = None
    input_flags: list[str] = field(default_factory=list)  # instruction-like phrasing found in the question
    turn_id: str | None = None  # key into audit.jsonl and trace.jsonl
    session_id: str | None = None

    @property
    def domain_outcomes(self) -> list[ToolOutcome]:
        return [o for o in self.outcomes if o.tool_name in DOMAIN_TOOLS]


class Agent:
    def __init__(self, cfg: LLMConfig, service: PharmaOpsService, resolver: EntityResolver, policy: Policy,
                 client: Any = None, log_dir: Path | None = None) -> None:
        self.cfg = cfg
        self.service = service
        self.resolver = resolver
        self.policy = policy
        self.client = client if client is not None else build_client(cfg)
        self.system = build_system_prompt(service.products.values(), service.stores.values(), policy,
                                          cfg.max_tool_calls)
        self.tools = [{**t, "strict": True} if cfg.strict_tools else dict(t) for t in TOOL_SCHEMAS]
        self.audit = AuditLog((log_dir / "audit.jsonl") if log_dir else None)
        self.trace = TraceLog((log_dir / "trace.jsonl") if log_dir else None)

    def _create(self, messages: list[dict[str, Any]], allow_tools: bool) -> Any:
        kwargs: dict[str, Any] = {
            "model": self.cfg.model,
            "max_tokens": self.cfg.max_tokens,
            "system": [{"type": "text", "text": self.system, "cache_control": {"type": "ephemeral"}}],
            "tools": self.tools,
            "messages": messages,
        }
        if not allow_tools:
            kwargs["tool_choice"] = {"type": "none"}
        if self.cfg.effort:
            kwargs["output_config"] = {"effort": self.cfg.effort}
        if self.cfg.fallbacks:
            # Server-side refusal fallback: if the model declines on a safety classifier, the API retries
            # on a fallback model inside the same call. Direct Anthropic API only.
            return self.client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **kwargs)
        return self.client.messages.create(**kwargs)

    def run(self, user_text: str, history: list[dict[str, Any]] | None = None, channel: str = "chat",
            session_id: str | None = None) -> AgentTurn:
        messages: list[dict[str, Any]] = [*(history or []), {"role": "user", "content": user_text}]
        outcomes: list[ToolOutcome] = []
        usage = Usage()
        started = time.monotonic()
        tool_calls = 0
        text, error, stop = "", None, None
        input_flags = flag_instructions(user_text)  # flagged and audited, not rewritten; rules still apply
        turn_id = new_turn_id()
        ids = {"session_id": session_id, "turn_id": turn_id, "channel": channel}
        model_calls = 0

        for _ in range(MAX_MODEL_CALLS):
            if time.monotonic() - started > TURN_BUDGET_S:
                error = f"Stopped: turn exceeded {TURN_BUDGET_S:.0f}s."
                break
            model_calls += 1
            call_started = time.monotonic()
            try:
                response = self._create(messages, allow_tools=tool_calls < self.cfg.max_tool_calls)
            except anthropic.AuthenticationError:
                error = "LLM authentication failed - check the API key / virtual key."
                break
            except anthropic.NotFoundError as exc:
                error = f"Model or endpoint not found ({self.cfg.model}): {exc.message}"
                break
            except anthropic.RateLimitError:
                error = "LLM rate limit reached - try again shortly."
                break
            except anthropic.BadRequestError as exc:
                error = f"LLM rejected the request: {exc.message}"
                break
            except anthropic.APIStatusError as exc:
                error = f"LLM service error {exc.status_code}: {exc.message}"
                break
            except anthropic.APIConnectionError:
                error = "Could not reach the LLM endpoint (network or base URL)."
                break
            finally:
                if error:
                    self.trace.model_call(**ids, index=model_calls, stop_reason=None, tool_uses=[], input_tokens=0,
                                          output_tokens=0, ms=(time.monotonic() - call_started) * 1000, error=error)

            usage.add(getattr(response, "usage", None))
            stop = response.stop_reason
            u = getattr(response, "usage", None)
            self.trace.model_call(
                **ids, index=model_calls, stop_reason=stop,
                tool_uses=[f"{b.name}({json.dumps(b.input, default=str)})" for b in response.content
                           if getattr(b, "type", None) == "tool_use"],
                input_tokens=getattr(u, "input_tokens", 0) or 0, output_tokens=getattr(u, "output_tokens", 0) or 0,
                ms=(time.monotonic() - call_started) * 1000)
            # Keep the full content (thinking, fallback and tool_use blocks) so the next request replays it unchanged.
            messages.append({"role": "assistant", "content": response.content})
            if stop == "refusal":
                error = "The model declined this request; no answer was generated."
                break
            if stop == "max_tokens":
                error = "The model hit its output limit; no tool was run from the truncated turn."
                break
            tool_uses = [b for b in response.content if getattr(b, "type", None) == "tool_use"]
            if stop == "pause_turn":
                continue
            if stop != "tool_use" or not tool_uses:
                text = "\n".join(b.text for b in response.content if getattr(b, "type", None) == "text").strip()
                break

            results = []
            for block in tool_uses:
                tool_calls += 1
                if tool_calls > self.cfg.max_tool_calls:
                    results.append({"type": "tool_result", "tool_use_id": block.id, "is_error": True,
                                    "content": f"Tool budget of {self.cfg.max_tool_calls} calls reached; answer with what you have."})
                    continue
                outcome = traced_execute(block.name, dict(block.input or {}), self.service, self.resolver, self.trace,
                                         **ids, index=tool_calls)
                outcomes.append(outcome)
                result_block = {"type": "tool_result", "tool_use_id": block.id,
                                "content": json.dumps(wrap_untrusted(llm_payload(outcome.result)), default=str)}
                if outcome.error:  # internal failure: tell the model it is an error, so it reports instead of answering
                    result_block["is_error"] = True
                results.append(result_block)
            messages.append({"role": "user", "content": results})
        else:
            error = error or f"Stopped after {MAX_MODEL_CALLS} model calls."

        latency = time.monotonic() - started
        as_of = self.policy.as_of
        catalog = [p.name for p in self.service.products.values()] + [st.name for st in self.service.stores.values()]
        ungrounded = ungrounded_numbers(text, [o.result for o in outcomes],
                                        extra=[as_of.year, as_of.month, as_of.day],
                                        texts=[user_text, *catalog]) if text else []
        record = self.audit.write(
            session_id=session_id, turn_id=turn_id, channel=channel, question=user_text, outcomes=outcomes, policy_version=self.policy.version,
            data_version=self.service.data_version, provider=self.cfg.provider, model=self.cfg.model,
            effort=self.cfg.effort, answer=text, input_flags=input_flags, ungrounded_numbers=ungrounded, error=error,
            latency_s=latency, usage=vars(usage), cost_usd=usage.cost_usd(self.cfg))
        return AgentTurn(text=text, outcomes=outcomes, messages=messages, usage=usage, latency_s=latency,
                         error=error, ungrounded_numbers=ungrounded, stop_reason=stop, input_flags=input_flags,
                         turn_id=record["turn_id"], session_id=session_id)
