"""Forge AI: turns a chat message into a FlowForge workflow.

Pure logic, no database and no network (the API layer injects the LLM call and the saved credentials), so it can be unit-tested.
Flow:  catalog of REAL nodes -> prompt -> LLM JSON -> validate (+ one repair round) -> native nodes/edges (the exact format the
editor and /api/workflows use) -> auto layout.  The AI never invents ids, positions, credentials or secrets: code does that.
"""
import ast
import copy
import json
import re
import secrets

from . import nodes as N
from .engine import validate as engine_validate
from .expr import FILTERS, TEMPLATE, _preprocess
from .scheduler import _zone, parse_cron

# Nodes Forge AI may use. Everything else in nodes.NODES is hidden from the model (Google nodes need OAuth, execute_workflow needs a
# workflow id, noop/stop_error are plumbing). The catalog is generated from nodes.NODES, so it can never drift from the real nodes.
EXCLUDED = {"execute_workflow", "noop", "stop_error", "gmail", "google_sheets", "google_calendar", "google_drive"}

# Values that belong to the user. The AI must leave them "" (unless the user typed them in the chat); the app asks for them.
USER_FIELDS = {("email_send", "to"), ("whatsapp", "to"), ("telegram", "chatId"), ("gmail", "to")}

HINTS = {
    ("schedule", "cron"): "5 fields: min hour day month weekday. 0 7 * * * = every day 07:00",
    ("schedule", "timezone"): "IANA name; India = Asia/Kolkata",
    ("webhook", "path"): "short url slug",
    ("set", "values"): "rows {name,value,type}; type auto|string|number|boolean|json",
    ("email_send", "to"): 'user-owned: "" unless the user typed an address',
    ("whatsapp", "to"): 'user-owned: "" unless the user typed a number',
    ("telegram", "chatId"): 'user-owned: "" unless the user typed it',
    ("ai_chat", "prompt"): "what to ask the model; may use {{ expressions }}",
    ("http_request", "url"): "full https:// URL",
    ("rss", "url"): "feed URL",
}

PRODUCES = {
    "manual": "item = the sample JSON", "webhook": ".body .query .headers .method", "schedule": ".timestamp",
    "http_request": "the response JSON fields (plain text: .data)", "rss": "one item per entry: .title .link .description .pubDate",
    "aggregate": "ONE item holding the list in field `destination`", "ai_chat": "adds .text (the reply)", "claude": "adds .text (the reply)",
    "email_read": ".subject .from .to .date .text", "split_out": "one item per list element", "set": "your fields (+ previous ones if keepOthers)",
    "if": "outputs true / false", "filter": "only matching items",
}

NW, GAP_X, GAP_Y, X0, Y0 = 200, 80, 44, 60, 140     # same node width as the editor; 280px column step

STR = {
    "en": {
        "need_cred": "No saved {label} credential yet for: {nodes}. Add it with the button (I never invent keys or tokens).",
        "need_field": "{node}: \"{field}\" is empty. Tell me the value in the chat and I will fill it in.",
        "note_active": "Schedule and Webhook triggers only fire while the workflow is Active (switch in the top bar). Test Run works without that.",
        "note_cred": "{node} uses your saved credential \"{cred}\" (change it in the node if you want another one).",
        "fail": "I could not build a valid workflow from that, even after one fix attempt. Nothing was changed on your canvas.",
        "fail_json": "The AI model did not return usable JSON.",
        "empty_reply": "Done.",
        "note_removed": "Removed from the canvas: {names} (Ctrl+Z brings them back).",
    },
    "hinglish": {
        "need_cred": "{label} ka saved credential abhi nahi hai: {nodes}. Neeche ke button se add kar do (main key/token khud nahi bharta).",
        "need_field": "{node}: \"{field}\" khaali hai. Chat me value bata do, main bhar dunga.",
        "note_active": "Schedule aur Webhook tabhi chalte hain jab workflow Active ho (top bar ka switch). Test Run uske bina bhi chalta hai.",
        "note_cred": "{node} me tumhara saved credential \"{cred}\" laga diya (doosra chahiye to node me badal lo).",
        "fail": "Ek fix try karne ke baad bhi valid workflow nahi ban paya. Tumhare canvas me kuch nahi badla.",
        "fail_json": "AI model ne sahi JSON nahi diya.",
        "empty_reply": "Ho gaya.",
        "note_removed": "Canvas se hata diye: {names} (Ctrl+Z se wapas aa jayenge).",
    },
    "hindi": {
        "need_cred": "{label} का saved credential अभी नहीं है: {nodes}. नीचे के बटन से जोड़ दो (मैं key/token खुद नहीं भरता).",
        "need_field": "{node}: \"{field}\" खाली है. चैट में वैल्यू बता दो, मैं भर दूँगा.",
        "note_active": "Schedule और Webhook तभी चलते हैं जब workflow Active हो (ऊपर का switch). Test Run उसके बिना भी चलता है.",
        "note_cred": "{node} में तुम्हारा saved credential \"{cred}\" लगा दिया (दूसरा चाहिए तो node में बदल लो).",
        "fail": "एक fix की कोशिश के बाद भी valid workflow नहीं बन पाया. तुम्हारे canvas में कुछ नहीं बदला.",
        "fail_json": "AI model ने सही JSON नहीं दिया.",
        "empty_reply": "हो गया.",
        "note_removed": "Canvas से हटा दिए: {names} (Ctrl+Z से वापस आ जाएंगे).",
    },
}
HINGLISH_WORDS = {"karo", "kar", "karna", "bhejo", "bhej", "roz", "subah", "shaam", "baje", "hai", "hain", "mujhe", "mera", "meri", "ka", "ki", "ko", "se", "mein",
                  "aur", "nahi", "chahiye", "bana", "banao", "dena", "jagah", "wala", "wali", "abhi", "phir", "toh", "kya", "kaise", "bata", "batao", "rozana"}


