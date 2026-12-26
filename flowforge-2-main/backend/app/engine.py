"""Durable workflow engine.

Workflow JSON:
  nodes: [{id, type, name, position, params, credentialId, settings:{onError, retries, retryDelay, disabled}}]
  edges: [{id, source, sourcePort, target, targetPort}]

Durability model
  * After every node the engine writes a CHECKPOINT (status + full output items) through `store`.
  * If the worker dies, another worker re-claims the execution and calls run() again with the same store:
    nodes that already finished are restored from their checkpoints and NOT executed again; the engine continues
    from the first unfinished node. (A node that was in flight when the worker died runs again: at-least-once.)
  * A Wait node longer than WAIT_INLINE_MAX seconds does not hold a worker: the execution is parked as 'waiting'
    in the database and resumed later by the scheduler (survives restarts and deploys).
"""
import json
import threading
import time
import traceback
from collections import defaultdict, deque
from datetime import datetime, timezone

from . import config
from .expr import ExprError, resolve
from .nodes import NODES, TRIGGERS, NodeError
from .store import MemoryStore

MAX_STORE_STR, MAX_STORE_ITEMS = 10_000, 100


class ExecError(Exception):
    pass


class Canceled(Exception):
    pass


class WaitSignal(Exception):
    def __init__(self, resume_at):
        super().__init__("waiting")
        self.resume_at = resume_at


def node_name(n):
    return n.get("name") or NODES.get(n.get("type"), {}).get("label") or n.get("id")


def validate(nodes, edges):
    """Returns (topological_order, errors)."""
    errs = []
    if not nodes:
        return [], ["The workflow has no nodes"]
    if len(nodes) > 150:
        errs.append("Maximum 150 nodes per workflow")
    ids = {n["id"] for n in nodes}
    if len(ids) != len(nodes):
        errs.append("Duplicate node ids")
    seen = defaultdict(int)
    for n in nodes:
        if n.get("type") not in NODES:
            errs.append(f"Unknown node type '{n.get('type')}'")
        seen[node_name(n)] += 1
    for name, c in seen.items():
        if c > 1:
            errs.append(f'Two nodes are named "{name}". Names must be unique (needed for $node["{name}"]).')
    by_id = {n["id"]: n for n in nodes}
    out, indeg = defaultdict(list), {i: 0 for i in ids}
    for e in edges:
        s, t = by_id.get(e.get("source")), by_id.get(e.get("target"))
        if not s or not t:
            errs.append("An edge points to a missing node")
            continue
        sd, td = NODES.get(s.get("type")), NODES.get(t.get("type"))
        if sd and int(e.get("sourcePort", 0)) >= len(sd["outputs"]):
            errs.append(f'"{node_name(s)}" has no output #{int(e.get("sourcePort", 0)) + 1}')
        if td and int(e.get("targetPort", 0)) >= td["inputs"]:
            errs.append(f'"{node_name(t)}" has no input #{int(e.get("targetPort", 0)) + 1}')
        if td and t.get("type") in TRIGGERS:
            errs.append(f'Trigger "{node_name(t)}" cannot have incoming connections')
        out[e["source"]].append(e["target"])
        indeg[e["target"]] += 1
    q, order = deque(i for i, d in indeg.items() if d == 0), []
    while q:
        c = q.popleft()
        order.append(c)
        for t in out[c]:
            indeg[t] -= 1
            if indeg[t] == 0:
                q.append(t)
    if len(order) != len(ids):
        errs.append("The workflow contains a loop. Connections must flow in one direction (use Split Out / Aggregate to process lists).")
    return order, errs


