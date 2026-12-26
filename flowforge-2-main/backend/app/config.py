"""Central configuration (environment variables or a .env file in the project root)."""
import os
import secrets
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
PROJECT = BACKEND.parent


def _load_env():
    for p in (PROJECT / ".env", BACKEND / ".env"):
        if p.exists():
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env()


def _flag(name, default="0"):
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "on")


# --- database (PostgreSQL only)
DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://flowforge:flowforge@localhost:5432/flowforge")
DB_POOL_MAX = int(os.environ.get("DB_POOL_MAX", "20"))

# --- server
HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8000"))
PUBLIC_URL = os.environ.get("PUBLIC_URL", f"http://localhost:{PORT}").rstrip("/")
FRONTEND_DIR = Path(os.environ.get("FLOWFORGE_FRONTEND", PROJECT / "frontend"))
ALLOW_REGISTRATION = _flag("ALLOW_REGISTRATION", "1")
# Allow workflows to call localhost / private IPs (e.g. local Ollama). Keep OFF on public servers.
ALLOW_PRIVATE_NETWORK = _flag("ALLOW_PRIVATE_NETWORK", "0")

# --- execution engine
RUN_WORKER = _flag("RUN_WORKER", "1")            # run workers + scheduler inside the API process
WORKER_CONCURRENCY = int(os.environ.get("WORKER_CONCURRENCY", "4"))
LEASE_SECONDS = int(os.environ.get("LEASE_SECONDS", "30"))       # a crashed worker's job is re-claimed after this
MAX_ATTEMPTS = int(os.environ.get("MAX_ATTEMPTS", "3"))          # crash-recovery attempts per execution
EXEC_TIMEOUT = int(os.environ.get("EXECUTION_TIMEOUT", "600"))   # seconds of compute per attempt
EXEC_KEEP = int(os.environ.get("EXECUTIONS_KEEP", "1000"))       # newest executions kept per user
EXEC_MAX_AGE_DAYS = int(os.environ.get("EXECUTIONS_MAX_AGE_DAYS", "30"))
WAIT_INLINE_MAX = 30                                             # Wait nodes longer than this are parked in the DB
MAX_ITEMS = 5000
MAX_OUTPUT_BYTES = 8_000_000


def _secret():
    s = os.environ.get("FLOWFORGE_SECRET", "").strip()
    if s:
        return s
    # Dev fallback only: a stable per-machine file. Set FLOWFORGE_SECRET in production!
    f = PROJECT / ".dev-secret"
    if not f.exists():
        f.write_text(secrets.token_urlsafe(48))
    return f.read_text().strip()


SECRET = _secret()