def detect_lang(text):
    t = text or ""
    if re.search(r"[\u0900-\u097F]", t):
        return "hindi"
    words = set(re.findall(r"[a-z]+", t.lower()))
    return "hinglish" if len(words & HINGLISH_WORDS) >= 2 else "en"


def S(lang, key, **kw):
    return STR.get(lang, STR["en"])[key].format(**kw)


# ---------------------------------------------------------------------------------------------------------------- catalog
def allowed_defs():
    return {t: d for t, d in N.NODES.items() if t not in EXCLUDED}


def _opt_values(f):
    return [o[0] if isinstance(o, (list, tuple)) else o for o in (f.get("options") or [])]


def _short(v, n=44):
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    return s if len(s) <= n else s[: n - 1] + "…"


def _fmt_field(node_type, f):
    t, name = f["type"], f["name"]
    if t == "select":
        ty = "{" + "|".join(str(x) for x in _opt_values(f)) + "}"
    elif t == "kv":
        ty = "[{name,value" + (",type" if f.get("typed") else "") + "}]"
    elif t == "conditions":
        ty = "[{left,op,right}]"
    elif t == "strings":
        ty = "[str]"
    else:
        ty = t
    d = f.get("default")
    default = "" if d in (None, "", []) or t in ("kv", "conditions") else "=" + _short(d)
    show = ""
    si = f.get("showIf")
    if si:
        show = f" (only if {si['field']}" + (f"={si['equals']}" if "equals" in si else f"∈{si['in']}") + ")"
    hint = HINTS.get((node_type, name))
    return f"{name}:{ty}{default}{'*' if f.get('required') else ''}{show}" + (f" /* {hint} */" if hint else "")


_CATALOG = None


def build_catalog():
    """One compact line per real node: type | label | outputs | credential types | fields (name:type=default, * = required)."""
    global _CATALOG
    if _CATALOG:
        return _CATALOG
    lines = []
    for t, d in allowed_defs().items():
        outs = d["outputs"] if len(d["outputs"]) > 1 else []
        head = f"- {t} [{d['group']}] {d['label']}" + (f" | outputs: {','.join(outs)}" if outs else "") + (f" | credential: {'/'.join(d['credential'])}" if d.get("credential") else "")
        fields = [f for f in d["fields"] if not (f["name"] == "sample" and t not in ("manual", "webhook"))]
        if t == "manual":
            fields = []
        body = "; ".join(_fmt_field(t, f) for f in fields)
        prod = f" | produces: {PRODUCES[t]}" if t in PRODUCES else ""
        lines.append(f"{head} | fields: {body or '(none)'}{prod}")
    _CATALOG = "\n".join(lines)
    return _CATALOG


EXAMPLES = [
    ("Roz subah 7 baje motivational quote WhatsApp karo", {
        "action": "build", "name": "Daily motivational quote",
        "reply": "Roz subah 7 baje (IST) ek naya motivational quote WhatsApp par jayega. Number aur WhatsApp credential tum bharoge.",
        "nodes": [
            {"id": "n1", "type": "schedule", "name": "Every day 7 AM", "params": {"mode": "cron", "cron": "0 7 * * *", "timezone": "Asia/Kolkata"}},
            {"id": "n2", "type": "ai_chat", "name": "Write quote", "params": {"system": "You write short, original motivational quotes.", "prompt": "Write one short motivational quote for today. Reply with the quote only.", "temperature": 0.9, "maxTokens": 120}},
            {"id": "n3", "type": "whatsapp", "name": "Send on WhatsApp", "params": {"to": "", "text": "{{ $json.text }}"}}],
        "edges": [{"from": "n1", "to": "n2"}, {"from": "n2", "to": "n3"}], "questions": []}),
    ("Every weekday 9am email me the top tech headlines", {
        "action": "build", "name": "Tech news digest",
        "reply": "Every weekday at 9:00 (IST) the top 5 tech headlines are emailed. Tell me your email address and add an SMTP credential.",
        "nodes": [
            {"id": "n1", "type": "schedule", "name": "Weekdays 9 AM", "params": {"mode": "cron", "cron": "0 9 * * 1-5", "timezone": "Asia/Kolkata"}},
            {"id": "n2", "type": "rss", "name": "Read tech news", "params": {"url": "https://hnrss.org/frontpage", "limit": 5}},
            {"id": "n3", "type": "aggregate", "name": "Collect headlines", "params": {"field": "title", "destination": "titles"}},
            {"id": "n4", "type": "set", "name": "Build email", "params": {"keepOthers": False, "values": [{"name": "body", "value": "Top tech news:\n{{ $json.titles | join('\n- ') }}", "type": "string"}]}},
            {"id": "n5", "type": "email_send", "name": "Send email", "params": {"to": "", "subject": "Your tech news digest", "body": "{{ $json.body }}"}}],
        "edges": [{"from": "n1", "to": "n2"}, {"from": "n2", "to": "n3"}, {"from": "n3", "to": "n4"}, {"from": "n4", "to": "n5"}], "questions": []}),
]

