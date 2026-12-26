"""Public webhook receiver: /webhook/<path>. Looks the route up in workflow_triggers and enqueues an execution."""
import hmac
import json
import time
import urllib.parse

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from .. import config, db, repo
from .deps import HOOK_LIMIT, err

router = APIRouter()
METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]


def _parse_body(ctype, raw):
    text = raw.decode("utf-8", "replace")
    if not raw:
        return {}
    if "json" in ctype or text.lstrip()[:1] in "{[":
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass
    if "x-www-form-urlencoded" in ctype:
        return {k: v[0] if len(v) == 1 else v for k, v in urllib.parse.parse_qs(text).items()}
    return {"raw": text}


def _handle(path, method, query, headers, raw):
    path = path.strip("/")
    if not HOOK_LIMIT.allow("hook:" + path):
        raise err(429, "Too many requests")
    t = db.q1("""SELECT t.*, w.name, w.nodes, w.edges FROM workflow_triggers t JOIN workflows w ON w.id=t.workflow_id
                 WHERE t.kind='webhook' AND w.active AND t.webhook_path=%s AND (t.webhook_method=%s OR t.webhook_method='ANY')
                 ORDER BY (t.webhook_method='ANY') LIMIT 1""", (path, method))
    if not t:
        raise err(404, "No active workflow listens on this URL (is the workflow Active?)")
    secret = t["config"].get("secret") or ""
    if secret:
        given = headers.get("x-webhook-secret") or query.get("token") or ""
        if not hmac.compare_digest(given.encode(), secret.encode()):
            raise err(401, "Invalid webhook secret")
    item = {"headers": {k: v for k, v in headers.items() if k not in ("authorization", "cookie")}, "query": query,
            "method": method, "path": path, "body": _parse_body(headers.get("content-type", ""), raw)}
    wf = {"id": t["workflow_id"], "name": t["name"], "nodes": t["nodes"], "edges": t["edges"]}
    eid = repo.enqueue(t["user_id"], wf, "webhook", [item], t["node_id"])
    respond = t["config"].get("respond") or "immediately"
    if respond == "immediately":
        return 200, {"message": "Workflow started", "executionId": eid}, {}
    deadline = time.time() + config.EXEC_TIMEOUT + 10
    while time.time() < deadline:                      # the durable queue answers; we just wait for the result
        r = db.q1("SELECT status, error, response, last_output FROM executions WHERE id=%s", (eid,))
        if r and r["status"] in ("success", "error", "canceled"):
            if r["status"] != "success":
                raise err(500, r["error"] or "Workflow failed")
            if respond == "respond_node" and r["response"]:
                return r["response"]["status"], r["response"]["body"], r["response"].get("headers") or {}
            out = r["last_output"] or []
            return 200, (out[0] if len(out) == 1 else out), {}
        time.sleep(0.15)
    raise err(504, "Workflow did not finish in time")


@router.api_route("/webhook/{path:path}", methods=METHODS, include_in_schema=False)
async def webhook(path: str, request: Request):
    raw = await request.body()
    if len(raw) > 2_000_000:
        raise err(413, "Request too large (2 MB max)")
    status, body, headers = await run_in_threadpool(
        _handle, path, request.method, dict(request.query_params), {k.lower(): v for k, v in request.headers.items()}, raw)
    return JSONResponse(body, status_code=status, headers=headers)
