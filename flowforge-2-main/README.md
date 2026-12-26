# FlowForge: self-hosted workflow automation (n8n / Zapier style)

FastAPI + PostgreSQL backend, no-build web UI (visual node editor), durable queue-based execution engine.

## Run it (Docker, 2 minutes)
```bash
cp .env.example .env        # set FLOWFORGE_SECRET and POSTGRES_PASSWORD
docker compose up --build   # open http://localhost:8000 and create your account (first user)
```
Local dev without Docker: start any PostgreSQL 14+, `export DATABASE_URL=postgresql://user:pass@localhost/flowforge`,
`cd backend && pip install -r requirements.txt && uvicorn app.main:app --reload`. Tables are created automatically.

## What is inside
| Area | How it works |
|---|---|
| **Durable engine** | Every execution is a row in PostgreSQL (`executions`) and every node writes a **checkpoint** (`execution_nodes`). Workers claim jobs with `FOR UPDATE SKIP LOCKED` and hold a lease with a heartbeat. If a worker or server dies, the lease expires, another worker re-claims the job and **resumes after the last finished node** (finished nodes never run again; the node that was in flight re-runs: at-least-once). After `MAX_ATTEMPTS` lost leases it fails. |
| **Long waits** | A Wait node over 30 s parks the execution in the DB (no worker held, survives restarts/deploys) and the scheduler resumes it. Up to 30 days. |
| **Real cron scheduler** | 5- or 6-field cron (seconds), `@daily`-style macros, ranges/steps/names, IANA time zones, plus intervals. Schedules live in `workflow_triggers`; due rows are claimed with `SKIP LOCKED` in the same transaction that enqueues the run, so each firing happens **once** even with many instances. After downtime a missed schedule runs once, then continues. |
| **Google OAuth2** | Authorization-code flow with **PKCE** and one-time `state`; refresh tokens encrypted at rest; access tokens auto-refreshed before each node runs. Nodes: **Gmail** (send / search / get / mark read), **Google Sheets** (read / append), **Calendar** (list / create), **Drive** (list). A generic *OAuth2 (any provider)* credential also works, and the HTTP Request node can use either. |
| **Node-level visualisation** | Editor: live status badges, item counts on every edge, click any node for its input/output JSON (click a value to copy its `{{ expression }}`). Execution page: replay of the exact graph that ran, per-node inspector, timeline waterfall, Retry. |
| **Other nodes** | Webhook (secret, sync respond), Schedule, HTTP, Set, IF, Switch, Filter, Merge, Sort, Limit, Dedupe, Split Out, Aggregate, Wait, Respond to Webhook, Execute Workflow (sub-workflows), AI Chat (OpenAI / Groq / OpenRouter / Together / Ollama), Claude, SMTP + IMAP email, Telegram, Slack, Discord, WhatsApp, RSS. Per-node retries, continue-on-error, disable. |
| **Expressions** | `{{ $json.a }}`, `{{ $node["X"].json.b }}`, filters `{{ $json.n \| upper }}`. Parsed with `ast` and whitelisted: no `eval`, no attribute escapes. |
| **Security** | scrypt passwords, signed tokens, Fernet-encrypted credentials, SSRF guard (blocks private IPs, re-checks redirects), login rate limit, CSP headers, size limits. |

## Connect Google (Gmail, Sheets…)
1. Google Cloud Console → create a project → enable the Gmail / Sheets / Calendar / Drive APIs you need.
2. *OAuth consent screen* (External, add yourself as a test user) → *Credentials → Create OAuth client ID → Web application*.
3. Add **Authorized redirect URI** = `PUBLIC_URL/api/oauth/callback` (the credential dialog shows the exact value).
4. In FlowForge: Credentials → New → *Google (OAuth2)* → paste client ID/secret → **Save & connect** → approve.
Google only accepts `https://` redirect URIs (except `localhost`), so use HTTPS when you deploy.

## Deploy
Any host that runs Docker + PostgreSQL works (Render, Railway, Fly.io, a VPS). Set `DATABASE_URL`, `FLOWFORGE_SECRET`, `PUBLIC_URL` (https). Put it behind HTTPS. To scale: `RUN_WORKER=0` on the web service and run `python -m app.worker` replicas.

## Tests
`cd backend && python -m unittest discover -s tests -v`: 21 tests, no database needed (engine crash-resume, long-wait parking, branching, retries, expressions, cron, OAuth PKCE/refresh/revoked, Gmail/Sheets/Calendar request building, SSRF).

## Honest status / limits
* The FastAPI + PostgreSQL layer (`app/api`, `db.py`, `worker.py`, `triggers.py`, `repo.py`) was written and import-checked, but **was not run against a real PostgreSQL in the build environment** (no network there). Expect to fix small SQL/typing issues on first boot; run `docker compose up` and tell me what fails.
* This is n8n-*style*, not an exact clone: no Code node (deliberately: arbitrary code = remote code execution), no community nodes, no multi-user sharing/projects, no pinned data, no Gmail *trigger* (poll with Schedule + Gmail search), loops are item-based (no cycles).
* In-flight nodes re-run after a crash, so make side-effect nodes idempotent where it matters.

## Forge AI (chat that builds workflows)

A purple **Forge AI** button sits at the bottom-right of the editor. It opens a chat panel on the right (the canvas shrinks, it is never covered). Describe a workflow in Hindi, Hinglish or English and Forge AI places the nodes, connects them, fills their settings and lays them out left to right. Follow-ups such as "time 7 ki jagah 8 kar do" edit the workflow that is on the canvas. It never runs anything by itself: you press **Test Run karo** (or **Khud edit karunga**).

How it works (all in the project's own formats, no new storage):

| Piece | File |
|---|---|
| Node catalog (built from `nodes.NODES`, so it can never list a node that does not exist), prompt, JSON parsing, validation, one repair round, conversion to native `nodes`/`edges`, auto layout | `backend/app/forge_ai.py` |
| `POST /api/forge-ai/chat` (uses the user's own saved AI credential; rate limited) | `backend/app/api/forge.py` |
| Floating button, chat panel, credential / Test Run actions | `frontend/js/forge-ai.js` (+ a small hook at the end of `frontend/js/editor.js`, styles at the end of `frontend/css/style.css`) |
| Tests (scripted fake model, no database or network) | `backend/tests/test_forge_ai.py` |

Rules it follows: only catalog nodes; the AI never writes secrets, tokens, phone numbers or email addresses (empty fields are reported in the chat, credentials are attached from the user's saved ones or requested with a button); if something is unclear it asks instead of guessing; invalid model output is sent back **once** for a fix, then the user gets a plain error and the canvas is untouched. Building over a non-empty canvas asks for confirmation, and every change is undoable with Ctrl+Z.

Requirements: at least one saved **AI provider** (Groq, OpenAI, OpenRouter, Gemini, Ollama...) or **Anthropic** credential. The gear icon in the panel picks the credential and model (stored in the browser). Optional server setting: `FORGE_AI_MODEL` (default model when the browser has none; providers such as Groq or OpenAI already have defaults).

Not available to Forge AI yet: Google nodes (Gmail, Sheets, Calendar, Drive) and Execute Workflow.