RULES = """You are Forge AI, the workflow builder inside FlowForge (a visual workflow tool like n8n). You turn the user's request into a workflow that uses ONLY the nodes in the CATALOG. Never use a node type that is not in the catalog.

OUTPUT: reply with exactly ONE JSON object and nothing else (no markdown, no code fences, no text before or after).
{"action":"build|edit|ask|chat","reply":"...","name":"...","nodes":[{"id":"n1","type":"<catalog type>","name":"<unique readable name>","params":{...}}],"edges":[{"from":"n1","to":"n2","fromPort":0,"toPort":0}],"questions":["..."]}

ACTIONS
- build: a new workflow (canvas empty, or the user clearly wants a different one). Give the complete nodes + edges.
- edit: the user changes the workflow that is CURRENTLY on the canvas ("make it 8 instead of 7", "send a joke instead"). Return the COMPLETE final graph. Reuse the existing node id for every node that stays. For an existing node, only the params you give are changed (they are merged into its current params). A node you leave out is deleted. Do NOT start from scratch for a small change.
- ask: you cannot tell what to build at all. No nodes. Put ONE short question in reply. Never guess.
- chat: greetings or questions about the tool. No nodes.
- If you can build most of it but one detail is unknown (for example WHERE to send the result), build the part you understand and put the open question in questions (a plain string, same language as the user).

RULES
1. reply = 1-3 short sentences in the user's language (Hindi, Hinglish or English: mirror the user). Say what you built and any assumption you made (timezone, feed, model). Do not list node types, do not mention JSON.
2. Start every workflow with a trigger: manual (user presses Run; use when no schedule/webhook is requested), schedule (time based), or webhook (called from outside). Then chain the nodes in order with edges. Every non-trigger node needs an incoming edge. No loops.
3. Fill every setting the workflow needs, with sensible values. Give each node a short, unique, descriptive name.
4. NEVER invent secrets or personal data: no API keys, tokens, passwords, webhook URLs. Credentials are attached by the app. Fields marked user-owned (email "to", whatsapp "to", telegram "chatId") stay "" unless the user typed that value in the chat. Do not ask about credentials in reply or questions: the app asks for them.
5. Expressions: {{ $json.field }} = field of the previous node's item; {{ $node["Node Name"].json.field }} = any earlier node (exact name). Filters: {{ $json.text | upper }}; available: upper lower title trim length default(x) join(sep) first last truncate(n) replace(a,b) round(n) int string json. Use and / or / not (not && ||).
6. Nodes process ALL incoming items and send/AI nodes act once per item. To send ONE message built from many items (e.g. news headlines), put an aggregate node before it.
7. Messaging/AI nodes read {{ $json.text }} by default. An ai_chat node adds .text. If a later node needs fields from before the AI node, use {{ $node["Name"].json.field }}.
8. Schedule: mode "cron" for clock times (timezone Asia/Kolkata unless the user names another), mode "interval" (every + unit) for "every N minutes". Webhook: give a short path slug.
9. Conditions rows are {left,op,right}; op is one of equals not_equals contains not_contains starts_with ends_with gt gte lt lte is_empty not_empty is_true is_false regex.
10. When the user wants an AI to write/summarise/translate something, use ai_chat (OpenAI-compatible: OpenAI, Groq, OpenRouter...) unless they ask for Claude. Leave params.model empty.
11. Only use what the catalog offers. If the user asks for something the catalog cannot do (e.g. Google Sheets, Instagram), say so in reply and build the closest possible part, or use action "ask".
CATALOG (type [group] label | credential | fields: name:type=default, * required, {a|b} options, [..] list):
"""


def system_prompt():
    ex = "\n".join(f"USER: {u}\nYOU: {json.dumps(a, ensure_ascii=False, separators=(',', ':'))}" for u, a in EXAMPLES)
    return RULES + build_catalog() + "\n\nEXAMPLES (format only; build what the user actually asks for):\n" + ex


def _trim(v, n=500):
    if isinstance(v, str):
        return v if len(v) <= n else v[:n] + "…(truncated, omit this param if you do not change it)"
    if isinstance(v, list):
        return [_trim(x, n) for x in v]
    if isinstance(v, dict):
        return {k: _trim(x, n) for k, x in v.items()}
    return v


