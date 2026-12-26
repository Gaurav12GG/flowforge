"""Google nodes (Gmail, Sheets, Calendar, Drive). They use the 'Google (OAuth2)' credential; the worker refreshes
the access token before the node runs, so these functions only ever see a valid ctx.cred['accessToken']."""
import base64
import html as _html
import re
import time
import urllib.parse
from datetime import datetime, timezone
from email.message import EmailMessage

from .expr import _s
from .nodes import F, NodeError, api_json, node


def _call(ctx, method, url, payload=None):
    return api_json(method, url, payload, {"Authorization": "Bearer " + ctx.cred["accessToken"]}, 60)


def _op(*names):
    return {"field": "operation", "in": list(names)}


# ---------------------------------------------------------------------------- Gmail
def _b64d(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)).decode("utf-8", "replace")


def _body_text(part):
    mime, data = part.get("mimeType", ""), (part.get("body") or {}).get("data")
    if mime == "text/plain" and data:
        return _b64d(data)
    for sub in part.get("parts") or []:
        t = _body_text(sub)
        if t:
            return t
    if mime == "text/html" and data:
        return _html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(script|style).*?</\1>", "", _b64d(data))))
    return ""


def parse_gmail(msg, with_body=True):
    h = {x["name"].lower(): x["value"] for x in (msg.get("payload") or {}).get("headers", [])}
    out = {"id": msg.get("id"), "threadId": msg.get("threadId"), "subject": h.get("subject", ""), "from": h.get("from", ""),
           "to": h.get("to", ""), "date": h.get("date", ""), "snippet": msg.get("snippet", ""), "labels": msg.get("labelIds", [])}
    if with_body:
        out["text"] = re.sub(r"\n{3,}", "\n\n", _body_text(msg.get("payload") or {}).strip())[:50000]
    return out


GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"


@node("gmail", "Gmail", "app", "📧", "Send, search and read Gmail with OAuth2 (no app password needed).", [
    F("operation", "Operation", "select", "send", options=[("send", "Send an email"), ("search", "Search / list emails"), ("get", "Get an email by ID"), ("mark_read", "Mark as read")]),
    F("to", "To", "string", "{{ $json.email }}", showIf=_op("send")),
    F("cc", "Cc", "string", "", showIf=_op("send")),
    F("subject", "Subject", "string", "", showIf=_op("send")),
    F("body", "Body", "text", "", showIf=_op("send")),
    F("html", "Body is HTML", "bool", False, showIf=_op("send")),
    F("threadId", "Reply in thread (optional thread ID)", "string", "", showIf=_op("send")),
    F("query", "Search query", "string", "is:unread in:inbox", showIf=_op("search"), help="Same syntax as the Gmail search box, e.g. from:boss@x.com newer_than:1d"),
    F("limit", "Max emails", "number", 10, showIf=_op("search")),
    F("withBody", "Include body text", "bool", True, showIf=_op("search", "get")),
    F("messageId", "Message ID", "string", "{{ $json.id }}", showIf=_op("get", "mark_read")),
], credential=("google_oauth2",))
def n_gmail(ctx):
    op, out = ctx.raw("operation") or "send", []
    for i, it in enumerate(ctx.items):
        if op == "send":
            m = EmailMessage()
            try:
                m["To"] = _s(ctx.p("to", i))
                if ctx.p("cc", i):
                    m["Cc"] = _s(ctx.p("cc", i))
                m["Subject"] = _s(ctx.p("subject", i))
            except ValueError as e:
                raise NodeError(f"Invalid email header: {e}")
            body = _s(ctx.p("body", i))
            if ctx.raw("html"):
                m.set_content("This message needs an HTML viewer.")
                m.add_alternative(body, subtype="html")
            else:
                m.set_content(body)
            payload = {"raw": base64.urlsafe_b64encode(m.as_bytes()).decode()}
            if ctx.p("threadId", i):
                payload["threadId"] = _s(ctx.p("threadId", i))
            r = _call(ctx, "POST", GMAIL + "/messages/send", payload)
            out.append({**it, "sent": True, "id": r.get("id"), "threadId": r.get("threadId")})
        elif op == "search":
            q = urllib.parse.urlencode({"q": _s(ctx.p("query", i)), "maxResults": max(1, min(int(ctx.raw("limit") or 10), 50))})
            for ref in _call(ctx, "GET", f"{GMAIL}/messages?{q}").get("messages", []):
                msg = _call(ctx, "GET", f"{GMAIL}/messages/{ref['id']}?format=full")
                out.append(parse_gmail(msg, bool(ctx.raw("withBody"))))
        elif op == "get":
            mid = urllib.parse.quote(_s(ctx.p("messageId", i)), safe="")
            out.append(parse_gmail(_call(ctx, "GET", f"{GMAIL}/messages/{mid}?format=full"), bool(ctx.raw("withBody"))))
        elif op == "mark_read":
            mid = urllib.parse.quote(_s(ctx.p("messageId", i)), safe="")
            _call(ctx, "POST", f"{GMAIL}/messages/{mid}/modify", {"removeLabelIds": ["UNREAD"]})
            out.append({**it, "markedRead": True})
        else:
            raise NodeError(f"Unknown operation '{op}'")
        ctx.check_cancel()
    return [out]


# ---------------------------------------------------------------------------- Sheets
SHEETS = "https://sheets.googleapis.com/v4/spreadsheets"


def _sheet_of(rng):
    return rng.split("!")[0] if "!" in rng else "Sheet1"


