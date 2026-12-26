"""Forge AI endpoint: POST /api/forge-ai/chat. Uses the user's OWN saved AI credential (OpenAI-compatible or Anthropic); no key lives in code."""
import os

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from .. import db, forge_ai, nodes as N, security
from .deps import current_user, err

router = APIRouter(prefix="/api/forge-ai")
LIMIT = security.RateLimiter(30, 300)       # 30 chat turns per 5 minutes per user
AI_TYPES = ("openai", "anthropic")


class ChatIn(BaseModel):
    message: str
    history: list[dict] = []
    nodes: list[dict] = []
    edges: list[dict] = []
    name: str = ""
    credentialId: str | None = None
    model: str | None = None


def make_llm(ctype, cred, model):
    """Returns llm(messages) -> str for the chosen credential. Same endpoints and headers the AI Chat / Claude nodes use."""
    def call(messages):
        if ctype == "anthropic":
            payload = {"model": model, "max_tokens": 3000, "temperature": 0.2, "system": messages[0]["content"], "messages": messages[1:]}
            js = N.api_json("POST", "https://api.anthropic.com/v1/messages", payload, {"x-api-key": cred["apiKey"], "anthropic-version": "2023-06-01"}, 120)
            return "".join(b.get("text", "") for b in js.get("content", []) if b.get("type") == "text")
        headers = {"Authorization": "Bearer " + cred["apiKey"]} if cred.get("apiKey") else {}
        url = N.openai_base(cred) + "/chat/completions"
        payload = {"model": model, "messages": messages, "temperature": 0.2, "max_tokens": 3000, "response_format": {"type": "json_object"}}
        try:
            js = N.api_json("POST", url, payload, headers, 120)
        except N.NodeError as e:        # some OpenAI-compatible servers reject response_format: retry plain (the prompt already demands JSON)
            if "HTTP 400" not in str(e):
                raise
            payload.pop("response_format")
            js = N.api_json("POST", url, payload, headers, 120)
        try:
            return js["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError):
            raise N.NodeError("Unexpected reply from the AI API")
    return call


def _clean_graph(nodes, edges):
    ns = [{"id": str(n["id"]), "type": str(n["type"]), "name": str(n.get("name") or ""), "position": n.get("position") or {"x": 0, "y": 0}, "params": n.get("params") or {},
           "credentialId": n.get("credentialId") or None, "settings": n.get("settings") or {}} for n in nodes[:150] if isinstance(n, dict) and n.get("id") and n.get("type")]
    es = [{"id": str(e.get("id") or ""), "source": e.get("source"), "sourcePort": int(e.get("sourcePort") or 0), "target": e.get("target"), "targetPort": int(e.get("targetPort") or 0)}
          for e in edges[:600] if isinstance(e, dict)]
    return ns, es


def _fill_models(res, datas, pick_id, model):
    """A provider without a default model (a "custom" OpenAI-compatible server) would make a new AI Chat node fail with "Enter a model name".
    Give such nodes the model the user already picked for Forge AI. Providers with a default keep model empty (= provider default)."""
    for n in res.get("nodes") or []:
        if n["type"] == "ai_chat" and not str(n["params"].get("model") or "").strip() and n.get("credentialId") == pick_id:
            if not N.PROVIDERS.get(datas.get(pick_id, {}).get("provider", "openai"), ("", ""))[1]:
                n["params"]["model"] = model


@router.post("/chat")
def chat(b: ChatIn, user=Depends(current_user)):
    msg = b.message.strip()
    if not msg:
        raise err(400, "Write a message first")
    if len(msg) > 4000:
        raise err(400, "Message is too long (max 4000 characters)")
    if not LIMIT.allow("forge:" + user["id"]):
        raise err(429, "Too many requests. Wait a few minutes and try again.")
    rows = db.q("SELECT id, name, type, data FROM credentials WHERE user_id=%s ORDER BY created", (user["id"],))
    saved, datas = [], {}
    for r in rows:
        try:
            datas[r["id"]] = security.decrypt(r["data"])
        except ValueError:
            continue                                   # unreadable (secret changed): never offered to the AI or to nodes
        saved.append({"id": r["id"], "name": r["name"], "type": r["type"]})
    lang = forge_ai.detect_lang(msg)
    ai = [c for c in saved if c["type"] in AI_TYPES]
    if b.credentialId:
        ai = [c for c in ai if c["id"] == b.credentialId] or ai
    if not ai:
        return {"action": "need_ai_credential", "lang": lang, "reply": {"en": "I need an AI credential (Groq, OpenAI, Gemini, Anthropic...) to think. Add one and I will continue.",
                "hinglish": "Sochne ke liye mujhe ek AI credential chahiye (Groq, OpenAI, Gemini, Anthropic...). Add kar do, phir main aage badhta hu.",
                "hindi": "सोचने के लिए मुझे एक AI credential चाहिए (Groq, OpenAI, Gemini, Anthropic...). जोड़ दो, फिर मैं आगे बढ़ता हूँ."}[lang]}
    pick = ai[0]
    cred = datas[pick["id"]]
    model = (b.model or os.environ.get("FORGE_AI_MODEL") or "").strip()
    if not model:
        model = "claude-sonnet-5-5" if pick["type"] == "anthropic" else N.PROVIDERS.get(cred.get("provider", "openai"), ("", ""))[1]
    if not model:
        return {"action": "error", "lang": lang, "reply": "This AI credential has no default model. Open Forge AI settings (gear icon) and choose a model.", "errors": []}
    nodes, edges = _clean_graph(b.nodes, b.edges)
    history = [{"role": "user" if h.get("role") == "user" else "assistant", "content": str(h.get("content", ""))[:1500]} for h in b.history[-10:] if isinstance(h, dict)]
    try:
        res = forge_ai.chat(msg, history, nodes, edges, b.name, saved, make_llm(pick["type"], cred, model), prefer_cred=pick["id"] if pick["type"] == "openai" else None)
    except N.NodeError as e:
        text = str(e)
        hint = " (rate limit or request too large: wait a bit or pick another model in the settings)" if ("HTTP 429" in text or "HTTP 413" in text) else ""
        return {"action": "error", "lang": lang, "reply": "The AI provider returned an error: " + text[:300] + hint, "errors": []}
    _fill_models(res, datas, pick["id"], model)
    res.update(model=model, credentialId=pick["id"])
    return res
