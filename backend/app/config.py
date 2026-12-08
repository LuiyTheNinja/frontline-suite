"""Runtime settings, read once from environment variables."""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _parse_tokens(raw: str) -> dict[str, str]:
    """'us-east-01:abc,eu-01:def' -> {'us-east-01': 'abc', 'eu-01': 'def'}.

    Use '*' as the server id for a token that may write to any server id.
    """
    tokens: dict[str, str] = {}
    for part in raw.split(","):
        part = part.strip()
        if not part or ":" not in part:
            continue
        server_id, token = part.split(":", 1)
        if server_id.strip() and token.strip():
            tokens[server_id.strip()] = token.strip()
    return tokens


@dataclass(frozen=True)
class Settings:
    db_path: str = field(default_factory=lambda: os.getenv("FLS_DB_PATH", "./data/frontline.db"))
    server_tokens: dict[str, str] = field(
        default_factory=lambda: _parse_tokens(os.getenv("FLS_SERVER_TOKENS", ""))
    )
    cors_origins: list[str] = field(
        default_factory=lambda: [
            o.strip() for o in os.getenv("FLS_CORS_ORIGINS", "*").split(",") if o.strip()
        ]
    )
    max_body_bytes: int = field(
        default_factory=lambda: int(os.getenv("FLS_MAX_BODY_BYTES", str(8 * 1024 * 1024)))
    )
    quantize_m: float = 25.0


def load_settings() -> Settings:
    return Settings()
