"""Process configuration read from the environment.

Server URLs for MCP routers are resolved by the registry, never supplied by the model.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path

SYSTEM_PROMPT_PATH = Path(__file__).with_name("system.md")


def _env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None:
        raise RuntimeError(f"missing required environment variable {name}")
    return value


@dataclass(frozen=True)
class Settings:
    database_url: str
    mock_api_url: str
    internal_token_secret: str
    session_secret: str
    demo_date: date
    demo_mode: bool
    livekit_url: str
    livekit_api_key: str
    livekit_api_secret: str
    agent_name: str
    llm_model: str
    stt_model: str
    tts_model: str
    tts_voice: str
    langfuse_public_key: str
    langfuse_secret_key: str
    langfuse_base_url: str
    turn_deadline_s: float

    @property
    def prompt_revision(self) -> str:
        return prompt_revision()


@lru_cache(maxsize=1)
def settings() -> Settings:
    return Settings(
        database_url=_env("DATABASE_URL", "postgresql://finserve:finserve@localhost:5432/finserve"),
        mock_api_url=_env("MOCK_API_URL", "http://mock-api:8200"),
        internal_token_secret=_env("INTERNAL_TOKEN_SECRET", "dev-internal-secret-change-me-0123456789"),
        session_secret=_env("SESSION_SECRET", "dev-session-secret-change-me-0123456789"),
        demo_date=date.fromisoformat(_env("DEMO_DATE", "2026-12-10")),
        demo_mode=_env("DEMO_MODE", "true").lower() == "true",
        livekit_url=_env("LIVEKIT_URL", ""),
        livekit_api_key=_env("LIVEKIT_API_KEY", ""),
        livekit_api_secret=_env("LIVEKIT_API_SECRET", ""),
        agent_name=_env("AGENT_NAME", "finserve"),
        llm_model=_env("LLM_MODEL", "google/gemini-2.5-flash"),
        stt_model=_env("STT_MODEL", "deepgram/nova-3"),
        tts_model=_env("TTS_MODEL", "cartesia/sonic-3"),
        tts_voice=_env("TTS_VOICE", "9626c31c-bec5-4cca-baa8-f8ba9e84c8bc"),
        langfuse_public_key=_env("LANGFUSE_PUBLIC_KEY", ""),
        langfuse_secret_key=_env("LANGFUSE_SECRET_KEY", ""),
        langfuse_base_url=_env("LANGFUSE_BASE_URL", "https://cloud.langfuse.com"),
        turn_deadline_s=float(_env("TURN_DEADLINE_S", "8")),
    )


@lru_cache(maxsize=1)
def prompt_revision() -> str:
    """Short content hash of system.md, recorded with every live evaluation and trace."""
    return hashlib.sha256(SYSTEM_PROMPT_PATH.read_bytes()).hexdigest()[:10]
