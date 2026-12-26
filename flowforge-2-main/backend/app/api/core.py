"""Auth, meta, workflows, credentials, OAuth, executions, stats."""
import json
import re
import time

import psycopg
from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from .. import config, db, nodes as N, oauth, repo, security, triggers
from ..engine import validate
from ..templates import TEMPLATES
from .deps import LOGIN_LIMIT, client_ip, current_user, err

router = APIRouter(prefix="/api")
VERSION = "2.0.0"
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$")


# ------------------------------------------------------------------------------ models
class AuthIn(BaseModel):
    email: str
    password: str


class WorkflowIn(BaseModel):
    name: str | None = None
    nodes: list[dict] | None = None
    edges: list[dict] | None = None


class ActiveIn(BaseModel):
    active: bool


class RunIn(BaseModel):
    nodes: list[dict] | None = None
    edges: list[dict] | None = None
    startNode: str | None = None


class CredIn(BaseModel):
    name: str | None = None
    type: str | None = None
    data: dict = {}


class CredTestIn(BaseModel):
    id: str | None = None
    type: str | None = None
    data: dict = {}


# ------------------------------------------------------------------------------ auth + meta
@router.post("/auth/register")
def register(b: AuthIn, request: Request):
    email, pw = b.email.strip().lower(), b.password
    if not EMAIL_RE.match(email):
        raise err(400, "Enter a valid email address")
    if len(pw) < 8:
        raise err(400, "Password must be at least 8 characters")
    if not LOGIN_LIMIT.allow("reg:" + client_ip(request)):
        raise err(429, "Too many attempts. Try again in a few minutes.")
    first = db.q1("SELECT count(*) AS c FROM users")["c"] == 0
    if not first and not config.ALLOW_REGISTRATION:
        raise err(403, "Registration is closed on this server")
    uid = db.uid()
    try:
        db.ex("INSERT INTO users(id,email,pw) VALUES (%s,%s,%s)", (uid, email, security.hash_password(pw)))
    except psycopg.errors.UniqueViolation:
        raise err(409, "An account with this email already exists")
    return {"token": security.make_token(uid), "user": {"id": uid, "email": email}}


@router.post("/auth/login")
def login(b: AuthIn, request: Request):
    email = b.email.strip().lower()
    if not LOGIN_LIMIT.allow(f"login:{client_ip(request)}:{email}"):
        raise err(429, "Too many attempts. Try again in a few minutes.")
    u = db.q1("SELECT * FROM users WHERE email=%s", (email,))
    if not u or not security.verify_password(b.password, u["pw"]):
        raise err(401, "Wrong email or password")
    return {"token": security.make_token(u["id"]), "user": {"id": u["id"], "email": u["email"]}}


@router.get("/auth/me")
def me(user=Depends(current_user)):
    return {"user": user}


@router.get("/health")
def health():
    db.q1("SELECT 1 AS ok")
    return {"ok": True, "version": VERSION}


@router.get("/meta")
def meta(user=Depends(current_user)):
    return {"nodes": N.public_nodes(), "credentialTypes": N.public_cred_types(), "operators": N.OPERATORS,
            "publicUrl": config.PUBLIC_URL, "oauthRedirectUri": config.PUBLIC_URL + "/api/oauth/callback", "version": VERSION}


@router.get("/templates")
def templates(user=Depends(current_user)):
    return {"templates": TEMPLATES}


# ------------------------------------------------------------------------------ workflows
def clean_graph(nodes, edges):
    nodes, edges = nodes or [], edges or []
    if len(nodes) > 150 or len(edges) > 600:
        raise err(400, "Workflow too large")
    out = []
    for n in nodes:
        if not n.get("id") or not n.get("type"):
            raise err(400, "Every node needs an id and a type")
        out.append({"id": str(n["id"]), "type": str(n["type"]), "name": str(n.get("name") or ""),
                    "position": n.get("position") or {"x": 0, "y": 0}, "params": n.get("params") or {},
                    "credentialId": n.get("credentialId") or None, "settings": n.get("settings") or {}})
    es = [{"id": str(e.get("id") or db.uid()), "source": e.get("source"), "sourcePort": int(e.get("sourcePort") or 0),
           "target": e.get("target"), "targetPort": int(e.get("targetPort") or 0)} for e in edges]
    return out, es


