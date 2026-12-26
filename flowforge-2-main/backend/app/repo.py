"""Database helpers shared by the API and the worker: enqueue executions, engine services, OAuth repo."""
import time

from . import db, oauth, security
from .nodes import NodeError


def enqueue(user_id, wf, mode, items, start_node=None, cur=None):
    """Adds an execution to the durable queue (status 'queued'). The graph is snapshotted."""
    eid = db.uid()
    snap = {"id": wf.get("id"), "name": wf.get("name"), "nodes": wf["nodes"], "edges": wf["edges"]}
    sql = ("INSERT INTO executions(id,user_id,workflow_id,workflow_name,mode,status,workflow,trigger_items,start_node) "
           "VALUES (%s,%s,%s,%s,%s,'queued',%s,%s,%s)")
    args = (eid, user_id, wf.get("id") or "", wf.get("name") or "Untitled", mode, db.J(snap), db.J(items or []), start_node)
    if cur is not None:
        cur.execute(sql, args)
    else:
        db.ex(sql, args)
    return eid


def save_credential_data(user_id, cid, data):
    db.ex("UPDATE credentials SET data=%s, updated=now() WHERE id=%s AND user_id=%s", (security.encrypt(data), cid, user_id))


class Services:
    """What the engine needs from the outside world (credentials are decrypted and OAuth tokens refreshed here)."""

    @staticmethod
    def get_workflow(user_id, wid):
        return db.q1("SELECT id, name, nodes, edges FROM workflows WHERE id=%s AND user_id=%s", (wid, user_id))

    @staticmethod
    def get_credential(user_id, cid):
        r = db.q1("SELECT type, data FROM credentials WHERE id=%s AND user_id=%s", (cid, user_id))
        if not r:
            return None
        try:
            data = security.decrypt(r["data"])
        except ValueError as e:
            raise NodeError(str(e))
        if r["type"] in ("google_oauth2", "oauth2_generic"):
            data = oauth.ensure_fresh(r["type"], data, lambda d: save_credential_data(user_id, cid, d))
        return {"type": r["type"], "data": data}


class OAuthRepo:
    @staticmethod
    def get_credential_row(user_id, cid):
        r = db.q1("SELECT type, data FROM credentials WHERE id=%s AND user_id=%s", (cid, user_id))
        return {"type": r["type"], "data": security.decrypt(r["data"])} if r else None

    @staticmethod
    def save_state(state, user_id, cid, verifier):
        db.ex("DELETE FROM oauth_states WHERE created < now() - interval '1 hour'")
        db.ex("INSERT INTO oauth_states(state,user_id,credential_id,verifier) VALUES (%s,%s,%s,%s)", (state, user_id, cid, verifier))

    @staticmethod
    def pop_state(state):
        with db.tx() as cur:
            cur.execute("DELETE FROM oauth_states WHERE state=%s RETURNING user_id, credential_id, verifier, created", (state,))
            r = cur.fetchone()
        return {**r, "created": r["created"].timestamp()} if r else None

    save_credential_data = staticmethod(save_credential_data)
