"""Node library. Every node is: metadata (shown in the UI) + a function run(ctx) -> [items_for_output_0, items_for_output_1, ...].
Items are plain dicts. Nodes run once per execution and loop over all incoming items themselves."""
import copy
import imaplib
import json
import re
import smtplib
import ssl
import time
import urllib.parse
import xml.etree.ElementTree as ET
from email import message_from_bytes, policy
from email.header import decode_header, make_header
from email.message import EmailMessage

from . import net
from .expr import ExprError, _s

NODES = {}
TRIGGERS = ("manual", "webhook", "schedule")


class NodeError(Exception):
    pass


def F(name, label, type="string", default=None, **kw):
    d = {"name": name, "label": label, "type": type, "default": default}
    d.update(kw)
    return d


def node(type, label, group, icon, desc, fields=(), inputs=1, outputs=("Output",), credential=None,
         cred_required=True):
    def deco(fn):
        NODES[type] = dict(type=type, label=label, group=group, icon=icon, description=desc,
                           fields=list(fields), inputs=inputs, outputs=list(outputs),
                           credential=list(credential) if credential else None,
                           cred_required=cred_required, run=fn)
        return fn
    return deco


def public_nodes():
    return [{k: v for k, v in n.items() if k != "run"} for n in NODES.values()]


# ---------------------------------------------------------------- helpers
def get_path(obj, path):
    cur = obj
    for part in str(path).split("."):
        if part == "":
            continue
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.lstrip("-").isdigit():
            try:
                cur = cur[int(part)]
            except IndexError:
                return None
        else:
            return None
    return cur


def set_path(obj, path, value):
    parts = [p for p in str(path).split(".") if p]
    cur = obj
    for p in parts[:-1]:
        if not isinstance(cur.get(p), dict):
            cur[p] = {}
        cur = cur[p]
    if parts:
        cur[parts[-1]] = value


def to_num(v):
    if isinstance(v, bool):
        return float(v)
    if isinstance(v, (int, float)):
        return float(v)
    return float(str(v).strip())


def convert(v, typ):
    if typ in (None, "", "auto"):
        return v
    if typ == "string":
        return _s(v)
    if typ == "number":
        n = to_num(v)
        return int(n) if n == int(n) else n
    if typ == "boolean":
        return v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "y", "on")
    if typ == "json":
        return json.loads(v) if isinstance(v, str) else v
    return v


def parse_json_param(ctx, name, i=0, default=None):
    raw = ctx.raw(name)
    if raw in (None, ""):
        return default
    if not isinstance(raw, str):
        return ctx.resolve(raw, i)
    try:
        return ctx.resolve(json.loads(raw), i)
    except json.JSONDecodeError:
        try:
            return json.loads(ctx.resolve(raw, i))
        except (json.JSONDecodeError, TypeError) as e:
            raise NodeError(f"'{name}' is not valid JSON: {e}")


def kv_to_dict(rows):
    return {r["name"]: r.get("value", "") for r in (rows or []) if r.get("name")}


def http(method, url, headers=None, body=None, timeout=30):
    try:
        return net.request(method, url, headers, body, timeout)
    except net.BlockedError as e:
        raise NodeError(str(e))
    except OSError as e:
        raise NodeError(f"Network error: {e}")


def api_json(method, url, payload=None, headers=None, timeout=60):
    h = {"Accept": "application/json"}
    body = None
    if payload is not None:
        body = json.dumps(payload).encode()
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    status, _, data = http(method, url, h, body, timeout)
    try:
        js = json.loads(data.decode("utf-8", "replace")) if data else {}
    except json.JSONDecodeError:
        js = {"raw": data.decode("utf-8", "replace")[:500]}
    if status >= 400:
        msg = js.get("error", js) if isinstance(js, dict) else js
        if isinstance(msg, dict):
            msg = msg.get("message") or json.dumps(msg)[:300]
        raise NodeError(f"HTTP {status}: {str(msg)[:400]}")
    return js


# ---------------------------------------------------------------- conditions
OPERATORS = [("equals", "equals"), ("not_equals", "does not equal"), ("contains", "contains"),
             ("not_contains", "does not contain"), ("starts_with", "starts with"), ("ends_with", "ends with"),
             ("gt", "is greater than"), ("gte", "is greater or equal"), ("lt", "is less than"),
             ("lte", "is less or equal"), ("is_empty", "is empty"), ("not_empty", "is not empty"),
             ("is_true", "is true"), ("is_false", "is false"), ("regex", "matches regex")]


def check(left, op, right):
    try:
        if op == "equals":
            return left == right or _s(left) == _s(right)
        if op == "not_equals":
            return not (left == right or _s(left) == _s(right))
        if op == "contains":
            return (right in left) if isinstance(left, (list, dict)) else _s(right) in _s(left)
        if op == "not_contains":
            return not check(left, "contains", right)
        if op == "starts_with":
            return _s(left).startswith(_s(right))
        if op == "ends_with":
            return _s(left).endswith(_s(right))
        if op in ("gt", "gte", "lt", "lte"):
            a, b = to_num(left), to_num(right)
            return {"gt": a > b, "gte": a >= b, "lt": a < b, "lte": a <= b}[op]
        if op == "is_empty":
            return left in (None, "", [], {})
        if op == "not_empty":
            return left not in (None, "", [], {})
        if op == "is_true":
            return left is True or _s(left).lower() in ("true", "1", "yes")
        if op == "is_false":
            return left is False or _s(left).lower() in ("false", "0", "no", "")
        if op == "regex":
            return re.search(_s(right), _s(left)) is not None
    except (ValueError, TypeError):
        return False
    raise NodeError(f"Unknown operator '{op}'")