def wf_out(r, full=True):
    o = {"id": r["id"], "name": r["name"], "active": r["active"], "created": r["created"], "updated": r["updated"]}
    if full:
        o.update(nodes=r["nodes"], edges=r["edges"])
    else:
        o["nodeCount"] = len(r["nodes"])
        o["triggers"] = sorted({n["type"] for n in r["nodes"] if n.get("type") in N.TRIGGERS})
    return o


def get_wf(user, wid):
    r = db.q1("SELECT * FROM workflows WHERE id=%s AND user_id=%s", (wid, user["id"]))
    if not r:
        raise err(404, "Workflow not found")
    return r


@router.get("/workflows")
def list_workflows(user=Depends(current_user)):
    rows = db.q("""SELECT w.*, (SELECT status FROM executions e WHERE e.workflow_id = w.id ORDER BY created DESC LIMIT 1) AS last_status,
                          (SELECT created FROM executions e WHERE e.workflow_id = w.id ORDER BY created DESC LIMIT 1) AS last_run
                   FROM workflows w WHERE user_id=%s ORDER BY updated DESC""", (user["id"],))
    return {"workflows": [{**wf_out(r, False), "lastStatus": r["last_status"], "lastRun": r["last_run"]} for r in rows]}


@router.post("/workflows", status_code=201)
def create_workflow(b: WorkflowIn, user=Depends(current_user)):
    nodes, edges = clean_graph(b.nodes, b.edges)
    wid = db.uid()
    db.ex("INSERT INTO workflows(id,user_id,name,nodes,edges) VALUES (%s,%s,%s,%s,%s)",
          (wid, user["id"], (b.name or "My workflow").strip()[:120], db.J(nodes), db.J(edges)))
    return wf_out(get_wf(user, wid))


@router.get("/workflows/{wid}")
def read_workflow(wid: str, user=Depends(current_user)):
    return wf_out(get_wf(user, wid))


@router.put("/workflows/{wid}")
def update_workflow(wid: str, b: WorkflowIn, user=Depends(current_user)):
    row = get_wf(user, wid)
    name = (b.name or row["name"]).strip()[:120]
    nodes, edges = clean_graph(b.nodes, b.edges) if b.nodes is not None else (row["nodes"], row["edges"])
    try:
        with db.tx() as cur:
            wf = {"id": wid, "user_id": user["id"], "name": name, "nodes": nodes, "edges": edges}
            if row["active"]:
                triggers.check(cur, wf)
            cur.execute("UPDATE workflows SET name=%s, nodes=%s, edges=%s, updated=now() WHERE id=%s", (name, db.J(nodes), db.J(edges), wid))
            if row["active"]:
                triggers.sync(cur, wf, True)
    except triggers.TriggerError as e:
        raise err(400, str(e))
    except psycopg.errors.UniqueViolation:
        raise err(409, "A webhook path is already in use")
    return wf_out(get_wf(user, wid))


@router.delete("/workflows/{wid}")
def delete_workflow(wid: str, user=Depends(current_user)):
    get_wf(user, wid)
    db.ex("DELETE FROM workflows WHERE id=%s", (wid,))  # triggers cascade
    return {"ok": True}


@router.post("/workflows/{wid}/duplicate", status_code=201)
def duplicate_workflow(wid: str, user=Depends(current_user)):
    row = get_wf(user, wid)
    new, nodes = db.uid(), json.loads(json.dumps(row["nodes"]))
    for n in nodes:
        if n["type"] == "webhook":
            n.setdefault("params", {})["path"] = f"{n['params'].get('path') or 'hook'}-{new[:4]}"
    db.ex("INSERT INTO workflows(id,user_id,name,nodes,edges) VALUES (%s,%s,%s,%s,%s)",
          (new, user["id"], (row["name"] + " (copy)")[:120], db.J(nodes), db.J(row["edges"])))
    return wf_out(get_wf(user, new))


@router.post("/workflows/{wid}/activate")
def activate_workflow(wid: str, b: ActiveIn, user=Depends(current_user)):
    row = get_wf(user, wid)
    wf = {"id": wid, "user_id": user["id"], "name": row["name"], "nodes": row["nodes"], "edges": row["edges"]}
    try:
        with db.tx() as cur:
            if b.active:
                _, errs = validate(wf["nodes"], wf["edges"])
                if errs:
                    raise triggers.TriggerError(errs[0])
                triggers.check(cur, wf)
            cur.execute("UPDATE workflows SET active=%s WHERE id=%s", (b.active, wid))
            triggers.sync(cur, wf, b.active)
    except triggers.TriggerError as e:
        raise err(400, str(e))
    except psycopg.errors.UniqueViolation:
        raise err(409, "A webhook path is already in use")
    return wf_out(get_wf(user, wid), False)