def _trim(v):
    if isinstance(v, str):
        return v if len(v) <= MAX_STORE_STR else v[:MAX_STORE_STR] + f"… [{len(v) - MAX_STORE_STR} more chars]"
    if isinstance(v, dict):
        return {k: _trim(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_trim(x) for x in v[:MAX_STORE_ITEMS]]
    return v


def _clean(items):
    """Deep copy + guarantee JSON-serialisable dict items + size guard."""
    raw = json.dumps(items, default=str)
    if len(raw) > config.MAX_OUTPUT_BYTES:
        raise NodeError(f"Node output is too large ({len(raw) // 1_000_000} MB, limit {config.MAX_OUTPUT_BYTES // 1_000_000} MB)")
    items = json.loads(raw)
    return [i if isinstance(i, dict) else {"value": i} for i in items]


class Ctx:
    """What a node function receives."""

    def __init__(self, eng, node, params, cred, inputs):
        self.engine, self.node, self.params, self.cred, self.inputs = eng, node, params, cred, inputs
        self.items = inputs[0] if inputs else []
        self.mode = eng.mode

    def raw(self, name):
        return self.params.get(name)

    def scope(self, i):
        item = self.items[i] if i < len(self.items) else {}
        now = datetime.now(timezone.utc)
        return {"_json": item, "_index": i, "_items": self.items, "_input": {"all": self.items},
                "_node": self.engine.node_view, "_now": now.isoformat(), "_today": now.strftime("%Y-%m-%d"),
                "_workflow": {"id": self.engine.wf.get("id"), "name": self.engine.wf.get("name")},
                "_execution": {"id": self.engine.execution_id, "mode": self.engine.mode}}

    def resolve(self, value, i=0):
        try:
            return resolve(value, self.scope(i))
        except ExprError as e:
            raise NodeError(str(e))

    def p(self, name, i=0):
        return self.resolve(self.params.get(name), i)

    def check_cancel(self):
        self.engine.check_cancel()


class Engine:
    def __init__(self, wf, user_id, services, mode="manual", trigger_items=None, start_node=None,
                 depth=0, store=None, cancel=None, execution_id=None):
        self.wf, self.user_id, self.services, self.mode = wf, user_id, services, mode
        self.trigger_items, self.start_node, self.depth = trigger_items, start_node, depth
        self.store = store or MemoryStore()
        self.cancel_event, self.execution_id = cancel or threading.Event(), execution_id
        self.nodes, self.edges = wf.get("nodes", []), wf.get("edges", [])
        self.by_id = {n["id"]: n for n in self.nodes}
        self.outputs, self.runs, self.node_view, self.checkpoints = {}, {}, {}, {}
        self.response, self.error, self.error_node = None, None, None
        self.deadline = time.time() + config.EXEC_TIMEOUT
        self.last_output, self.order = [], []

    # -- control
    def check_cancel(self):
        if self.cancel_event.is_set():
            raise Canceled()
        if time.time() > self.deadline:
            raise NodeError(f"Execution exceeded {config.EXEC_TIMEOUT}s of compute time")

    def _result(self, status, **extra):
        return {"status": status, "order": self.order, "error": self.error, "errorNode": self.error_node,
                "runs": self.runs, "response": self.response, "lastOutput": self.last_output, **extra}

    # -- graph helpers
    def _starts(self):
        if self.start_node:
            if self.start_node not in self.by_id:
                raise ExecError("The start node does not exist")
            return [self.start_node]
        roots = [n["id"] for n in self.nodes if n["type"] in TRIGGERS]
        if self.mode == "manual":
            for n in self.nodes:
                if n["type"] == "manual":
                    return [n["id"]]
        if roots:
            return roots[:1] if self.mode in ("manual", "sub") else roots
        has_in = {e["target"] for e in self.edges}
        free = [n["id"] for n in self.nodes if n["id"] not in has_in]
        if not free:
            raise ExecError("No start node found")
        return free[:1]

    def _reachable(self, starts):
        adj = defaultdict(list)
        for e in self.edges:
            adj[e["source"]].append(e["target"])
        seen, q = set(starts), deque(starts)
        while q:
            for t in adj[q.popleft()]:
                if t not in seen:
                    seen.add(t)
                    q.append(t)
        return seen

    def _credential(self, n, d):
        cid = n.get("credentialId")
        if not d["credential"]:
            return None
        if not cid:
            if d["cred_required"]:
                raise NodeError("No credential selected. Open this node and choose or create a credential.")
            return None
        cred = self.services.get_credential(self.user_id, cid)
        if not cred:
            raise NodeError("The selected credential no longer exists")
        if cred["type"] not in d["credential"]:
            raise NodeError(f"Wrong credential type '{cred['type']}' (needs: {', '.join(d['credential'])})")
        return cred["data"]

    def run_sub(self, wid, items):
        if self.depth >= 3:
            raise NodeError("Sub-workflows can be nested at most 3 levels deep")
        wf = self.services.get_workflow(self.user_id, wid)
        if not wf:
            raise NodeError("Sub-workflow not found")
        sub = Engine(wf, self.user_id, self.services, "sub", items or [{}], None, self.depth + 1,
                     cancel=self.cancel_event, execution_id=self.execution_id)
        r = sub.run()
        if r["status"] != "success":
            raise NodeError(f"Sub-workflow '{wf['name']}' failed: {r['error']}")
        return sub.last_output

    # -- main loop
    def run(self):
        order, errs = validate(self.nodes, self.edges)
        if errs:
            self.error = "; ".join(errs)
            return self._result("error")
        try:
            starts = self._starts()
        except ExecError as e:
            self.error = str(e)
            return self._result("error")
        reach = self._reachable(starts)
        self.order = [i for i in order if i in reach]
        self.store.set_order(self.order)
        self.checkpoints = self.store.load_checkpoints()
        status = "success"
        try:
            for nid in self.order:
                n, d = self.by_id[nid], NODES[self.by_id[nid]["type"]]
                ck = self.checkpoints.get(nid)
                if ck and self._restore(n, d, ck):
                    continue
                self.check_cancel()
                self._run_node(n, d, nid in starts, ck)
        except Canceled:
            status, self.error = "canceled", "Canceled by user"
        except WaitSignal as w:
            return self._result("waiting", resumeAt=w.resume_at)
        except Exception as e:  # node failure already recorded in self.error by _run_node
            status = "error"
            self.error = self.error or str(e)
        if status == "success":
            for nid in reversed(self.order):
                r = self.runs.get(nid)
                if r and r["status"] == "success" and self.outputs.get(nid):
                    outs = self.outputs[nid]
                    self.last_output = outs[0] if outs[0] else next((o for o in outs if o), [])
                    break
        return self._result(status)

    def _restore(self, n, d, ck):
        """Use a checkpoint from an earlier attempt instead of running the node again."""
        run = ck["run"]
        if not (run["status"] in ("success", "skipped") or run.get("continued")):
            return False
        self.runs[n["id"]] = run
        k = len(d["outputs"])
        outs = ck["outputs"] if run["status"] != "skipped" and ck["outputs"] is not None else [None] * k
        self.outputs[n["id"]] = outs
        first = next((o for o in outs if o), [])
        if run["status"] != "skipped":
            self.node_view[run.get("name") or node_name(n)] = {"json": first[0] if first else {}, "items": first}
        return True

    def _gather(self, nid, d):
        inputs = [None] * max(1, d["inputs"])
        for e in self.edges:
            if e["target"] != nid:
                continue
            src = self.outputs.get(e["source"])
            sp = int(e.get("sourcePort", 0))
            if src is None or sp >= len(src) or src[sp] is None:
                continue
            tp = int(e.get("targetPort", 0))
            inputs[tp] = (inputs[tp] or []) + src[sp]
        return inputs

    def _save(self, nid, run, outs):
        try:
            self.store.save_checkpoint(nid, run, outs)
        except Exception:  # a checkpoint failure must never be silent, but must not kill the node either
            traceback.print_exc()

    def _run_node(self, n, d, is_start, ck):
        nid, name = n["id"], node_name(n)
        run = {"name": name, "type": n["type"], "status": "running", "started": time.time(), "attempts": 0,
               "inputCount": 0, "outputCounts": [], "input": [], "error": None, "note": None}
        self.runs[nid] = run
        if is_start:
            inputs = [_clean(self.trigger_items if self.trigger_items is not None else [{}])]
        else:
            inputs = self._gather(nid, d)
            if not [x for x in inputs if x]:  # nothing arrived: skipped branch / zero items
                run.update(status="skipped", ms=0, outputCounts=[0] * len(d["outputs"]))
                self.outputs[nid] = [None] * len(d["outputs"])
                self._save(nid, run, None)
                return
            inputs = [x if x is not None else [] for x in inputs]
        if len(inputs[0] or []) > config.MAX_ITEMS:
            raise NodeError(f"Too many items ({len(inputs[0])}); limit is {config.MAX_ITEMS}")
        run["inputCount"] = len(inputs[0])
        run["input"] = _trim(inputs[0][:20])
        self._save(nid, run, None)  # live status for the UI ("running")
        settings = n.get("settings") or {}
        t0 = time.time()
        try:
            params = {f["name"]: f.get("default") for f in d["fields"]}
            params.update(n.get("params") or {})
            if settings.get("disabled"):
                outs = [inputs[0]] + [[] for _ in d["outputs"][1:]]
                run["note"] = "Node disabled – items passed through"
            elif n["type"] == "wait" and float(params.get("seconds") or 0) > config.WAIT_INLINE_MAX:
                if ck and ck["run"]["status"] == "waiting":  # resumed after the parked wait
                    outs, run["note"] = [inputs[0]], "Wait finished"
                else:
                    secs = min(float(params["seconds"]), 30 * 86400)
                    run.update(status="waiting", resumeAt=time.time() + secs, note=f"Parked in the database for {int(secs)}s")
                    self._save(nid, run, None)
                    raise WaitSignal(run["resumeAt"])
            else:
                retries = max(0, min(int(settings.get("retries") or 0), 5))
                while True:
                    run["attempts"] += 1
                    try:
                        outs = d["run"](Ctx(self, n, params, self._credential(n, d), inputs))
                        break
                    except (NodeError, ExprError):
                        if run["attempts"] <= retries:
                            time.sleep(min(float(settings.get("retryDelay") or 1000) / 1000, 10))
                            self.check_cancel()
                            continue
                        raise
            outs = [(_clean(o) if o is not None else []) for o in (outs or [])]
            outs += [[] for _ in range(len(d["outputs"]) - len(outs))]
            for o in outs:
                if len(o) > config.MAX_ITEMS:
                    raise NodeError(f"Too many output items ({len(o)}); limit is {config.MAX_ITEMS}")
            self.outputs[nid] = outs
            run.update(status="success", outputCounts=[len(o) for o in outs], output=_trim(outs))
            first = next((o for o in outs if o), [])
            self.node_view[name] = {"json": first[0] if first else {}, "items": first}
            run["ms"] = int((time.time() - t0) * 1000)
            self._save(nid, run, outs)
        except Canceled:
            run.update(status="canceled", error="Canceled", ms=int((time.time() - t0) * 1000))
            self._save(nid, run, None)
            raise
        except WaitSignal:
            raise
        except (NodeError, ExprError) as e:
            run.update(status="error", error=str(e), ms=int((time.time() - t0) * 1000))
            if settings.get("onError") == "continue":
                out = [{"error": str(e), "failed": True}]
                self.outputs[nid] = [out] + [[] for _ in d["outputs"][1:]]
                run.update(outputCounts=[1] + [0] * (len(d["outputs"]) - 1), output=_trim(self.outputs[nid]),
                           note="Failed, but 'continue on error' is on", continued=True)
                self.node_view[name] = {"json": out[0], "items": out}
                self._save(nid, run, self.outputs[nid])
            else:
                self.error, self.error_node = f"{name}: {e}", name
                self._save(nid, run, None)
                raise
        except Exception as e:  # bug or unexpected library error: never crash the worker
            traceback.print_exc()
            msg = f"{type(e).__name__}: {e}"
            run.update(status="error", error=msg, ms=int((time.time() - t0) * 1000))
            self.error, self.error_node = f"{name}: {msg}", name
            self._save(nid, run, None)
            raise NodeError(msg)