COND_FIELDS = [
    F("conditions", "Conditions", "conditions", [{"left": "{{ $json.value }}", "op": "equals", "right": ""}]),
    F("combine", "Combine with", "select", "and", options=[("and", "ALL must match (AND)"), ("or", "ANY can match (OR)")]),
]


def matches(ctx, i):
    rows = ctx.raw("conditions") or []
    if not rows:
        return True
    results = []
    for r in rows:
        left = ctx.resolve(r.get("left", ""), i)
        right = ctx.resolve(r.get("right", ""), i)
        results.append(check(left, r.get("op", "equals"), right))
    return all(results) if ctx.raw("combine") != "or" else any(results)


# ---------------------------------------------------------------- triggers
SAMPLE = F("sample", "Test data (used by ▶ Run)", "json", "{}",
           help="JSON used as the trigger data when you press Run in the editor.")


@node("manual", "Manual Trigger", "trigger", "▶️", "Starts the workflow when you press Run.", [SAMPLE])
def n_manual(ctx):
    data = parse_json_param(ctx, "sample", 0, {})
    if ctx.items and ctx.items != [{}]:
        return [ctx.items]
    return [data if isinstance(data, list) else [data]]


@node("webhook", "Webhook", "trigger", "🪝", "Starts the workflow when a URL receives a request.", [
    F("path", "Path", "string", "", help="Your URL will be {PUBLIC_URL}/webhook/<path>", required=True),
    F("method", "HTTP method", "select", "POST", options=["ANY", "GET", "POST", "PUT", "PATCH", "DELETE"]),
    F("secret", "Secret token (optional)", "string", "",
      help="If set, callers must send it as header X-Webhook-Secret or ?token="),
    F("respond", "Respond", "select", "immediately",
      options=[("immediately", "Immediately (async)"), ("last_node", "With the last node's output"),
               ("respond_node", "Using a 'Respond to Webhook' node")]),
    SAMPLE])
def n_webhook(ctx):
    if ctx.mode == "webhook":
        return [ctx.items]
    data = parse_json_param(ctx, "sample", 0, {})
    sample = data if isinstance(data, dict) else {"body": data}
    return [[{"headers": {}, "query": {}, "method": "POST", "body": sample.get("body", sample)}]]


