"""Cron / interval math (pure Python, no database). Supports 5-field cron, 6-field cron with seconds,
macros (@daily, @hourly, …), ranges, lists, steps, month/day names and IANA time zones (DST-aware)."""
import math
from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
DAYS = "sun mon tue wed thu fri sat".split()
MACROS = {"@yearly": "0 0 1 1 *", "@annually": "0 0 1 1 *", "@monthly": "0 0 1 * *", "@weekly": "0 0 * * 0",
          "@daily": "0 0 * * *", "@midnight": "0 0 * * *", "@hourly": "0 * * * *"}


def _val(x, names):
    x = x.strip().lower()
    if names and x in names:
        return names.index(x) + (1 if names is MONTHS else 0)
    return int(x)


def _field(spec, lo, hi, names=None):
    vals = set()
    for part in spec.split(","):
        step = 1
        if "/" in part:
            part, s = part.split("/")
            step = int(s)
            if step < 1:
                raise ValueError("step must be >= 1")
        if part in ("*", ""):
            a, b = lo, hi
        elif "-" in part:
            a, b = (_val(x, names) for x in part.split("-"))
        else:
            a = _val(part, names)
            b = hi if step > 1 else a
        if a < lo or b > hi or a > b:
            raise ValueError(f"value out of range {lo}-{hi}")
        vals.update(range(a, b + 1, step))
    return vals


def parse_cron(expr):
    expr = MACROS.get(expr.strip().lower(), expr)
    parts = expr.split()
    if len(parts) == 5:
        parts = ["0"] + parts
    if len(parts) != 6:
        raise ValueError("Cron needs 5 fields (minute hour day month weekday) or 6 with a leading seconds field")
    sec, mi, ho, dom, mo, dow = parts
    dows = _field(dow, 0, 7, DAYS)
    if 7 in dows:
        dows.discard(7)
        dows.add(0)
    return {"sec": sorted(_field(sec, 0, 59)), "min": sorted(_field(mi, 0, 59)), "hour": sorted(_field(ho, 0, 23)),
            "dom": _field(dom, 1, 31), "mon": _field(mo, 1, 12, MONTHS), "dow": dows,
            "dom_star": dom.startswith("*"), "dow_star": dow.startswith("*")}


def _day_ok(c, d):
    dom, dow = d.day in c["dom"], ((d.weekday() + 1) % 7) in c["dow"]
    return (dom and dow) if (c["dom_star"] or c["dow_star"]) else (dom or dow)  # classic cron semantics


def _zone(tz):
    try:
        return ZoneInfo(tz or "UTC") if ZoneInfo else timezone.utc
    except Exception:
        raise ValueError(f"Unknown time zone '{tz}' (use names like Asia/Kolkata or UTC)")


def next_cron(expr, after, tz="UTC"):
    """Epoch seconds of the first match strictly after `after`."""
    c, zone = parse_cron(expr), _zone(tz)
    start = datetime.fromtimestamp(math.floor(after) + 1, zone)
    day = start.replace(hour=0, minute=0, second=0, microsecond=0)
    for _ in range(366 * 5):
        if day.month in c["mon"] and _day_ok(c, day):
            for h in c["hour"]:
                for m in c["min"]:
                    for s in c["sec"]:
                        cand = day.replace(hour=h, minute=m, second=s)
                        if cand >= start:
                            return cand.timestamp()
        day += timedelta(days=1)
    raise ValueError("This cron expression never fires")


UNITS = {"seconds": 1, "minutes": 60, "hours": 3600, "days": 86400}


def next_fire(params, after, anchor=None):
    if (params.get("mode") or "interval") == "cron":
        return next_cron(params.get("cron") or "", after, params.get("timezone") or "UTC")
    secs = float(params.get("every") or 0) * UNITS.get(params.get("unit") or "minutes", 60)
    if secs < 5:
        raise ValueError("The interval must be at least 5 seconds")
    nxt = (anchor + secs) if anchor else after + secs   # anchored: no drift when the scheduler is a little late
    return nxt if nxt > after else after + secs


def trigger_specs(wf):
    """Webhook / schedule triggers of a workflow (pure function; used on activation)."""
    from .nodes import NODES
    specs = []
    for n in wf.get("nodes", []):
        if (n.get("settings") or {}).get("disabled"):
            continue
        defaults = lambda t: {f["name"]: f.get("default") for f in NODES[t]["fields"]}
        if n.get("type") == "webhook":
            p = {**defaults("webhook"), **(n.get("params") or {})}
            specs.append({"node_id": n["id"], "kind": "webhook", "name": n.get("name"), "path": str(p.get("path") or "").strip().strip("/"),
                          "method": str(p.get("method") or "POST").upper(), "config": {"secret": p.get("secret") or "", "respond": p.get("respond") or "immediately"}})
        elif n.get("type") == "schedule":
            p = {**defaults("schedule"), **(n.get("params") or {})}
            specs.append({"node_id": n["id"], "kind": "schedule", "name": n.get("name"), "config": p, "sig": repr(sorted(p.items()))})
    return specs