@router.post("/workflows/{wid}/run", status_code=202)
def run_workflow(wid: str, b: RunIn, user=Depends(current_user)):
    row = get_wf(user, wid)
    wf = {"id": wid, "name": row["name"], "nodes": row["nodes"], "edges": row["edges"]}
    if b.nodes is not None:  # run the unsaved draft from the editor
        wf["nodes"], wf["edges"] = clean_graph(b.nodes, b.edges)
    return {"executionId": repo.enqueue(user["id"], wf, "manual", None, b.startNode)}


# ------------------------------------------------------------------------------ credentials
INTERNAL_KEYS = ("accessToken", "refreshToken", "expiresAt", "connectedEmail", "grantedScope")


def _data(row):
    """Decrypted credential data, or ({}, True) when it can't be read (FLOWFORGE_SECRET changed) so it can be re-entered."""
    try:
        return security.decrypt(row["data"]), False
    except ValueError:
        return {}, True


def cred_out(row, with_values=False):
    t = N.CRED_TYPES.get(row["type"], {"label": row["type"], "fields": []})
    o = {"id": row["id"], "name": row["name"], "type": row["type"], "typeLabel": t["label"], "created": row["created"], "oauth": bool(t.get("oauth"))}
    data, broken = _data(row)
    if broken:
        o["broken"] = True
    if t.get("oauth") or with_values:
        if t.get("oauth"):
            o["connected"], o["connectedEmail"] = bool(data.get("refreshToken")), data.get("connectedEmail", "")
        if with_values:
            o["values"] = {f["name"]: ("" if f.get("secret") else data.get(f["name"], "")) for f in t["fields"]}
            o["secretsSet"] = [f["name"] for f in t["fields"] if f.get("secret") and data.get(f["name"])]
    return o


def clean_cred(ctype, vals, old=None):
    if ctype not in N.CRED_TYPES:
        raise err(400, "Unknown credential type")
    data = {k: v for k, v in (old or {}).items() if k in INTERNAL_KEYS}   # OAuth tokens survive edits
    for f in N.CRED_TYPES[ctype]["fields"]:
        v = str(vals.get(f["name"], "")).strip()
        if not v and f.get("secret") and old is not None:
            v = old.get(f["name"], "")
        data[f["name"]] = v
    if old is not None and data.get("clientId") != old.get("clientId"):      # new OAuth app => old tokens are useless
        for k in INTERNAL_KEYS:
            data.pop(k, None)
    return data


def get_cred(user, cid):
    r = db.q1("SELECT * FROM credentials WHERE id=%s AND user_id=%s", (cid, user["id"]))
    if not r:
        raise err(404, "Credential not found")
    return r


@router.get("/credentials")
def list_credentials(user=Depends(current_user)):
    return {"credentials": [cred_out(r) for r in db.q("SELECT * FROM credentials WHERE user_id=%s ORDER BY name", (user["id"],))]}


@router.post("/credentials", status_code=201)
def create_credential(b: CredIn, user=Depends(current_user)):
    name = (b.name or "").strip()[:100]
    if not name:
        raise err(400, "Give the credential a name")
    data = clean_cred(b.type, b.data)
    cid = db.uid()
    db.ex("INSERT INTO credentials(id,user_id,name,type,data) VALUES (%s,%s,%s,%s,%s)", (cid, user["id"], name, b.type, security.encrypt(data)))
    return cred_out(get_cred(user, cid))


@router.get("/credentials/{cid}")
def read_credential(cid: str, user=Depends(current_user)):
    return cred_out(get_cred(user, cid), True)


@router.put("/credentials/{cid}")
def update_credential(cid: str, b: CredIn, user=Depends(current_user)):
    row = get_cred(user, cid)
    data = clean_cred(row["type"], b.data, _data(row)[0])
    db.ex("UPDATE credentials SET name=%s, data=%s, updated=now() WHERE id=%s", ((b.name or row["name"]).strip()[:100], security.encrypt(data), cid))
    return cred_out(get_cred(user, cid))