@node("schedule", "Schedule", "trigger", "⏰", "Runs the workflow on a timer or cron schedule (workflow must be Active).", [
    F("mode", "Mode", "select", "interval", options=[("interval", "Every X"), ("cron", "Cron expression")]),
    F("every", "Every", "number", 15, showIf={"field": "mode", "equals": "interval"}),
    F("unit", "Unit", "select", "minutes", options=["seconds", "minutes", "hours", "days"],
      showIf={"field": "mode", "equals": "interval"}),
    F("cron", "Cron (min hour day month weekday)", "string", "0 9 * * 1-5",
      showIf={"field": "mode", "equals": "cron"}, help="Example: 0 9 * * 1-5 = 09:00 on weekdays"),
    F("timezone", "Timezone", "string", "UTC", showIf={"field": "mode", "equals": "cron"},
      help="IANA name, e.g. Asia/Kolkata"),
])
def n_schedule(ctx):
    return [ctx.items or [{"timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}]]


# ---------------------------------------------------------------- core
@node("http_request", "HTTP Request", "core", "🌐", "Call any REST API or web page.", [
    F("method", "Method", "select", "GET", options=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"]),
    F("url", "URL", "string", "https://", required=True),
    F("query", "Query parameters", "kv", []),
    F("headers", "Headers", "kv", []),
    F("bodyType", "Body", "select", "none", options=[("none", "None"), ("json", "JSON"), ("form", "Form (urlencoded)"), ("raw", "Raw text")]),
    F("body", "Body content", "json", "", showIf={"field": "bodyType", "in": ["json", "raw"]}),
    F("form", "Form fields", "kv", [], showIf={"field": "bodyType", "equals": "form"}),
    F("fullResponse", "Return full response (status, headers, body)", "bool", False),
    F("failOnError", "Fail on HTTP 4xx/5xx", "bool", True),
    F("timeout", "Timeout (seconds)", "number", 30),
], credential=("http_bearer", "http_header", "http_basic", "google_oauth2", "oauth2_generic"), cred_required=False)
def n_http(ctx):
    out = []
    for i in range(len(ctx.items)):
        url = _s(ctx.p("url", i)).strip()
        if not url.startswith(("http://", "https://")):
            raise NodeError("URL must start with http:// or https://")
        q = {k: _s(v) for k, v in kv_to_dict(ctx.p("query", i)).items()}
        if q:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(q)
        headers = {k: _s(v) for k, v in kv_to_dict(ctx.p("headers", i)).items()}
        c = ctx.cred
        if c:
            if "accessToken" in c:  # OAuth2 credentials (already refreshed by the worker)
                headers["Authorization"] = "Bearer " + c["accessToken"]
            elif "token" in c:
                headers["Authorization"] = "Bearer " + c["token"]
            elif "headerName" in c:
                headers[c["headerName"]] = c["headerValue"]
            elif "user" in c:
                import base64
                headers["Authorization"] = "Basic " + base64.b64encode(f"{c['user']}:{c.get('password', '')}".encode()).decode()
        body, bt = None, ctx.raw("bodyType") or "none"
        if bt == "json":
            body = json.dumps(parse_json_param(ctx, "body", i, {})).encode()
            headers.setdefault("Content-Type", "application/json")
        elif bt == "form":
            body = urllib.parse.urlencode({k: _s(v) for k, v in kv_to_dict(ctx.p("form", i)).items()}).encode()
            headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
        elif bt == "raw":
            body = _s(ctx.p("body", i)).encode()
        status, hdrs, data = http(ctx.raw("method") or "GET", url, headers, body, min(int(ctx.raw("timeout") or 30), 120))
        text = data.decode("utf-8", "replace")
        try:
            parsed = json.loads(text) if text and ("json" in hdrs.get("content-type", "") or text.lstrip()[:1] in "{[") else text
        except json.JSONDecodeError:
            parsed = text
        if status >= 400 and ctx.raw("failOnError") is not False:
            raise NodeError(f"HTTP {status} from {url}: {text[:300]}")
        if ctx.raw("fullResponse"):
            out.append({"statusCode": status, "headers": hdrs, "body": parsed})
        elif isinstance(parsed, list):
            out.extend(x if isinstance(x, dict) else {"value": x} for x in parsed)
        elif isinstance(parsed, dict):
            out.append(parsed)
        else:
            out.append({"data": parsed, "statusCode": status})
    return [out]


@node("set", "Edit Fields (Set)", "core", "✏️", "Create or change fields. Values can use {{ expressions }}.", [
    F("values", "Fields", "kv", [{"name": "greeting", "value": "Hello {{ $json.name | default('world') }}!", "type": "auto"}], typed=True),
    F("keepOthers", "Keep other fields", "bool", True),
])
def n_set(ctx):
    out = []
    for i, it in enumerate(ctx.items):
        new = copy.deepcopy(it) if ctx.raw("keepOthers") is not False else {}
        for row in ctx.raw("values") or []:
            if not row.get("name"):
                continue
            val = ctx.resolve(row.get("value", ""), i)
            try:
                val = convert(val, row.get("type"))
            except (ValueError, TypeError, json.JSONDecodeError) as e:
                raise NodeError(f"Field '{row['name']}': cannot convert to {row.get('type')} ({e})")
            set_path(new, row["name"], val)
        out.append(new)
    return [out]


@node("if", "IF", "core", "🔀", "Route items to the true or false branch.", COND_FIELDS, outputs=("true", "false"))
def n_if(ctx):
    t, f = [], []
    for i, it in enumerate(ctx.items):
        (t if matches(ctx, i) else f).append(it)
    return [t, f]


@node("switch", "Switch", "core", "🚦", "Route items to up to 3 outputs by value (+ fallback).", [
    F("value", "Value to check", "string", "{{ $json.type }}"),
    F("rules", "Rule values (output 1, 2, 3)", "strings", ["a", "b", "c"]),
], outputs=("Rule 1", "Rule 2", "Rule 3", "Fallback"))
def n_switch(ctx):
    outs = [[], [], [], []]
    rules = (ctx.raw("rules") or [])[:3]
    for i, it in enumerate(ctx.items):
        v = _s(ctx.p("value", i))
        for k, r in enumerate(rules):
            if v == _s(ctx.resolve(r, i)):
                outs[k].append(it)
                break
        else:
            outs[3].append(it)
    return outs


@node("filter", "Filter", "core", "🧹", "Keep only the items that match the conditions.", COND_FIELDS)
def n_filter(ctx):
    return [[it for i, it in enumerate(ctx.items) if matches(ctx, i)]]


@node("merge", "Merge", "core", "🔗", "Combine two branches into one.", [
    F("mode", "Mode", "select", "append", options=[("append", "Append (all items)"), ("position", "Combine by position"), ("key", "Combine by matching field")]),
    F("keyA", "Field in input 1", "string", "id", showIf={"field": "mode", "equals": "key"}),
    F("keyB", "Field in input 2", "string", "id", showIf={"field": "mode", "equals": "key"}),
    F("keepUnmatched", "Keep unmatched items from input 1", "bool", False, showIf={"field": "mode", "equals": "key"}),
], inputs=2)
def n_merge(ctx):
    a, b = ctx.inputs[0] or [], ctx.inputs[1] or []
    mode = ctx.raw("mode") or "append"
    if mode == "append":
        return [a + b]
    if mode == "position":
        return [[{**(a[k] if k < len(a) else {}), **(b[k] if k < len(b) else {})} for k in range(max(len(a), len(b)))]]
    ka, kb = ctx.raw("keyA"), ctx.raw("keyB")
    idx = {}
    for it in b:
        idx.setdefault(_s(get_path(it, kb)), it)
    out = []
    for it in a:
        m = idx.get(_s(get_path(it, ka)))
        if m is not None:
            out.append({**it, **m})
        elif ctx.raw("keepUnmatched"):
            out.append(it)
    return [out]


@node("sort", "Sort", "core", "↕️", "Sort items by a field.", [
    F("field", "Field", "string", "value"), F("order", "Order", "select", "asc", options=["asc", "desc"])])
def n_sort(ctx):
    def key(it):
        v = get_path(it, ctx.raw("field"))
        return (v is None, isinstance(v, str), v if not isinstance(v, (dict, list)) else json.dumps(v))
    try:
        return [sorted(ctx.items, key=key, reverse=ctx.raw("order") == "desc")]
    except TypeError:
        raise NodeError("Cannot sort: the field mixes incompatible types")


@node("limit", "Limit", "core", "✂️", "Keep only the first or last N items.", [
    F("max", "Max items", "number", 10), F("keep", "Keep", "select", "first", options=["first", "last"])])
def n_limit(ctx):
    n = max(0, int(ctx.raw("max") or 0))
    return [ctx.items[:n] if ctx.raw("keep") != "last" else ctx.items[-n:] if n else []]


@node("dedupe", "Remove Duplicates", "core", "🧬", "Drop duplicate items.", [
    F("field", "Compare field (empty = whole item)", "string", "")])
def n_dedupe(ctx):
    seen, out = set(), []
    for it in ctx.items:
        k = json.dumps(get_path(it, ctx.raw("field")) if ctx.raw("field") else it, sort_keys=True, default=str)
        if k not in seen:
            seen.add(k)
            out.append(it)
    return [out]


@node("split_out", "Split Out", "core", "🪓", "Turn a list field into separate items.", [
    F("field", "Field containing the list", "string", "items"),
    F("includeOthers", "Copy other fields into each item", "bool", False)])
def n_split(ctx):
    out = []
    for it in ctx.items:
        lst = get_path(it, ctx.raw("field"))
        if lst is None:
            continue
        if not isinstance(lst, list):
            raise NodeError(f"Field '{ctx.raw('field')}' is not a list")
        for el in lst:
            base = {k: v for k, v in it.items() if k != ctx.raw("field")} if ctx.raw("includeOthers") else {}
            out.append({**base, **(el if isinstance(el, dict) else {"value": el})})
    return [out]


@node("aggregate", "Aggregate", "core", "📦", "Combine all items into one item with a list.", [
    F("field", "Collect only this field (empty = whole items)", "string", ""),
    F("destination", "Output field name", "string", "data")])
def n_aggregate(ctx):
    f = ctx.raw("field")
    vals = [get_path(it, f) if f else it for it in ctx.items]
    return [[{ctx.raw("destination") or "data": vals}]]


@node("wait", "Wait", "core", "⏳", "Pause the workflow. Over 30 s it is parked in the database (no worker is held) and resumes later, even after a restart.", [F("seconds", "Seconds (up to 30 days)", "number", 2)])
def n_wait(ctx):
    end = time.time() + min(float(ctx.raw("seconds") or 0), 30)
    while time.time() < end:
        ctx.check_cancel()
        time.sleep(min(0.25, max(0, end - time.time())))
    return [ctx.items]


@node("noop", "No Operation", "core", "⏺️", "Does nothing. Handy as a placeholder or to join branches.")
def n_noop(ctx):
    return [ctx.items]


@node("stop_error", "Stop and Error", "core", "🛑", "Fail the workflow with your own message.", [
    F("message", "Error message", "string", "Something went wrong: {{ $json.reason }}")])
def n_stop(ctx):
    raise NodeError(_s(ctx.p("message", 0)) or "Stopped")


@node("respond_webhook", "Respond to Webhook", "core", "📨", "Send the HTTP response to the caller (use with Webhook → 'Using a Respond node').", [
    F("statusCode", "Status code", "number", 200),
    F("bodyType", "Body", "select", "json", options=["json", "text"]),
    F("body", "Response body", "json", '{"ok": true}'),
    F("headers", "Headers", "kv", [])])
def n_respond(ctx):
    if ctx.engine.response is None:
        body = parse_json_param(ctx, "body", 0, {}) if ctx.raw("bodyType") != "text" else _s(ctx.p("body", 0))
        ctx.engine.response = {"status": int(ctx.raw("statusCode") or 200), "body": body,
                               "headers": {k: _s(v) for k, v in kv_to_dict(ctx.p("headers", 0)).items()}}
    return [ctx.items]


@node("execute_workflow", "Execute Workflow", "core", "🧩", "Run another workflow and use its result (sub-workflow).", [
    F("workflowId", "Workflow", "workflow", "")])
def n_exec_wf(ctx):
    if not ctx.raw("workflowId"):
        raise NodeError("Choose a workflow")
    return [ctx.engine.run_sub(ctx.raw("workflowId"), ctx.items)]


# ---------------------------------------------------------------- AI
PROVIDERS = {
    "openai": ("https://api.openai.com/v1", "gpt-4o-mini"),
    "groq": ("https://api.groq.com/openai/v1", "llama-3.3-70b-versatile"),
    "openrouter": ("https://openrouter.ai/api/v1", "openai/gpt-4o-mini"),
    "together": ("https://api.together.xyz/v1", "meta-llama/Llama-3.3-70B-Instruct-Turbo"),
    "ollama": ("http://localhost:11434/v1", "llama3.2"),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai", "gemini-2.5-flash"),
    "custom": ("", ""),
}


def openai_base(cred):
    base = (cred.get("baseUrl") or PROVIDERS.get(cred.get("provider", "openai"), ("",))[0]).rstrip("/")
    if not base:
        raise NodeError("This credential needs a Base URL")
    return base


AI_FIELDS = [
    F("model", "Model", "string", "", help="Leave empty to use the provider default. Model names change over time."),
    F("system", "System prompt", "text", "You are a helpful assistant."),
    F("prompt", "Prompt", "text", "{{ $json.text }}", required=True),
    F("temperature", "Temperature", "number", 0.7),
    F("maxTokens", "Max tokens", "number", 800),
    F("jsonOutput", "Parse reply as JSON into fields", "bool", False),
]


def _maybe_json(text, ctx):
    if not ctx.raw("jsonOutput"):
        return {}
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    try:
        v = json.loads(t)
        return v if isinstance(v, dict) else {"result": v}
    except json.JSONDecodeError:
        raise NodeError("The model's reply was not valid JSON. Ask for JSON in your prompt.")


@node("ai_chat", "AI Chat (OpenAI-compatible)", "ai", "🤖", "Ask OpenAI, Groq, OpenRouter, Together, Ollama… any OpenAI-compatible API.",
      AI_FIELDS, credential=("openai",))
def n_ai(ctx):
    base = openai_base(ctx.cred)
    model = ctx.raw("model") or PROVIDERS.get(ctx.cred.get("provider", "openai"), ("", ""))[1]
    if not model:
        raise NodeError("Enter a model name")
    out = []
    for i, it in enumerate(ctx.items):
        msgs = []
        if ctx.p("system", i):
            msgs.append({"role": "system", "content": _s(ctx.p("system", i))})
        msgs.append({"role": "user", "content": _s(ctx.p("prompt", i))})
        payload = {"model": model, "messages": msgs, "temperature": float(ctx.raw("temperature") or 0),
                   "max_tokens": int(ctx.raw("maxTokens") or 800)}
        headers = {"Authorization": "Bearer " + ctx.cred.get("apiKey", "")} if ctx.cred.get("apiKey") else {}
        js = api_json("POST", base + "/chat/completions", payload, headers, 120)
        try:
            text = js["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError):
            raise NodeError("Unexpected reply from the API: " + json.dumps(js)[:300])
        out.append({**it, "text": text, "model": js.get("model", model), "usage": js.get("usage"), **_maybe_json(text, ctx)})
    return [out]


@node("claude", "Claude (Anthropic)", "ai", "🧠", "Ask Claude.", [
    F("model", "Model", "string", "claude-sonnet-5-5", help="Any model id from your Anthropic account."), *AI_FIELDS[1:]],
      credential=("anthropic",))
def n_claude(ctx):
    out = []
    for i, it in enumerate(ctx.items):
        payload = {"model": ctx.raw("model") or "claude-sonnet-5-5", "max_tokens": int(ctx.raw("maxTokens") or 800),
                   "temperature": min(1.0, float(ctx.raw("temperature") or 0)),
                   "messages": [{"role": "user", "content": _s(ctx.p("prompt", i))}]}
        if ctx.p("system", i):
            payload["system"] = _s(ctx.p("system", i))
        js = api_json("POST", "https://api.anthropic.com/v1/messages", payload,
                      {"x-api-key": ctx.cred["apiKey"], "anthropic-version": "2023-06-01"}, 120)
        text = "".join(b.get("text", "") for b in js.get("content", []) if b.get("type") == "text")
        out.append({**it, "text": text, "model": js.get("model"), "usage": js.get("usage"), **_maybe_json(text, ctx)})
    return [out]


# ---------------------------------------------------------------- apps
def _smtp_connect(c):
    host, port, sec = c["host"], int(c.get("port") or 587), c.get("security", "starttls")
    try:
        net.check_host(host, port)
        if sec == "ssl":
            s = smtplib.SMTP_SSL(host, port, timeout=30, context=ssl.create_default_context())
        else:
            s = smtplib.SMTP(host, port, timeout=30)
            s.ehlo()
            if sec == "starttls":
                s.starttls(context=ssl.create_default_context())
                s.ehlo()
        if c.get("user"):
            s.login(c["user"], c.get("password", ""))
        return s
    except net.BlockedError as e:
        raise NodeError(str(e))
    except (smtplib.SMTPException, OSError) as e:
        raise NodeError(f"SMTP error: {e}")


@node("email_send", "Send Email", "app", "✉️", "Send an email through SMTP (Gmail needs an App Password).", [
    F("to", "To", "string", "{{ $json.email }}", required=True), F("cc", "Cc", "string", ""),
    F("subject", "Subject", "string", "Hello from FlowForge"), F("body", "Body", "text", "{{ $json.message }}"),
    F("html", "Body is HTML", "bool", False)], credential=("smtp",))
def n_email_send(ctx):
    s = _smtp_connect(ctx.cred)
    out = []
    try:
        for i, it in enumerate(ctx.items):
            m = EmailMessage()
            try:
                m["From"] = ctx.cred.get("from") or ctx.cred.get("user")
                m["To"] = _s(ctx.p("to", i))
                if ctx.p("cc", i):
                    m["Cc"] = _s(ctx.p("cc", i))
                m["Subject"] = _s(ctx.p("subject", i))
            except ValueError as e:
                raise NodeError(f"Invalid email header: {e}")
            body = _s(ctx.p("body", i))
            if ctx.raw("html"):
                m.set_content("This email needs an HTML viewer.")
                m.add_alternative(body, subtype="html")
            else:
                m.set_content(body)
            try:
                s.send_message(m)
            except smtplib.SMTPException as e:
                raise NodeError(f"SMTP error: {e}")
            out.append({**it, "sent": True, "to": m["To"], "subject": m["Subject"]})
    finally:
        try:
            s.quit()
        except Exception:
            pass
    return [out]


def _imap_connect(c):
    host, port = c["host"], int(c.get("port") or 993)
    try:
        net.check_host(host, port)
        m = imaplib.IMAP4_SSL(host, port, timeout=30) if c.get("security", "ssl") == "ssl" else imaplib.IMAP4(host, port, timeout=30)
        m.login(c["user"], c.get("password", ""))
        return m
    except net.BlockedError as e:
        raise NodeError(str(e))
    except (imaplib.IMAP4.error, OSError) as e:
        raise NodeError(f"IMAP error: {e}")


def _hdr(v):
    try:
        return str(make_header(decode_header(v or "")))
    except Exception:
        return v or ""


@node("email_read", "Read Emails", "app", "📥", "Fetch recent emails over IMAP (does not mark them as read).", [
    F("mailbox", "Mailbox", "string", "INBOX"), F("limit", "How many (newest)", "number", 10),
    F("unseenOnly", "Only unread", "bool", True)], credential=("imap",))
def n_email_read(ctx):
    m = _imap_connect(ctx.cred)
    out = []
    try:
        m.select(ctx.raw("mailbox") or "INBOX", readonly=True)
        _, data = m.search(None, "UNSEEN" if ctx.raw("unseenOnly") else "ALL")
        ids = data[0].split()[-max(1, min(int(ctx.raw("limit") or 10), 50)):]
        for mid in reversed(ids):
            _, d = m.fetch(mid, "(BODY.PEEK[])")
            msg = message_from_bytes(d[0][1], policy=policy.default)
            body = msg.get_body(preferencelist=("plain", "html"))
            out.append({"subject": _hdr(msg["Subject"]), "from": _hdr(msg["From"]), "to": _hdr(msg["To"]),
                        "date": msg["Date"], "messageId": msg["Message-ID"],
                        "text": (body.get_content() if body else "")[:20000]})
    except (imaplib.IMAP4.error, OSError) as e:
        raise NodeError(f"IMAP error: {e}")
    finally:
        try:
            m.logout()
        except Exception:
            pass
    return [out]


@node("telegram", "Telegram", "app", "✈️", "Send a message from your Telegram bot.", [
    F("chatId", "Chat ID", "string", "", required=True, help="Message @userinfobot to get yours; the bot must have been started."),
    F("text", "Message", "text", "{{ $json.text }}"),
    F("parseMode", "Format", "select", "", options=[("", "Plain"), ("HTML", "HTML"), ("Markdown", "Markdown")])],
      credential=("telegram",))
def n_telegram(ctx):
    out = []
    for i, it in enumerate(ctx.items):
        p = {"chat_id": _s(ctx.p("chatId", i)), "text": _s(ctx.p("text", i))[:4096]}
        if ctx.raw("parseMode"):
            p["parse_mode"] = ctx.raw("parseMode")
        js = api_json("POST", f"https://api.telegram.org/bot{ctx.cred['botToken']}/sendMessage", p)
        out.append({**it, "messageId": (js.get("result") or {}).get("message_id"), "sent": True})
    return [out]


@node("slack", "Slack", "app", "🟪", "Post to a Slack channel with an Incoming Webhook.", [
    F("text", "Message", "text", "{{ $json.text }}")], credential=("slack_webhook",))
def n_slack(ctx):
    url = ctx.cred["url"]
    if not url.startswith("https://hooks.slack.com/"):
        raise NodeError("Webhook URL must start with https://hooks.slack.com/")
    out = []
    for i, it in enumerate(ctx.items):
        status, _, data = http("POST", url, {"Content-Type": "application/json"}, json.dumps({"text": _s(ctx.p("text", i))}).encode())
        if status >= 400:
            raise NodeError(f"Slack said HTTP {status}: {data[:200].decode('utf-8', 'replace')}")
        out.append({**it, "sent": True})
    return [out]


@node("discord", "Discord", "app", "🎮", "Post to a Discord channel with a webhook.", [
    F("content", "Message", "text", "{{ $json.text }}"), F("username", "Bot name (optional)", "string", "")],
      credential=("discord_webhook",))
def n_discord(ctx):
    url = ctx.cred["url"]
    if not re.match(r"^https://(discord|discordapp)\.com/api/webhooks/", url):
        raise NodeError("Webhook URL must start with https://discord.com/api/webhooks/")
    out = []
    for i, it in enumerate(ctx.items):
        p = {"content": _s(ctx.p("content", i))[:2000]}
        if ctx.raw("username"):
            p["username"] = ctx.raw("username")
        status, _, data = http("POST", url, {"Content-Type": "application/json"}, json.dumps(p).encode())
        if status >= 400:
            raise NodeError(f"Discord said HTTP {status}: {data[:200].decode('utf-8', 'replace')}")
        out.append({**it, "sent": True})
    return [out]


@node("whatsapp", "WhatsApp (Meta Cloud API)", "app", "💬", "Send a WhatsApp text message.", [
    F("to", "To (international format, digits only)", "string", "", required=True),
    F("text", "Message", "text", "{{ $json.text }}")], credential=("whatsapp",))
def n_whatsapp(ctx):
    out = []
    for i, it in enumerate(ctx.items):
        p = {"messaging_product": "whatsapp", "to": re.sub(r"\D", "", _s(ctx.p("to", i))), "type": "text",
             "text": {"body": _s(ctx.p("text", i))}}
        js = api_json("POST", f"https://graph.facebook.com/v21.0/{ctx.cred['phoneNumberId']}/messages", p,
                      {"Authorization": "Bearer " + ctx.cred["accessToken"]})
        out.append({**it, "sent": True, "waId": (js.get("messages") or [{}])[0].get("id")})
    return [out]


def _strip(tag):
    return tag.split("}")[-1]


@node("rss", "RSS Feed Read", "app", "📰", "Read items from an RSS or Atom feed.", [
    F("url", "Feed URL", "string", "https://hnrss.org/frontpage", required=True), F("limit", "Max items", "number", 10)])
def n_rss(ctx):
    status, _, data = http("GET", _s(ctx.p("url", 0)).strip())
    if status >= 400:
        raise NodeError(f"Feed returned HTTP {status}")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise NodeError(f"Not a valid RSS/Atom feed: {e}")
    out = []
    for el in root.iter():
        if _strip(el.tag) in ("item", "entry"):
            row = {}
            for ch in el:
                k = _strip(ch.tag)
                if k == "link":
                    row["link"] = ch.attrib.get("href") or (ch.text or "").strip()
                elif k in ("title", "description", "summary", "pubDate", "updated", "published", "guid", "id"):
                    row[k] = (ch.text or "").strip()
            out.append(row)
        if len(out) >= int(ctx.raw("limit") or 10):
            break
    return [out]


# ---------------------------------------------------------------- credential types
def _test_openai(d):
    js = api_json("GET", openai_base(d) + "/models", None, {"Authorization": "Bearer " + d.get("apiKey", "")}, 20)
    return f"Connected ✓ ({len(js.get('data', []))} models available)"


def _test_anthropic(d):
    api_json("GET", "https://api.anthropic.com/v1/models", None, {"x-api-key": d["apiKey"], "anthropic-version": "2023-06-01"}, 20)
    return "Connected ✓"


def _test_telegram(d):
    js = api_json("GET", f"https://api.telegram.org/bot{d['botToken']}/getMe", None, None, 20)
    return f"Connected ✓ bot @{js['result']['username']}"


def _test_smtp(d):
    s = _smtp_connect(d)
    s.quit()
    return "SMTP login OK ✓"


def _test_imap(d):
    m = _imap_connect(d)
    m.logout()
    return "IMAP login OK ✓"


def _test_discord(d):
    if not re.match(r"^https://(discord|discordapp)\.com/api/webhooks/", d["url"]):
        raise NodeError("URL must start with https://discord.com/api/webhooks/")
    api_json("GET", d["url"], None, None, 20)
    return "Webhook exists ✓"


def _test_slack(d):
    if not d["url"].startswith("https://hooks.slack.com/"):
        raise NodeError("URL must start with https://hooks.slack.com/")
    return "URL format OK ✓ (Slack webhooks can only be verified by sending a message)"


def _test_whatsapp(d):
    js = api_json("GET", f"https://graph.facebook.com/v21.0/{d['phoneNumberId']}?fields=display_phone_number", None,
                  {"Authorization": "Bearer " + d["accessToken"]}, 20)
    return f"Connected ✓ {js.get('display_phone_number', '')}"


def _test_google(d):
    from . import oauth
    if not d.get("refreshToken"):
        raise NodeError("Not connected yet. Save the credential, then click “Connect with Google”.")
    d = oauth.ensure_fresh("google_oauth2", d, None)
    js = api_json("GET", oauth.GOOGLE["userinfo"], None, {"Authorization": "Bearer " + d["accessToken"]}, 20)
    return f"Connected ✓ as {js.get('email', 'your Google account')}"


def _test_oauth_generic(d):
    if not d.get("refreshToken") and not d.get("accessToken"):
        raise NodeError("Not connected yet. Save the credential, then click “Connect”.")
    return "Tokens are stored ✓"


def _fld(name, label, secret=False, **kw):
    return F(name, label, kw.pop("type", "string"), kw.pop("default", ""), secret=secret, **kw)


CRED_TYPES = {
    "openai": dict(label="AI provider (OpenAI-compatible)", test=_test_openai, fields=[
        _fld("provider", "Provider", type="select", default="openai", options=list(PROVIDERS)),
        _fld("apiKey", "API key", True, help="Groq: console.groq.com/keys (free tier). Gemini: aistudio.google.com/apikey. Ollama needs no key."),
        _fld("baseUrl", "Base URL (optional override)", help="Only for 'custom' or to override the provider default.")]),
    "anthropic": dict(label="Anthropic (Claude)", test=_test_anthropic, fields=[_fld("apiKey", "API key", True)]),
    "smtp": dict(label="Email – SMTP (send)", test=_test_smtp, fields=[
        _fld("host", "Host", default="smtp.gmail.com"), _fld("port", "Port", default="587"),
        _fld("security", "Security", type="select", default="starttls", options=["starttls", "ssl", "none"]),
        _fld("user", "Username / email"), _fld("password", "Password / App password", True),
        _fld("from", "From address (optional)")]),
    "imap": dict(label="Email – IMAP (read)", test=_test_imap, fields=[
        _fld("host", "Host", default="imap.gmail.com"), _fld("port", "Port", default="993"),
        _fld("security", "Security", type="select", default="ssl", options=["ssl", "none"]),
        _fld("user", "Username / email"), _fld("password", "Password / App password", True)]),
    "telegram": dict(label="Telegram bot", test=_test_telegram, fields=[_fld("botToken", "Bot token (from @BotFather)", True)]),
    "slack_webhook": dict(label="Slack webhook", test=_test_slack, fields=[_fld("url", "Incoming webhook URL", True)]),
    "discord_webhook": dict(label="Discord webhook", test=_test_discord, fields=[_fld("url", "Webhook URL", True)]),
    "whatsapp": dict(label="WhatsApp Cloud API", test=_test_whatsapp, fields=[
        _fld("accessToken", "Access token", True), _fld("phoneNumberId", "Phone number ID")]),
    "google_oauth2": dict(label="Google (OAuth2: Gmail, Sheets, Calendar, Drive)", oauth=True, test=_test_google, fields=[
        _fld("clientId", "Client ID", help="Google Cloud Console → APIs & Services → Credentials → OAuth client (Web application)."),
        _fld("clientSecret", "Client secret", True),
        _fld("scopeSet", "Access to", type="select", default="gmail", options=["gmail", "sheets", "calendar", "drive", "all"]),
        _fld("extraScopes", "Extra scopes (optional, space separated)")]),
    "oauth2_generic": dict(label="OAuth2 (any provider)", oauth=True, test=_test_oauth_generic, fields=[
        _fld("authUrl", "Authorization URL"), _fld("tokenUrl", "Access token URL"), _fld("clientId", "Client ID"),
        _fld("clientSecret", "Client secret", True), _fld("scope", "Scopes (space separated)")]),
    "http_bearer": dict(label="HTTP – Bearer token", test=None, fields=[_fld("token", "Token", True)]),
    "http_header": dict(label="HTTP – custom header", test=None, fields=[_fld("headerName", "Header name", default="X-API-Key"), _fld("headerValue", "Header value", True)]),
    "http_basic": dict(label="HTTP – basic auth", test=None, fields=[_fld("user", "Username"), _fld("password", "Password", True)]),
}


_NON_CHAT = ("embed", "whisper", "tts", "dall-e", "moderation", "transcribe", "guard", "rerank")


def list_models(ctype, d):
    """Model ids the provider offers for this credential (used by the model dropdown in the editor)."""
    if ctype == "anthropic":
        js = api_json("GET", "https://api.anthropic.com/v1/models?limit=100", None,
                      {"x-api-key": d.get("apiKey", ""), "anthropic-version": "2023-06-01"}, 20)
        ids = [m.get("id") for m in (js.get("data") or []) if isinstance(m, dict)]
    elif ctype == "openai":
        headers = {"Authorization": "Bearer " + d["apiKey"]} if d.get("apiKey") else {}
        js = api_json("GET", openai_base(d) + "/models", None, headers, 20)
        raw = js.get("data") if isinstance(js, dict) else js
        ids = [(m.get("id") if isinstance(m, dict) else str(m)) for m in (raw or [])]
        ids = [i for i in ids if i and not any(w in i.lower() for w in _NON_CHAT)]
    else:
        raise NodeError("This credential type has no model list")
    return sorted({i[7:] if i.startswith("models/") else i for i in ids if i})


def public_cred_types():
    return {k: {"label": v["label"], "fields": v["fields"], "testable": bool(v["test"]), "oauth": bool(v.get("oauth"))}
            for k, v in CRED_TYPES.items()}


from . import google  # noqa: E402,F401  (registers the Gmail / Sheets / Calendar / Drive nodes)