def canvas_block(nodes, edges, name=""):
    if not nodes:
        return "CURRENT CANVAS: empty (use action build for a workflow)."
    cur = {"name": name, "nodes": [{"id": n["id"], "type": n["type"], "name": n.get("name"), "params": _trim(n.get("params") or {})} for n in nodes],
           "edges": [{"from": e["source"], "to": e["target"], "fromPort": e.get("sourcePort", 0), "toPort": e.get("targetPort", 0)} for e in edges]}
    return "CURRENT CANVAS (edit this workflow when the user asks for a change; keep these ids):\n" + json.dumps(cur, ensure_ascii=False, separators=(",", ":"))


def build_messages(message, history, nodes, edges, name=""):
    convo = ""
    for h in (history or [])[-8:]:
        who = "USER" if h.get("role") == "user" else "FORGE AI"
        convo += f"{who}: {str(h.get('content', ''))[:600]}\n"
    user = canvas_block(nodes, edges, name) + ("\n\nCHAT SO FAR:\n" + convo.strip() if convo else "") + "\n\nUSER REQUEST:\n" + message.strip() + \
        "\n\nRespond with the JSON object only."
    return [{"role": "system", "content": system_prompt()}, {"role": "user", "content": user}]


# ---------------------------------------------------------------------------------------------------------------- parsing
def parse_json(text):
    t = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.S).strip()
    i, j = t.find("{"), t.rfind("}")
    if i < 0 or j <= i:
        raise ValueError("The reply is not a JSON object.")
    try:
        v = json.loads(t[i: j + 1])
    except json.JSONDecodeError as e:
        raise ValueError(f"The reply is not valid JSON ({e.msg} at char {e.pos}).")
    if not isinstance(v, dict):
        raise ValueError("The reply must be one JSON object.")
    return v


# ---------------------------------------------------------------------------------------------------------------- params
def _visible(defn, params, f):
    si = f.get("showIf")
    if not si:
        return True
    ref = next((x for x in defn["fields"] if x["name"] == si["field"]), {})
    cur = params.get(si["field"], ref.get("default"))
    return cur in si["in"] if "in" in si else cur == si.get("equals")


def _coerce(f, v, where, errs):
    t, name = f["type"], f["name"]
    try:
        if t in ("string", "text"):
            if isinstance(v, (dict, list)):
                return json.dumps(v, ensure_ascii=False)
            return "" if v is None else (("true" if v else "false") if isinstance(v, bool) else str(v))
        if t == "number":
            if v in ("", None):
                return ""
            n = float(v)
            return int(n) if n == int(n) else n
        if t == "bool":
            if isinstance(v, bool):
                return v
            if str(v).strip().lower() in ("true", "1", "yes"):
                return True
            if str(v).strip().lower() in ("false", "0", "no", ""):
                return False
            raise ValueError("expected true or false")
        if t == "select":
            opts = f.get("options") or []
            for o in opts:
                val, label = (o[0], o[1]) if isinstance(o, (list, tuple)) else (o, o)
                if str(v).strip().lower() in (str(val).lower(), str(label).lower()):
                    return val
            raise ValueError(f"must be one of {_opt_values(f)}")
        if t == "json":
            if isinstance(v, (dict, list)):
                return json.dumps(v, ensure_ascii=False)
            s = "" if v is None else str(v)
            if s.strip() and "{{" not in s:
                json.loads(s)
            return s
        if t == "kv":
            rows = [{"name": k, "value": x} for k, x in v.items()] if isinstance(v, dict) else v
            if not isinstance(rows, list):
                raise ValueError("expected a list of {name,value}")
            out = []
            for r in rows:
                if not isinstance(r, dict) or not r.get("name"):
                    raise ValueError("every row needs a name")
                val = r.get("value", "")
                val = json.dumps(val, ensure_ascii=False) if isinstance(val, (dict, list)) else ("true" if val is True else "false" if val is False else "" if val is None else str(val))
                row = {"name": str(r["name"]), "value": val}
                if f.get("typed"):
                    ty = str(r.get("type") or "auto").lower()
                    row["type"] = ty if ty in ("auto", "string", "number", "boolean", "json") else "auto"
                out.append(row)
            return out
        if t == "strings":
            return [str(x) for x in v] if isinstance(v, list) else [str(v)]
        if t == "conditions":
            if not isinstance(v, list):
                raise ValueError("expected a list of {left,op,right}")
            ops = {o[0] for o in N.OPERATORS}
            out = []
            for r in v:
                op = str(r.get("op") or "equals")
                if op not in ops:
                    raise ValueError(f"unknown operator '{op}'")
                out.append({"left": str(r.get("left", "")), "op": op, "right": "" if r.get("right") is None else str(r.get("right"))})
            return out
    except (ValueError, TypeError, AttributeError) as e:
        errs.append(f'{where}: field "{name}" is invalid ({e}).')
        return f.get("default")
    return v


