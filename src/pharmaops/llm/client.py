"""Step 1 UNDERSTAND (connection): the Anthropic SDK client for either provider.

* ``anthropic`` - direct Anthropic API (ANTHROPIC_API_KEY or any credential the SDK resolves).
* ``litellm``   - a LiteLLM gateway serving the Anthropic Messages API at <base>/v1/messages, with a virtual key.
"""

from __future__ import annotations

from typing import Any

import anthropic

from pharmaops.config import LLMConfig


def build_client(cfg: LLMConfig) -> anthropic.Anthropic:
    """Anthropic SDK client for either provider."""
    if cfg.provider == "litellm":
        if not (cfg.base_url and cfg.api_key):
            raise ValueError("LiteLLM provider needs LITELLM_BASE_URL and LITELLM_API_KEY")
        # LiteLLM serves the Anthropic Messages API at <base>/v1/messages. Gateways differ in which
        # header carries the virtual key, so send it as x-api-key (api_key) and as a Bearer token.
        return anthropic.Anthropic(base_url=cfg.base_url, api_key=cfg.api_key,
                                   default_headers={"Authorization": f"Bearer {cfg.api_key}"},
                                   timeout=cfg.request_timeout_s, max_retries=2)
    kwargs: dict[str, Any] = {"timeout": cfg.request_timeout_s, "max_retries": 2}
    if cfg.api_key:
        kwargs["api_key"] = cfg.api_key
    if cfg.base_url:
        kwargs["base_url"] = cfg.base_url
    return anthropic.Anthropic(**kwargs)
