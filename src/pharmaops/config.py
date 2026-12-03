"""Runtime configuration: file locations and LLM provider settings.

Two LLM providers are supported, both through the official Anthropic Python SDK:

* ``anthropic`` - direct Anthropic API. Credentials come from ``ANTHROPIC_API_KEY``
  (or any credential the SDK resolves on its own, e.g. an ``ant auth login`` profile).
* ``litellm``   - a LiteLLM gateway exposing the Anthropic Messages API (``/v1/messages``).
  Needs ``LITELLM_BASE_URL`` and a virtual key in ``LITELLM_API_KEY``.

Pick one with ``PHARMAOPS_LLM_PROVIDER`` or ``--provider`` on the command line.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv

# Folder holding data/, ontology/, sql/ and build/. Defaults to the repository checkout; the Docker image
# sets PHARMAOPS_ROOT=/app explicitly so it does not depend on how the package was installed.
REPO_ROOT = Path(os.getenv("PHARMAOPS_ROOT") or Path(__file__).resolve().parents[2]).resolve()

Provider = Literal["anthropic", "litellm"]
PROVIDERS: tuple[Provider, ...] = ("anthropic", "litellm")
DEFAULT_MODEL = "claude-opus-5-5"


@dataclass(frozen=True)
class Paths:
    root: Path = REPO_ROOT

    @property
    def data_dir(self) -> Path:
        return self.root / "data"

    @property
    def ontology_dir(self) -> Path:
        return self.root / "ontology"

    @property
    def import_sql(self) -> Path:
        return self.root / "sql" / "import.sql"

    @property
    def database(self) -> Path:
        return self.root / "build" / "pharmaops.duckdb"

    @property
    def log_dir(self) -> Path:
        return self.root / "build" / "logs"


@dataclass(frozen=True)
class LLMConfig:
    provider: Provider
    model: str
    api_key: str | None
    base_url: str | None
    effort: str | None  # low | medium | high | xhigh | max; None = do not send
    fallbacks: bool  # server-side refusal fallback (direct Anthropic API only)
    strict_tools: bool
    max_tool_calls: int = 4
    request_timeout_s: float = 60.0
    max_tokens: int = 16000
    input_usd_per_mtok: float = 4.0
    output_usd_per_mtok: float = 20.0

    @property
    def is_configured(self) -> bool:
        if self.provider == "litellm":
            return bool(self.api_key and self.base_url)
        # The SDK can also resolve ANTHROPIC_AUTH_TOKEN or an `ant auth login` profile.
        return bool(self.api_key or os.getenv("ANTHROPIC_AUTH_TOKEN") or os.getenv("ANTHROPIC_PROFILE"))

    def describe(self) -> str:
        where = self.base_url or "api.anthropic.com"
        return f"{self.provider} · {self.model} · {where}"


def _flag(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def load_llm_config(provider: str | None = None) -> LLMConfig:
    """Read LLM settings from the environment (and .env). ``provider`` overrides the env."""
    load_dotenv(REPO_ROOT / ".env", override=False)
    chosen = (provider or os.getenv("PHARMAOPS_LLM_PROVIDER") or "anthropic").strip().lower()
    if chosen not in PROVIDERS:
        raise ValueError(f"Unknown LLM provider {chosen!r}; choose one of {', '.join(PROVIDERS)}")

    effort = os.getenv("PHARMAOPS_LLM_EFFORT", "medium").strip() or None
    common = dict(
        effort=effort,
        strict_tools=_flag("PHARMAOPS_STRICT_TOOLS", True),
        input_usd_per_mtok=float(os.getenv("PHARMAOPS_INPUT_USD_PER_MTOK", "4.0")),
        output_usd_per_mtok=float(os.getenv("PHARMAOPS_OUTPUT_USD_PER_MTOK", "20.0")),
    )
    if chosen == "litellm":
        return LLMConfig(
            provider="litellm",
            model=os.getenv("LITELLM_MODEL", DEFAULT_MODEL),
            api_key=os.getenv("LITELLM_API_KEY") or None,
            base_url=(os.getenv("LITELLM_BASE_URL") or "").rstrip("/") or None,
            # Gateways may not forward beta request fields, so fallbacks stay off here.
            fallbacks=False,
            **common,
        )
    return LLMConfig(
        provider="anthropic",
        model=os.getenv("PHARMAOPS_MODEL", DEFAULT_MODEL),
        api_key=os.getenv("ANTHROPIC_API_KEY") or None,
        base_url=os.getenv("ANTHROPIC_BASE_URL") or None,
        fallbacks=_flag("PHARMAOPS_REFUSAL_FALLBACKS", True),
        **common,
    )


def with_overrides(cfg: LLMConfig, **changes: object) -> LLMConfig:
    return replace(cfg, **changes)