def _walk_strings(v):
    if isinstance(v, str):
        yield v
    elif isinstance(v, list):
        for x in v:
            yield from _walk_strings(x)
    elif isinstance(v, dict):
        for x in v.values():
            yield from _walk_strings(x)


LITERAL = re.compile(r"""'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*\"""", re.S)


def _fix_exprs(v):
    """A model writes join('\n- ') with a REAL newline inside the quotes, which is a syntax error in an expression. Escape it."""
    if isinstance(v, str):
        if "{{" not in v:
            return v
        return TEMPLATE.sub(lambda m: "{{" + LITERAL.sub(lambda q: q.group(0).replace("\n", "\\n"), m.group(1)) + "}}", v)
    if isinstance(v, list):
        return [_fix_exprs(x) for x in v]
    if isinstance(v, dict):
        return {k: _fix_exprs(x) for k, x in v.items()}
    return v


NODE_REF = re.compile(r"""\$node\[\s*["']([^"']+)["']\s*\]""")


def _check_expressions(where, params, names, errs):
    for s in _walk_strings(params):
        if "{{" not in s:
            continue
        for m in TEMPLATE.finditer(s):
            code = _preprocess(m.group(1)).strip()
            try:
                ast.parse(code, mode="eval")
            except SyntaxError as e:
                errs.append(f"{where}: bad expression {{{{ {m.group(1).strip()} }}}} ({e.msg}). Use Python-style syntax with and / or / not.")
                continue
            for fn in re.findall(r"\|\s*([A-Za-z_]\w*)", LITERAL.sub("''", code)):
                if fn not in FILTERS:
                    errs.append(f"{where}: unknown filter '{fn}' in {{{{ {m.group(1).strip()} }}}}. Available: {', '.join(sorted(FILTERS))}.")
        for ref in NODE_REF.findall(s):
            if ref not in names:
                errs.append(f'{where}: expression refers to node "{ref}" which does not exist. Existing names: {sorted(names)}.')


def _clean_params(ntype, defn, given, base, where, errs):
    """Merge the AI's params into `base` (defaults for a new node, current params for an existing one)."""
    params = copy.deepcopy(base)
    fields = {f["name"]: f for f in defn["fields"]}
    for k, v in (given or {}).items():
        if k in fields:
            params[k] = _coerce(fields[k], v, where, errs)
    return params


def _slug(s):
    return re.sub(r"[^a-z0-9-]+", "-", str(s or "").lower()).strip("-")[:30]


def _rid(n=3):
    return secrets.token_hex(n)


# ---------------------------------------------------------------------------------------------------------------- layout
def node_h(defn):
    return max(64, 30 + max(defn["inputs"], len(defn["outputs"])) * 24)


def layout(nodes, edges, only=None):
    """Left-to-right layered layout. Writes node['position'] for every node (or only for ids in `only`). No overlaps by construction:
    one column per depth (280px step > node width 200) and nodes inside a column are stacked with a vertical gap."""
    by_id = {n["id"]: n for n in nodes}
    defs = {n["id"]: N.NODES.get(n["type"]) or {"inputs": 1, "outputs": ["Output"]} for n in nodes}
    parents = {n["id"]: [] for n in nodes}
    for e in edges:
        if e["source"] in by_id and e["target"] in by_id:
            parents[e["target"]].append((e["source"], e.get("sourcePort", 0)))
    depth, state = {}, {}

    def dep(i):
        if i in depth:
            return depth[i]
        if state.get(i):
            return 0
        state[i] = True
        depth[i] = 1 + max([dep(p) for p, _ in parents[i]], default=-1)
        return depth[i]

    for n in nodes:
        dep(n["id"])
    cols = {}
    for n in nodes:
        cols.setdefault(depth[n["id"]], []).append(n["id"])
    ypos = {}
    for d in sorted(cols):
        want = {}
        for i in cols[d]:
            ys = []
            for p, port in parents[i]:
                pd = defs[p]
                outs = len(pd["outputs"])
                ys.append(ypos[p] + node_h(pd) / 2 + (port - (outs - 1) / 2) * 100 * (1 if outs > 1 else 0))
            want[i] = (sum(ys) / len(ys) - node_h(defs[i]) / 2) if ys else None
        order = sorted(cols[d], key=lambda i: (want[i] is None, want[i] if want[i] is not None else 0, cols[d].index(i)))
        cursor = None
        for i in order:
            y = want[i] if want[i] is not None else (Y0 if cursor is None else cursor)
            if cursor is not None:
                y = max(y, cursor)
            ypos[i] = y
            cursor = y + node_h(defs[i]) + GAP_Y
    top = min(ypos.values()) if ypos else 0
    for n in nodes:
        if only is not None and n["id"] not in only:
            continue
        n["position"] = {"x": int(round((X0 + depth[n["id"]] * (NW + GAP_X)) / 4) * 4), "y": int(round((ypos[n["id"]] - top + Y0) / 4) * 4)}


