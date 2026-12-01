"""One configuration for all three processes, read from FORGEFLOW_DESK_* environment variables.

Gateway and workers must agree on the answer model and its settings, because both compute the cache key from
them; the launcher (``python -m forgeflow.desk_service all``) passes one config to every child. A worker also
checks the model and the orchestration named in each job against its own and refuses a mismatch instead of caching
under a wrong key.
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass, fields
from pathlib import Path


def _flag(name: str, raw: str) -> bool:
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off", ""}:
        return False
    raise ValueError(f"FORGEFLOW_DESK_{name.upper()} must be true or false, not {raw!r}")


@dataclass(frozen=True)
class DeskConfig:
    redis_url: str = "redis://127.0.0.1:6379/0"
    amqp_url: str = "amqp://guest:guest@127.0.0.1:5672/"
    grpc_target: str = "127.0.0.1:50061"
    gateway_port: int = 8790
    ollama_url: str = "http://127.0.0.1:11434"
    model: str = "forgeflow-qwen3-8b-ctx16k"  # the same preference order as cited_answer.PREFERRED_MODELS
    # How model answers are produced (forgeflow.report_orchestration): single | self_check | verify | plan_verify.
    # plan_verify's planned search is a second Search carrying the planned report and the reworded query. Empty
    # means the default: report_orchestration.DEFAULT_MODE, or single with a model that truncates long prompts
    # (the only way that model can answer); asking for an orchestration with that model is refused.
    orchestration: str = ""
    subject: str = "desk-analyst"  # DEV_ONLY: the one identity the retrieval server knows
    reports_dir: str = str(Path.home() / "code" / "finreports")
    work_dir: str = str(Path(__file__).resolve().parents[3] / ".desk-service")
    top_k: int = 5
    # Rerank after hybrid retrieval in the retrieval server; off by default (preparation/s4/real-reports/rerank).
    rerank: bool = False
    prefetch: int = 2  # jobs one worker runs at once; match the model server's parallel slots
    max_queue: int = 200  # RabbitMQ x-max-length; beyond it a publish is nacked and the gateway answers 429
    max_attempts: int = 3  # tries per job for transient failures (retrieval server or model unreachable)
    retry_delay_ms: int = 2000  # how long a failed job waits in desk.ask.retry before it is tried again
    grpc_deadline_s: float = 30.0  # Search includes the optional gate, which is a model call
    model_timeout_s: float = 300.0
    cache_ttl_s: int = 24 * 3600
    job_ttl_s: int = 3600
    token_flush_ms: int = 80  # coalesce streamed tokens into one Redis event per interval
    queue: str = "desk.ask"

    def __post_init__(self) -> None:
        from ..report_orchestration import DEFAULT_MODE, SERVICE_MODES, TRUNCATING_MODELS

        if not self.orchestration:  # resolved here, so cache keys, job labels and to_env all carry the real mode
            object.__setattr__(self, "orchestration", "single" if self.model in TRUNCATING_MODELS else DEFAULT_MODE)
        if self.orchestration not in SERVICE_MODES:
            raise ValueError(f"orchestration must be one of {', '.join(SERVICE_MODES)}, not {self.orchestration!r}")
        if self.orchestration != "single" and self.model in TRUNCATING_MODELS:
            raise ValueError(f"{self.model} truncates long prompts without an error; orchestration needs the "
                             "16k-context tag forgeflow-qwen3-8b-ctx16k")

    @classmethod
    def from_env(cls, **overrides) -> DeskConfig:
        values = {}
        for field in fields(cls):
            raw = os.environ.get(f"FORGEFLOW_DESK_{field.name.upper()}")
            if raw is None:
                continue
            if isinstance(field.default, bool):  # bool("0") is True, so flags are spelled out
                values[field.name] = _flag(field.name, raw)
            else:
                values[field.name] = type(field.default)(raw) if not isinstance(field.default, str) else raw
        values.update({k: v for k, v in overrides.items() if v is not None})
        return cls(**values)

    def to_env(self) -> dict[str, str]:
        return {f"FORGEFLOW_DESK_{k.upper()}": str(v) for k, v in asdict(self).items()}

    @property
    def retry_queue(self) -> str:
        return f"{self.queue}.retry"

    @property
    def dead_queue(self) -> str:
        return f"{self.queue}.dead"
