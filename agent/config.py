"""Settings of the AI analyst. Everything can be changed in `.env`, nothing secret is in code."""

from __future__ import annotations

from ingestion.settings import ROOT, load_env

ENV = load_env()

# Any OpenAI-compatible service works: Groq, or Ollama at http://localhost:11434/v1.
MODEL = ENV.get("AGENT_MODEL") or "openai/gpt-oss-120b"
BASE_URL = ENV.get("AGENT_BASE_URL") or "https://api.groq.com/openai/v1"

MAX_ROWS = 50  # rows one query may return
QUERY_TIMEOUT_SECONDS = 20
MAX_STEPS = 6  # calls to the language model for one question
LOG_FILE = ROOT / "agent" / "logs" / "questions.jsonl"  # git-ignored


def reader_env() -> dict[str, str]:
    """The settings of the lake, with the analyst's read-only logins in place of the owner's."""
    missing = [name for name in ("AGENT_DB_PASSWORD", "AGENT_S3_SECRET") if not ENV.get(name)]
    if missing:
        raise SystemExit(f"Set {' and '.join(missing)} in .env, then create the logins: make agent-setup")
    return {
        **ENV,
        "DUCKLAKE_DB_USER": ENV.get("AGENT_DB_USER") or "agent_reader",
        "DUCKLAKE_DB_PASSWORD": ENV["AGENT_DB_PASSWORD"],
        "MINIO_ROOT_USER": ENV.get("AGENT_S3_USER") or "agent-reader",
        "MINIO_ROOT_PASSWORD": ENV["AGENT_S3_SECRET"],
    }
