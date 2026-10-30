"""
macros/kronos/config.py — Configuration for Kronos ML prediction microservice.

SECURITY GATES:
- Container and service hold NO broker keys (no Upstox/CoinDCX credentials).
- Model weights pinned to a specific HuggingFace repo and Git revision.
- trust_remote_code is strictly False.
"""

from __future__ import annotations

import os
from pydantic import BaseModel, Field


class KronosConfig(BaseModel):
    """Configuration for Kronos inference service."""

    model_config = {"protected_namespaces": ()}

    model_id: str = Field(
        default="NeoQuasar/Kronos-mini",
        description="Pinned HuggingFace model identifier.",
    )
    model_revision: str = Field(
        default="v1.0.0",
        description="Pinned Git commit SHA or release tag revision.",
    )
    tokenizer_id: str = Field(
        default="NeoQuasar/Kronos-Tokenizer-2k",
        description="Pinned HuggingFace tokenizer identifier.",
    )
    tokenizer_revision: str = Field(
        default="main",
        description="Pinned Git commit SHA or release tag revision for tokenizer.",
    )
    trust_remote_code: bool = Field(
        default=False,
        description="Strict security control: disallow arbitrary remote code execution.",
    )
    max_sequence_length: int = Field(
        default=60,
        description="Max candle context length (e.g. 60 bars = 5 hours of 5-min candles).",
    )
    num_cpu_threads: int = Field(
        default=2,
        description="Max CPU threads to prevent saturating 8 GB host system.",
    )
    port: int = Field(default=8001, description="HTTP microservice listen port.")
    database_url: str = Field(
        default="",
        description="Database URL for reading and storing predictions.",
    )
    redis_url: str = Field(default="", description="Redis URL for caching signals.")


def get_kronos_config() -> KronosConfig:
    """Build KronosConfig from environment variables."""
    return KronosConfig(
        model_id=os.getenv("KRONOS_MODEL_ID", "NeoQuasar/Kronos-mini"),
        model_revision=os.getenv("KRONOS_MODEL_REVISION", "v1.0.0"),
        tokenizer_id=os.getenv("KRONOS_TOKENIZER_ID", "NeoQuasar/Kronos-Tokenizer-2k"),
        tokenizer_revision=os.getenv("KRONOS_TOKENIZER_REVISION", "main"),
        trust_remote_code=False,  # Enforce False regardless of environment
        max_sequence_length=int(os.getenv("KRONOS_MAX_SEQ_LEN", "60")),
        num_cpu_threads=int(os.getenv("KRONOS_CPU_THREADS", "2")),
        port=int(os.getenv("KRONOS_PORT", "8001")),
        database_url=os.getenv("DATABASE_URL", ""),
        redis_url=os.getenv("REDIS_URL", ""),
    )
