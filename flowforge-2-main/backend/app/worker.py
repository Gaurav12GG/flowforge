"""Execution workers. Run inside the API process (RUN_WORKER=1) and/or as separate processes: `python -m app.worker`.

A worker claims one queued execution at a time with FOR UPDATE SKIP LOCKED and holds a LEASE on it, renewed every few
seconds by a heartbeat. If the worker (or its server) dies, the lease expires and any other worker re-claims the
execution and RESUMES it from the last node checkpoint. After MAX_ATTEMPTS lost leases the execution fails."""
import os
import socket
import threading
import time
import traceback
import uuid

from . import config, db
from .engine import Engine
from .repo import Services
from .store import PgStore

CLAIM_SQL = """
UPDATE executions e SET status='running', locked_by=%s, locked_until=now() + make_interval(secs => %s),
       started=COALESCE(e.started, now()), attempts=e.attempts + CASE WHEN e.status='running' THEN 1 ELSE 0 END
WHERE e.id = (SELECT id FROM executions
              WHERE status='queued' OR (status='running' AND locked_until < now())
              ORDER BY created FOR UPDATE SKIP LOCKED LIMIT 1)
RETURNING e.*"""


def claim(worker_id):
    with db.tx() as cur:
        cur.execute(CLAIM_SQL, (worker_id, config.LEASE_SECONDS))
        return cur.fetchone()


def finalize(eid, worker_id, res):
    """Writes the final state; the locked_by guard makes sure a worker that lost its lease cannot overwrite the new owner."""
    if res["status"] == "waiting":
        return db.ex("""UPDATE executions SET status='waiting', resume_at=to_timestamp(%s::double precision), locked_by=NULL,
                        locked_until=NULL WHERE id=%s AND locked_by=%s""", (res["resumeAt"], eid, worker_id))
    out = res.get("lastOutput") or []
    return db.ex("""UPDATE executions SET status=%s, finished=now(), error=%s, error_node=%s, response=%s, last_output=%s,
                    locked_by=NULL, locked_until=NULL WHERE id=%s AND locked_by=%s""",
                 (res["status"], res.get("error"), res.get("errorNode"), db.J(res.get("response")) if res.get("response") else None,
                  db.J(out[:200]) if out else None, eid, worker_id))


class Heartbeat(threading.Thread):
    def __init__(self, eid, worker_id, cancel, lost):
        super().__init__(daemon=True, name=f"hb-{eid}")
        self.eid, self.wid, self.cancel, self.lost, self.stop_ev = eid, worker_id, cancel, lost, threading.Event()

    def run(self):
        while not self.stop_ev.wait(max(2, config.LEASE_SECONDS // 4)):
            try:
                row = db.q1("""UPDATE executions SET locked_until=now() + make_interval(secs => %s)
                               WHERE id=%s AND locked_by=%s RETURNING cancel_requested""", (config.LEASE_SECONDS, self.eid, self.wid))
                if row is None:
                    self.lost.set()          # someone else owns it now: stop working on it
                    self.cancel.set()
                    return
                if row["cancel_requested"]:
                    self.cancel.set()
            except Exception:
                traceback.print_exc()


def run_job(job, worker_id):
    eid = job["id"]
    if job["attempts"] > config.MAX_ATTEMPTS:
        finalize(eid, worker_id, {"status": "error", "error": f"The worker handling this execution was lost {job['attempts']} times; giving up."})
        return
    cancel, lost = threading.Event(), threading.Event()
    if job["cancel_requested"]:
        cancel.set()
    hb = Heartbeat(eid, worker_id, cancel, lost)
    hb.start()
    try:
        eng = Engine(job["workflow"], job["user_id"], Services, job["mode"], job["trigger_items"], job["start_node"],
                     store=PgStore(eid), cancel=cancel, execution_id=eid)
        res = eng.run()
    except Exception as e:
        traceback.print_exc()
        res = {"status": "error", "error": f"Internal error: {e}", "lastOutput": []}
    finally:
        hb.stop_ev.set()
    if not lost.is_set():
        finalize(eid, worker_id, res)


class Worker(threading.Thread):
    def __init__(self, concurrency=None):
        super().__init__(daemon=True, name="worker")
        self.id = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"
        self.slots = threading.Semaphore(concurrency or config.WORKER_CONCURRENCY)
        self.stop_ev = threading.Event()

    def _job(self, job):
        try:
            run_job(job, self.id)
        except Exception:
            traceback.print_exc()
        finally:
            self.slots.release()

    def run(self):
        print(f"[worker {self.id}] started (concurrency {config.WORKER_CONCURRENCY})")
        while not self.stop_ev.is_set():
            if not self.slots.acquire(timeout=0.5):
                continue
            job = None
            try:
                job = claim(self.id)
            except Exception:
                traceback.print_exc()
            if not job:
                self.slots.release()
                self.stop_ev.wait(0.4)
                continue
            threading.Thread(target=self._job, args=(job,), daemon=True, name=f"exec-{job['id']}").start()


def main():
    """Stand-alone worker process (no HTTP): python -m app.worker"""
    from .triggers import TriggerScheduler
    db.migrate()
    w = Worker()
    w.start()
    TriggerScheduler().start()
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        w.stop_ev.set()


if __name__ == "__main__":
    main()
