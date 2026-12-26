"""Registers triggers of active workflows in PostgreSQL and fires schedules.

Every schedule is a row in workflow_triggers with next_run_at. All app instances run tick(); the due rows are
claimed with FOR UPDATE SKIP LOCKED inside a transaction that also enqueues the execution, so each firing happens
exactly once and survives restarts (a missed schedule runs once on catch-up, then continues normally)."""
import threading
import time
import traceback
from datetime import datetime, timezone

from . import config, db, repo
from .scheduler import next_fire, trigger_specs


class TriggerError(Exception):
    pass


def check(cur, wf):
    """Validates triggers of a workflow that is about to become / stay active. Raises TriggerError."""
    specs = trigger_specs(wf)
    if not specs:
        raise TriggerError("Add a Webhook or Schedule trigger before activating (a Manual trigger only runs when you press Run).")
    for s in specs:
        if s["kind"] == "webhook":
            if not s["path"] or len(s["path"]) > 100 or not all(c.isalnum() or c in "-_/." for c in s["path"]):
                raise TriggerError(f"Webhook '{s['name']}': the path must be 1-100 characters (letters, digits, - _ / .)")
            cur.execute("""SELECT w.name FROM workflow_triggers t JOIN workflows w ON w.id = t.workflow_id
                           WHERE t.kind='webhook' AND t.webhook_path=%s AND t.workflow_id<>%s
                             AND (t.webhook_method=%s OR t.webhook_method='ANY' OR %s='ANY') LIMIT 1""",
                        (s["path"], wf["id"], s["method"], s["method"]))
            hit = cur.fetchone()
            if hit:
                raise TriggerError(f"Webhook path '{s['path']}' is already used by workflow '{hit['name']}'")
        else:
            try:
                next_fire(s["config"], time.time())
            except (ValueError, TypeError) as e:
                raise TriggerError(f"Schedule '{s['name']}': {e}")
    return specs


def sync(cur, wf, active):
    """Makes workflow_triggers match the workflow (call inside the same transaction as the change)."""
    cur.execute("SELECT node_id, config_sig, next_run_at FROM workflow_triggers WHERE workflow_id=%s AND kind='schedule'", (wf["id"],))
    old = {r["node_id"]: r for r in cur.fetchall()}
    cur.execute("DELETE FROM workflow_triggers WHERE workflow_id=%s", (wf["id"],))
    if not active:
        return
    for s in trigger_specs(wf):
        if s["kind"] == "webhook":
            cur.execute("INSERT INTO workflow_triggers(id,workflow_id,user_id,node_id,kind,webhook_path,webhook_method,config) VALUES (%s,%s,%s,%s,'webhook',%s,%s,%s)",
                        (db.uid(), wf["id"], wf["user_id"], s["node_id"], s["path"], s["method"], db.J(s["config"])))
        else:
            prev = old.get(s["node_id"])
            nxt = prev["next_run_at"].timestamp() if prev and prev["config_sig"] == s["sig"] and prev["next_run_at"] else next_fire(s["config"], time.time())
            cur.execute("INSERT INTO workflow_triggers(id,workflow_id,user_id,node_id,kind,config,config_sig,next_run_at) VALUES (%s,%s,%s,%s,'schedule',%s,%s,to_timestamp(%s::double precision))",
                        (db.uid(), wf["id"], wf["user_id"], s["node_id"], db.J(s["config"]), s["sig"], nxt))


def tick():
    """Fires every due schedule once. Safe to call from many processes at the same time."""
    with db.tx() as cur:
        cur.execute("""SELECT t.id, t.user_id, t.workflow_id, t.node_id, t.config, t.next_run_at, w.name, w.nodes, w.edges
                       FROM workflow_triggers t JOIN workflows w ON w.id = t.workflow_id
                       WHERE t.kind='schedule' AND w.active AND t.next_run_at <= now()
                       ORDER BY t.next_run_at LIMIT 50 FOR UPDATE OF t SKIP LOCKED""")
        for r in cur.fetchall():
            now = time.time()
            try:
                nxt = next_fire(r["config"], now, anchor=r["next_run_at"].timestamp() if (r["config"].get("mode") or "interval") == "interval" else None)
            except ValueError:
                nxt = now + 3600
            wf = {"id": r["workflow_id"], "name": r["name"], "nodes": r["nodes"], "edges": r["edges"]}
            repo.enqueue(r["user_id"], wf, "schedule", [{"timestamp": datetime.now(timezone.utc).isoformat()}], r["node_id"], cur=cur)
            cur.execute("UPDATE workflow_triggers SET next_run_at=to_timestamp(%s::double precision), last_run_at=now() WHERE id=%s", (nxt, r["id"]))


def requeue_waiting():
    """Wait nodes parked in the database: resume them when their time has come."""
    db.ex("UPDATE executions SET status='queued', locked_by=NULL WHERE status='waiting' AND resume_at <= now()")


def maintenance():
    db.ex("""DELETE FROM executions WHERE status IN ('success','error','canceled') AND (
               created < now() - make_interval(days => %s)
               OR id IN (SELECT id FROM (SELECT id, row_number() OVER (PARTITION BY user_id ORDER BY created DESC) rn FROM executions) x WHERE rn > %s))""",
          (config.EXEC_MAX_AGE_DAYS, config.EXEC_KEEP))
    db.ex("DELETE FROM oauth_states WHERE created < now() - interval '1 hour'")


class TriggerScheduler(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True, name="trigger-scheduler")
        self.stop_ev, self._last_maint = threading.Event(), 0.0

    def run(self):
        while not self.stop_ev.wait(1.0):
            try:
                tick()
                requeue_waiting()
                if time.time() - self._last_maint > 600:
                    self._last_maint = time.time()
                    maintenance()
            except Exception:
                traceback.print_exc()