def _overlap(a, ha, b, hb, pad=24):
    return not (a["x"] + NW + pad <= b["x"] or b["x"] + NW + pad <= a["x"] or a["y"] + ha + pad <= b["y"] or b["y"] + hb + pad <= a["y"])


def place(nodes, edges, new_ids):
    """New canvas -> full layout. Edit -> keep existing positions, lay out only the new nodes, and fall back to a full layout if a new node
    would land on top of an existing one."""
    if new_ids is None or len(new_ids) == len(nodes):
        layout(nodes, edges)
        return
    layout(nodes, edges, only=set(new_ids))
    for n in nodes:
        if n["id"] in new_ids:
            hn = node_h(N.NODES[n["type"]])
            for o in nodes:
                if o is n:
                    continue
                if o["id"] in new_ids and o["id"] > n["id"]:
                    continue
                if _overlap(n["position"], hn, o["position"], node_h(N.NODES[o["type"]])):
                    layout(nodes, edges)
                    return


# ---------------------------------------------------------------------------------------------------------------- plan -> native
def _credential_label(types):
    return " / ".join(N.CRED_TYPES[t]["label"] for t in types if t in N.CRED_TYPES) or "credential"


def process_plan(plan, cur_nodes, cur_edges, saved_creds, prefer_cred=None, lang="en", user_text=""):
    """Validate the AI's plan and convert it to native workflow objects. Returns (result, errors). errors == [] means success."""
    errs = []
    action = plan.get("action")
    if action not in ("build", "edit", "ask", "chat"):
        return None, [f'"action" must be build, edit, ask or chat (got {action!r}).']
    reply = str(plan.get("reply") or "").strip()
    questions = [str(q).strip() for q in (plan.get("questions") or []) if str(q).strip()][:3]
    if action in ("ask", "chat"):
        return {"action": action, "reply": reply or S(lang, "empty_reply"), "questions": questions}, []
    if action == "edit" and not cur_nodes:
        action = "build"
    defs = allowed_defs()
    plan_nodes = plan.get("nodes")
    if not isinstance(plan_nodes, list) or not plan_nodes:
        return None, ['"nodes" must be a non-empty list for build/edit.']
    if len(plan_nodes) > 40:
        return None, ["Too many nodes (max 40)."]
    existing = {n["id"]: n for n in cur_nodes}
    out_nodes, idmap, names_used = [], {}, set()
    pending = []
    for i, pn in enumerate(plan_nodes):
        if not isinstance(pn, dict):
            errs.append(f"nodes[{i}] must be an object.")
            continue
        ref = str(pn.get("id") or f"auto{i}")
        if ref in idmap:
            errs.append(f'Duplicate node id "{ref}".')
            continue
        ex = existing.get(ref) if action == "edit" else None
        ntype = pn.get("type") or (ex["type"] if ex else None)
        if ntype not in N.NODES or (ntype not in defs and not (ex and ex["type"] == ntype)):
            errs.append(f'nodes[{i}]: unknown node type {ntype!r}. Use only catalog types: {", ".join(sorted(defs))}.')
            continue
        if ex and ex["type"] != ntype:
            errs.append(f'Node "{ref}" already exists as {ex["type"]}; to change its type give the new node a NEW id and leave the old one out.')
            continue
        d = N.NODES[ntype]
        if ex:
            nid, base, name, cred, settings, pos = ex["id"], ex.get("params") or {}, ex.get("name") or d["label"], ex.get("credentialId"), ex.get("settings") or {}, ex.get("position")
        else:
            nid = "n" + _rid(6)
            base = {f["name"]: copy.deepcopy(f["default"]) for f in d["fields"] if f.get("default") is not None}
            name, cred, settings, pos = d["label"], None, {}, None
        want_name = str(pn.get("name") or "").strip()[:80]
        if want_name:
            name = want_name
        idmap[ref] = nid
        pending.append((ref, nid, ntype, d, name, base, cred, settings, pos, pn.get("params") or {}, ex is not None))
    if errs:
        return None, errs
    for ref, nid, ntype, d, name, base, cred, settings, pos, given, is_ex in pending:      # unique names
        n0, k = name, 2
        while name in names_used:
            name, k = f"{n0} {k}", k + 1
        names_used.add(name)
        where = f'Node "{name}" ({ntype})'
        if not isinstance(given, dict):
            errs.append(f"{where}: params must be an object.")
            given = {}
        params = _fix_exprs(_clean_params(ntype, d, given, base, where, errs))
        if ntype in ("ai_chat", "claude"):                      # a model name the user never mentioned is a guess (e.g. "gpt-4" on Groq): keep the old value / provider default
            m, old_m = str(params.get("model") or ""), str(base.get("model") or "")
            if m and m != old_m and m.lower() not in (user_text or "").lower():
                params["model"] = old_m
        if ntype == "http_request":                               # secrets are never written by the AI: they live in credentials
            for row in params.get("headers") or []:
                hn, hv = str(row.get("name", "")).lower(), str(row.get("value", ""))
                if "{{" not in hv and hv.strip() and (hn in ("authorization", "x-api-key", "api-key", "apikey", "x-auth-token") or "token" in hn or "secret" in hn):
                    errs.append(f'{where}: do not put the secret header "{row.get("name")}" in the workflow. Leave auth headers out; the user attaches an HTTP credential.')
            if re.search(r"[?&](?:api[_-]?key|apikey|access_token|token|secret|key)=[^&{\s]{3,}", str(params.get("url") or ""), re.I):
                errs.append(f"{where}: the URL contains an API key or token. Never invent keys: remove it and let the user add an HTTP credential.")
        if ntype in ("set", "if", "filter") and not is_ex:       # an untouched default (greeting / {{ $json.value }}) means the AI skipped the real config
            key = "values" if ntype == "set" else "conditions"
            if params.get(key) == next((f["default"] for f in d["fields"] if f["name"] == key), None):
                errs.append(f'{where}: configure "{key}" for this step (the default placeholder is not a real setting).')
        if ntype == "webhook":
            if is_ex:
                params["path"] = _slug(params.get("path")) or _slug(base.get("path")) or "hook-" + _rid(3)
            else:
                p = _slug(given.get("path"))
                params["path"] = f"{p}-{_rid(2)}" if p else "hook-" + _rid(3)      # unique, like the editor's own "hook-xxxxxx"
        if ntype == "schedule":
            try:
                if params.get("mode") == "cron":
                    parse_cron(str(params.get("cron") or ""))
                    _zone(params.get("timezone") or "UTC")
                else:
                    secs = float(params.get("every") or 0) * {"seconds": 1, "minutes": 60, "hours": 3600, "days": 86400}.get(params.get("unit") or "minutes", 60)
                    if secs < 5:
                        raise ValueError("the interval must be at least 5 seconds")
            except (ValueError, TypeError) as e:
                errs.append(f"{where}: invalid schedule ({e}).")
        for f in d["fields"]:
            if (ntype, f["name"]) in USER_FIELDS and params.get(f["name"]) == f.get("default") and f.get("default"):
                params[f["name"]] = ""                      # an untouched placeholder default is not a real value
            if f.get("required") and _visible(d, params, f) and (ntype, f["name"]) not in USER_FIELDS:
                v = params.get(f["name"])
                if v in (None, "") or (isinstance(v, str) and (not v.strip() or v.strip() == "https://")):
                    errs.append(f'{where}: required field "{f["name"]}" is empty.')
        out_nodes.append({"id": nid, "type": ntype, "name": name, "position": pos or {"x": 0, "y": 0}, "params": params, "credentialId": cred, "settings": settings})
    if errs:
        return None, errs
    names = {n["name"] for n in out_nodes}
    for n in out_nodes:
        _check_expressions(f'Node "{n["name"]}"', n["params"], names, errs)
    # edges
    out_edges, seen = [], set()
    for i, pe in enumerate(plan.get("edges") or []):
        if not isinstance(pe, dict):
            errs.append(f"edges[{i}] must be an object.")
            continue
        a, b = idmap.get(str(pe.get("from", pe.get("source")))), idmap.get(str(pe.get("to", pe.get("target"))))
        if not a or not b:
            errs.append(f"edges[{i}] points to a node id that is not in nodes: {pe.get('from', pe.get('source'))!r} -> {pe.get('to', pe.get('target'))!r}.")
            continue
        sd = N.NODES[next(n["type"] for n in out_nodes if n["id"] == a)]
        sp = pe.get("fromPort", pe.get("sourcePort", 0))
        if isinstance(sp, str) and sp in sd["outputs"]:
            sp = sd["outputs"].index(sp)
        try:
            sp, tp = int(sp), int(pe.get("toPort", pe.get("targetPort", 0)) or 0)
        except (TypeError, ValueError):
            errs.append(f"edges[{i}]: ports must be numbers.")
            continue
        key = (a, sp, b, tp)
        if key in seen:
            continue
        seen.add(key)
        out_edges.append({"id": "e" + _rid(3), "source": a, "sourcePort": sp, "target": b, "targetPort": tp})
    if errs:
        return None, errs
    # graph checks: the project's own validator + connection rules
    _, gerrs = engine_validate(out_nodes, out_edges)
    errs += gerrs
    triggers = [n for n in out_nodes if n["type"] in N.TRIGGERS]
    if not triggers:
        errs.append("The workflow needs a trigger node (manual, schedule or webhook) as its first node.")
    incoming = {e["target"] for e in out_edges}
    outgoing = {e["source"] for e in out_edges}
    for n in out_nodes:
        if n["type"] not in N.TRIGGERS and n["id"] not in incoming:
            errs.append(f'Node "{n["name"]}" is not connected: add an edge that points to it.')
        if n["type"] in N.TRIGGERS and len(out_nodes) > 1 and n["id"] not in outgoing:
            errs.append(f'Trigger "{n["name"]}" has no outgoing edge.')
    if len(out_nodes) < 2:
        errs.append("A workflow needs at least a trigger and one more node.")
    if errs:
        return None, errs
    # credentials: only ever from the user's saved credentials
    notes, needs = [], []
    by_type = {}
    for n in out_nodes:
        d = N.NODES[n["type"]]
        if not d.get("credential"):
            continue
        ok = [c for c in saved_creds if c["type"] in d["credential"]]
        if n["credentialId"] and any(c["id"] == n["credentialId"] for c in ok):
            continue
        n["credentialId"] = None
        if ok and d.get("cred_required"):
            pick = next((c for c in ok if c["id"] == prefer_cred), ok[0])
            n["credentialId"] = pick["id"]
            if len(ok) > 1:
                notes.append(S(lang, "note_cred", node=n["name"], cred=pick["name"]))
        elif d.get("cred_required"):
            by_type.setdefault(tuple(d["credential"]), []).append(n)
    for types, ns in by_type.items():
        needs.append({"kind": "credential", "types": list(types), "label": _credential_label(types), "nodeIds": [n["id"] for n in ns], "nodeNames": [n["name"] for n in ns],
                      "message": S(lang, "need_cred", label=_credential_label(types), nodes=", ".join(n["name"] for n in ns))})
    for n in out_nodes:
        for f in N.NODES[n["type"]]["fields"]:
            if (n["type"], f["name"]) in USER_FIELDS and not str(n["params"].get(f["name"], "")).strip():
                needs.append({"kind": "field", "nodeId": n["id"], "nodeName": n["name"], "field": f["name"], "label": f["label"],
                              "message": S(lang, "need_field", node=n["name"], field=f["label"])})
    if action == "edit":
        kept = {n["id"] for n in out_nodes}
        gone = [n.get("name") or n["type"] for n in cur_nodes if n["id"] not in kept]
        if gone:
            notes.append(S(lang, "note_removed", names=", ".join(gone)))
    if any(n["type"] in ("schedule", "webhook") for n in out_nodes):
        notes.append(S(lang, "note_active"))
    new_ids = None if action == "build" else {n["id"] for n in out_nodes if n["id"] not in existing}
    place(out_nodes, out_edges, new_ids)
    order = _topo(out_nodes, out_edges)
    cred_name = {c["id"]: c["name"] for c in saved_creds}
    summary = [{"id": n["id"], "name": n["name"], "cred": cred_name.get(n["credentialId"]), "type": n["type"], "label": N.NODES[n["type"]]["label"], "icon": N.NODES[n["type"]]["icon"], "group": N.NODES[n["type"]]["group"]}
               for n in sorted(out_nodes, key=lambda n: order.index(n["id"]))]
    return {"action": action, "reply": reply or S(lang, "empty_reply"), "name": str(plan.get("name") or "").strip()[:120] or None,
            "nodes": out_nodes, "edges": out_edges, "summary": summary, "needs": needs, "notes": notes, "questions": questions,
            "replace": action == "build" and bool(cur_nodes)}, []