@router.delete("/credentials/{cid}")
def delete_credential(cid: str, user=Depends(current_user)):
    get_cred(user, cid)
    db.ex("DELETE FROM credentials WHERE id=%s", (cid,))
    return {"ok": True}


@router.get("/credentials/{cid}/models")
def credential_models(cid: str, user=Depends(current_user)):
    row = get_cred(user, cid)
    data, broken = _data(row)
    if broken:
        raise err(400, "This credential's saved key can't be read any more. Click Edit, re-enter the API key and Save.")
    try:
        return {"models": N.list_models(row["type"], data)}
    except (N.NodeError, KeyError) as e:
        raise err(400, f"Could not load models: {e}")


@router.post("/credentials/test")
def test_credential(b: CredTestIn, user=Depends(current_user)):
    old, ctype = None, b.type
    if b.id:
        row = get_cred(user, b.id)
        ctype, old = row["type"], _data(row)[0]
    data = clean_cred(ctype, b.data, old)
    fn = N.CRED_TYPES[ctype]["test"]
    if not fn:
        return {"ok": True, "message": "Saved. This credential type has no connection test."}
    try:
        return {"ok": True, "message": fn(data)}
    except (N.NodeError, KeyError) as e:
        return {"ok": False, "message": f"Failed: {e}"}


# ------------------------------------------------------------------------------ OAuth2
REDIRECT = lambda: config.PUBLIC_URL + "/api/oauth/callback"


@router.get("/oauth/start")
def oauth_start(credentialId: str, user=Depends(current_user)):
    get_cred(user, credentialId)
    try:
        return {"url": oauth.start(repo.OAuthRepo, user["id"], credentialId, REDIRECT())}
    except N.NodeError as e:
        raise err(400, str(e))


@router.get("/oauth/callback", include_in_schema=False)
def oauth_callback(code: str = "", state: str = "", error: str = ""):
    """Google redirects the browser here. No bearer token: the one-time `state` identifies the user + credential."""
    from urllib.parse import quote
    if error or not code or not state:
        return RedirectResponse(f"/#/credentials?oauth=error&msg={quote(error or 'Missing code')}", status_code=303)
    try:
        oauth.finish(repo.OAuthRepo, code, state, REDIRECT())
    except N.NodeError as e:
        return RedirectResponse(f"/#/credentials?oauth=error&msg={quote(str(e)[:200])}", status_code=303)
    return RedirectResponse("/#/credentials?oauth=ok", status_code=303)


@router.post("/oauth/{cid}/disconnect")
def oauth_disconnect(cid: str, user=Depends(current_user)):
    row = get_cred(user, cid)
    data = {k: v for k, v in security.decrypt(row["data"]).items() if k not in INTERNAL_KEYS}
    db.ex("UPDATE credentials SET data=%s, updated=now() WHERE id=%s", (security.encrypt(data), cid))
    return {"ok": True}


# ------------------------------------------------------------------------------ executions
def ex_out(r, full=False):
    o = {"id": r["id"], "workflowId": r["workflow_id"], "workflowName": r["workflow_name"], "mode": r["mode"], "status": r["status"],
         "created": r["created"], "started": r["started"] or r["created"], "finished": r["finished"], "error": r["error"], "attempts": r["attempts"],
         "resumeAt": r.get("resume_at")}
    if full:
        runs = {}
        for n in db.q("SELECT * FROM execution_nodes WHERE execution_id=%s", (r["id"],)):
            out = n["output"]
            runs[n["node_id"]] = {"name": n["name"], "type": n["type"], "status": n["status"], "started": n["started"], "ms": n["ms"],
                                  "attempts": n["attempts"], "inputCount": n["input_count"], "outputCounts": n["output_counts"] or [],
                                  "input": n["input"] or [], "output": [x[:100] for x in out] if out else [], "error": n["error"],
                                  "note": n["note"], "resumeAt": n["resume_at"]}
        o["workflow"] = {"nodes": r["workflow"]["nodes"], "edges": r["workflow"]["edges"], "name": r["workflow"].get("name")}
        o["data"] = {"order": r["node_order"], "runs": runs, "error": r["error"], "errorNode": r["error_node"], "response": r["response"]}
    return o


