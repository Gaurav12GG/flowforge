"""FlowForge API (FastAPI). Run: uvicorn app.main:app --host 0.0.0.0 --port 8000"""
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

from . import config, db
from .api import core, forge, webhooks

SEC_HEADERS = {
    "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'",
}


@asynccontextmanager
async def lifespan(app):
    db.migrate()
    worker = sched = None
    if config.RUN_WORKER:
        from .triggers import TriggerScheduler
        from .worker import Worker
        worker, sched = Worker(), TriggerScheduler()
        worker.start()
        sched.start()
    yield
    for t in (worker, sched):
        if t is not None:
            t.stop_ev.set()
    db.close()


app = FastAPI(title="FlowForge", version=core.VERSION, lifespan=lifespan, docs_url="/api/docs", openapi_url="/api/openapi.json")
app.include_router(core.router)
app.include_router(forge.router)
app.include_router(webhooks.router)


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    return JSONResponse({"error": exc.detail}, status_code=exc.status_code)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    first = exc.errors()[0] if exc.errors() else {}
    return JSONResponse({"error": f"Invalid request: {'.'.join(str(x) for x in first.get('loc', [])[1:])} {first.get('msg', '')}".strip()}, status_code=422)


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    import traceback
    traceback.print_exc()
    return JSONResponse({"error": "Internal server error"}, status_code=500)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    for k, v in SEC_HEADERS.items():
        resp.headers.setdefault(k, v)
    if not request.url.path.startswith(("/api", "/webhook")):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


# the web UI (static files, no build step) — mounted last so /api and /webhook win
app.mount("/", StaticFiles(directory=str(config.FRONTEND_DIR), html=True), name="ui")