@node("google_sheets", "Google Sheets", "app", "📊", "Read rows from, or append rows to, a spreadsheet.", [
    F("operation", "Operation", "select", "read", options=[("read", "Read rows"), ("append", "Append rows")]),
    F("spreadsheetId", "Spreadsheet ID", "string", "", required=True, help="The long id in the sheet's URL: docs.google.com/spreadsheets/d/<ID>/edit"),
    F("range", "Range / sheet", "string", "Sheet1", help="Sheet name or A1 range, e.g. Sheet1 or Sheet1!A1:F200"),
    F("header", "First row contains column names", "bool", True, showIf=_op("read")),
], credential=("google_oauth2",))
def n_sheets(ctx):
    sid = urllib.parse.quote(_s(ctx.p("spreadsheetId", 0)).strip(), safe="")
    rng = _s(ctx.p("range", 0)).strip() or "Sheet1"
    if ctx.raw("operation") == "append":
        sheet = _sheet_of(rng)
        head = (_call(ctx, "GET", f"{SHEETS}/{sid}/values/{urllib.parse.quote(sheet + '!1:1', safe='')}").get("values") or [[]])[0]
        rows = []
        if not head and ctx.items:  # empty sheet: create the header from the first item
            head = list(ctx.items[0].keys())
            rows.append(head)
        for it in ctx.items:
            rows.append([_s(it.get(c)) if not isinstance(it.get(c), (int, float)) else it.get(c) for c in head])
        url = f"{SHEETS}/{sid}/values/{urllib.parse.quote(sheet, safe='')}:append?valueInputOption=USER_ENTERED&insertDataOption=INSERT_ROWS"
        r = _call(ctx, "POST", url, {"values": rows})
        return [[{"appendedRows": len(rows), "range": (r.get("updates") or {}).get("updatedRange")}]]
    vals = _call(ctx, "GET", f"{SHEETS}/{sid}/values/{urllib.parse.quote(rng, safe='')}").get("values") or []
    if ctx.raw("header") is not False and vals:
        head = [str(c) for c in vals[0]]
        return [[{c: (row[k] if k < len(row) else "") for k, c in enumerate(head)} for row in vals[1:]]]
    return [[{"row": row} for row in vals]]


# ---------------------------------------------------------------------------- Calendar
CAL = "https://www.googleapis.com/calendar/v3/calendars"


@node("google_calendar", "Google Calendar", "app", "📅", "List upcoming events or create a new one.", [
    F("operation", "Operation", "select", "list", options=[("list", "List upcoming events"), ("create", "Create an event")]),
    F("calendarId", "Calendar ID", "string", "primary"),
    F("limit", "Max events", "number", 10, showIf=_op("list")),
    F("timeMin", "From (ISO date-time, empty = now)", "string", "", showIf=_op("list")),
    F("summary", "Title", "string", "", showIf=_op("create")),
    F("description", "Description", "text", "", showIf=_op("create")),
    F("start", "Start (ISO, e.g. 2026-12-24T10:00:00)", "string", "", showIf=_op("create")),
    F("end", "End (ISO)", "string", "", showIf=_op("create")),
    F("timeZone", "Time zone", "string", "Asia/Kolkata", showIf=_op("create")),
    F("attendees", "Attendee emails (comma separated)", "string", "", showIf=_op("create")),
], credential=("google_oauth2",))
def n_calendar(ctx):
    cal = urllib.parse.quote(_s(ctx.p("calendarId", 0)) or "primary", safe="")
    if ctx.raw("operation") == "create":
        out = []
        for i, it in enumerate(ctx.items):
            tz = _s(ctx.p("timeZone", i)) or "UTC"
            ev = {"summary": _s(ctx.p("summary", i)), "description": _s(ctx.p("description", i)),
                  "start": {"dateTime": _s(ctx.p("start", i)), "timeZone": tz}, "end": {"dateTime": _s(ctx.p("end", i)), "timeZone": tz}}
            mails = [x.strip() for x in _s(ctx.p("attendees", i)).split(",") if x.strip()]
            if mails:
                ev["attendees"] = [{"email": x} for x in mails]
            if not ev["start"]["dateTime"] or not ev["end"]["dateTime"]:
                raise NodeError("Start and end are required")
            r = _call(ctx, "POST", f"{CAL}/{cal}/events", ev)
            out.append({**it, "eventId": r.get("id"), "htmlLink": r.get("htmlLink")})
        return [out]
    tmin = _s(ctx.p("timeMin", 0)) or datetime.now(timezone.utc).isoformat()
    q = urllib.parse.urlencode({"timeMin": tmin, "maxResults": max(1, min(int(ctx.raw("limit") or 10), 100)), "singleEvents": "true", "orderBy": "startTime"})
    items = _call(ctx, "GET", f"{CAL}/{cal}/events?{q}").get("items", [])
    return [[{"id": e.get("id"), "summary": e.get("summary", ""), "start": (e.get("start") or {}).get("dateTime") or (e.get("start") or {}).get("date"),
              "end": (e.get("end") or {}).get("dateTime") or (e.get("end") or {}).get("date"), "location": e.get("location", ""),
              "attendees": [a.get("email") for a in e.get("attendees", [])], "htmlLink": e.get("htmlLink")} for e in items]]


# ---------------------------------------------------------------------------- Drive
@node("google_drive", "Google Drive", "app", "📁", "List files (read-only).", [
    F("query", "Search (Drive query syntax)", "string", "trashed = false", help="Examples: name contains 'invoice'  ·  mimeType = 'application/pdf'"),
    F("limit", "Max files", "number", 20),
], credential=("google_oauth2",))
def n_drive(ctx):
    q = urllib.parse.urlencode({"q": _s(ctx.p("query", 0)), "pageSize": max(1, min(int(ctx.raw("limit") or 20), 100)),
                                "fields": "files(id,name,mimeType,modifiedTime,size,webViewLink)", "orderBy": "modifiedTime desc"})
    return [_call(ctx, "GET", "https://www.googleapis.com/drive/v3/files?" + q).get("files", [])]