def _topo(nodes, edges):
    indeg = {n["id"]: 0 for n in nodes}
    out = {n["id"]: [] for n in nodes}
    for e in edges:
        out[e["source"]].append(e["target"])
        indeg[e["target"]] += 1
    q = [i for i, d in indeg.items() if d == 0]
    order = []
    while q:
        c = q.pop(0)
        order.append(c)
        for t in out[c]:
            indeg[t] -= 1
            if indeg[t] == 0:
                q.append(t)
    return order


# ---------------------------------------------------------------------------------------------------------------- orchestration
REPAIR = ("Your JSON has problems. Fix ALL of them and return the COMPLETE corrected JSON object again (same schema, nothing else):\n- {errors}\n"
          "Remember: use only catalog node types, every non-trigger node needs an incoming edge, never invent credentials.")


def chat(message, history, cur_nodes, cur_edges, name, saved_creds, llm, prefer_cred=None):
    """Runs one Forge AI turn. `llm(messages) -> str` is injected. At most ONE repair round is made. Never raises for bad model output."""
    prev = [str(h.get("content", "")) for h in (history or []) if h.get("role") == "user"][-5:]
    lang = next((l for l in (detect_lang(x) for x in [message] + prev[::-1]) if l != "en"), "en")      # sticky: one Hinglish word in a recent message is enough
    messages = build_messages(message, history, cur_nodes, cur_edges, name)
    raw = llm(messages)
    errors = []
    for attempt in (0, 1):
        try:
            plan = parse_json(raw)
        except ValueError as e:
            errors = [str(e)]
        else:
            result, errors = process_plan(plan, cur_nodes, cur_edges, saved_creds, prefer_cred, lang, message)
            if not errors:
                result.update(lang=lang, repaired=attempt == 1)
                return result
        if attempt == 0:
            messages = messages + [{"role": "assistant", "content": (raw or "")[:6000]}, {"role": "user", "content": REPAIR.format(errors="\n- ".join(errors[:12]))}]
            raw = llm(messages)
    return {"action": "error", "lang": lang, "reply": S(lang, "fail"), "errors": errors[:6], "detail": S(lang, "fail_json") if errors and errors[0].startswith("The reply") else ""}
