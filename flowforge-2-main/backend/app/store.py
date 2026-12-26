"""Checkpoint stores used by the engine. PgStore = durable (PostgreSQL). MemoryStore = tests / sub-workflows."""
import copy


class MemoryStore:
    def __init__(self):
        self.nodes, self.order = {}, []

    def load_checkpoints(self):
        return copy.deepcopy(self.nodes)

    def save_checkpoint(self, nid, run, outputs):
        self.nodes[nid] = {"run": copy.deepcopy(run), "outputs": copy.deepcopy(outputs)}

    def set_order(self, order):
        self.order = list(order)


class PgStore:
    def __init__(self, execution_id):
        from . import db  # imported lazily so the engine can be used (and tested) without psycopg
        self.db, self.eid = db, execution_id

    def set_order(self, order):
        self.db.ex("UPDATE executions SET node_order=%s WHERE id=%s", (self.db.J(list(order)), self.eid))

    def load_checkpoints(self):
        out = {}
        for r in self.db.q("SELECT * FROM execution_nodes WHERE execution_id=%s", (self.eid,)):
            out[r["node_id"]] = {"outputs": r["output"], "run": {
                "name": r["name"], "type": r["type"], "status": r["status"], "started": r["started"], "ms": r["ms"],
                "attempts": r["attempts"], "inputCount": r["input_count"], "outputCounts": r["output_counts"] or [],
                "input": r["input"] or [], "error": r["error"], "note": r["note"], "resumeAt": r["resume_at"],
                "continued": r["continued"]}}
        return out

    def save_checkpoint(self, nid, run, outputs):
        self.db.ex("""
INSERT INTO execution_nodes(execution_id,node_id,name,type,status,started,ms,attempts,input_count,output_counts,input,output,error,note,resume_at,continued)
VALUES (%s,%s,%s,%s,%s,to_timestamp(%s::double precision),%s,%s,%s,%s,%s,%s,%s,%s,to_timestamp(%s::double precision),%s)
ON CONFLICT (execution_id,node_id) DO UPDATE SET
  name=EXCLUDED.name, type=EXCLUDED.type, status=EXCLUDED.status, started=EXCLUDED.started, ms=EXCLUDED.ms,
  attempts=EXCLUDED.attempts, input_count=EXCLUDED.input_count, output_counts=EXCLUDED.output_counts,
  input=EXCLUDED.input, output=EXCLUDED.output, error=EXCLUDED.error, note=EXCLUDED.note,
  resume_at=EXCLUDED.resume_at, continued=EXCLUDED.continued""",
              (self.eid, nid, run.get("name"), run.get("type"), run["status"], run.get("started"), run.get("ms"),
               run.get("attempts", 0), run.get("inputCount", 0), self.db.J(run.get("outputCounts") or []),
               self.db.J(run.get("input") or []), self.db.J(outputs) if outputs is not None else None, run.get("error"),
               run.get("note"), run.get("resumeAt"), bool(run.get("continued"))))