def get_ex(user, eid):
    r = db.q1("SELECT * FROM executions WHERE id=%s AND user_id=%s", (eid, user["id"]))
    if not r:
        raise err(404, "Execution not found")
    return r


@router.get("/executions")
def list_executions(workflowId: str = "", status: str = "", limit: int = 100, user=Depends(current_user)):
    sql, args = "SELECT id,workflow_id,workflow_name,mode,status,created,started,finished,error,attempts,resume_at FROM executions WHERE user_id=%s", [user["id"]]
    if workflowId:
        sql, args = sql + " AND workflow_id=%s", args + [workflowId]
    if status:
        sql, args = sql + " AND status=%s", args + [status]
    rows = db.q(sql + " ORDER BY created DESC LIMIT %s", args + [max(1, min(limit, 500))])
    return {"executions": [ex_out(r) for r in rows]}


@router.get("/executions/{eid}")
def read_execution(eid: str, user=Depends(current_user)):
    return ex_out(get_ex(user, eid), True)


@router.post("/executions/{eid}/cancel")
def cancel_execution(eid: str, user=Depends(current_user)):
    get_ex(user, eid)
    # not claimed by a worker yet (queued/waiting): cancel right away; running: the worker's heartbeat sees the flag
    db.ex("UPDATE executions SET status='canceled', finished=now(), error='Canceled by user' WHERE id=%s AND status IN ('queued','waiting')", (eid,))
    db.ex("UPDATE executions SET cancel_requested=true WHERE id=%s AND status='running'", (eid,))
    return {"ok": True}


@router.post("/executions/{eid}/retry", status_code=202)
def retry_execution(eid: str, user=Depends(current_user)):
    r = get_ex(user, eid)
    return {"executionId": repo.enqueue(user["id"], r["workflow"], r["mode"], r["trigger_items"], r["start_node"])}


@router.delete("/executions/{eid}")
def delete_execution(eid: str, user=Depends(current_user)):
    get_ex(user, eid)
    db.ex("DELETE FROM executions WHERE id=%s AND status NOT IN ('queued','running')", (eid,))
    return {"ok": True}


@router.delete("/executions")
def clear_executions(user=Depends(current_user)):
    db.ex("DELETE FROM executions WHERE user_id=%s AND status IN ('success','error','canceled')", (user["id"],))
    return {"ok": True}


@router.get("/stats")
def stats(days: int = 7, user=Depends(current_user)):
    days, uid = max(1, min(days, 30)), user["id"]
    total = {"success": 0, "error": 0, "running": 0, "queued": 0, "waiting": 0, "canceled": 0}
    for r in db.q("SELECT status, count(*) AS c FROM executions WHERE user_id=%s AND created >= now() - make_interval(days => %s) GROUP BY status", (uid, days)):
        total[r["status"]] = r["c"]
    total["running"] += total.pop("queued") + total.pop("waiting")
    by_day = {}
    for r in db.q("""SELECT to_char(created AT TIME ZONE 'UTC','YYYY-MM-DD') AS d, status, count(*) AS c FROM executions
                     WHERE user_id=%s AND created >= now() - make_interval(days => %s) AND status IN ('success','error') GROUP BY 1,2""", (uid, days)):
        by_day.setdefault(r["d"], {})[r["status"]] = r["c"]
    series = []
    for i in range(days - 1, -1, -1):
        d = time.strftime("%Y-%m-%d", time.gmtime(time.time() - i * 86400))
        series.append({"day": d, "success": by_day.get(d, {}).get("success", 0), "error": by_day.get(d, {}).get("error", 0)})
    avg = db.q1("SELECT COALESCE(avg(extract(epoch FROM finished - started)),0)::float AS a FROM executions WHERE user_id=%s AND finished IS NOT NULL AND created >= now() - make_interval(days => %s)", (uid, days))["a"]
    wfs = db.q1("SELECT count(*) AS c, count(*) FILTER (WHERE active) AS a FROM workflows WHERE user_id=%s", (uid,))
    fails = db.q("SELECT id,workflow_id,workflow_name,mode,status,created,started,finished,error,attempts,resume_at FROM executions WHERE user_id=%s AND status='error' ORDER BY created DESC LIMIT 5", (uid,))
    return {"total": total, "series": series, "avgSeconds": round(avg, 2), "workflows": wfs["c"], "active": wfs["a"], "recentFailures": [ex_out(r) for r in fails]}
