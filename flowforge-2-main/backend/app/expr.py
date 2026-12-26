"""Safe expression engine for {{ ... }} templates. No eval(): the expression is parsed with `ast`
and only whitelisted constructs are executed.

  {{ $json.name }}                     field of the current item
  {{ $node["HTTP Request"].json.id }}  output of an earlier node
  {{ $json.price * 2 }}                maths           {{ $json.a and $json.b }}  logic
  {{ $json.name | upper }}             filters         {{ $json.tags | join(", ") }}
  {{ $now }}  {{ $index }}  {{ $items | length }}
"""
import ast
import base64
import hashlib
import json
import re
import urllib.parse
import uuid
from datetime import datetime, timezone


class ExprError(Exception):
    pass


TEMPLATE = re.compile(r"\{\{(.*?)\}\}", re.S)
_STR_SPLIT = re.compile(r'("(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')')


def _s(v):
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def _date(v, fmt="%Y-%m-%d %H:%M:%S"):
    if isinstance(v, (int, float)):
        d = datetime.fromtimestamp(v, timezone.utc)
    else:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    return d.strftime(fmt)


FILTERS = {
    "upper": lambda v: _s(v).upper(), "lower": lambda v: _s(v).lower(),
    "title": lambda v: _s(v).title(), "trim": lambda v: _s(v).strip(),
    "length": lambda v: len(v) if v is not None else 0,
    "default": lambda v, d="": d if v in (None, "") else v,
    "json": lambda v, indent=None: json.dumps(v, ensure_ascii=False, indent=indent),
    "join": lambda v, sep=",": sep.join(_s(x) for x in (v or [])),
    "first": lambda v: (v or [None])[0], "last": lambda v: (v or [None])[-1],
    "urlencode": lambda v: urllib.parse.quote(_s(v), safe=""),
    "int": lambda v: int(float(v)), "float": float, "string": _s,
    "round": lambda v, n=0: round(float(v), int(n)),
    "replace": lambda v, a, b="": _s(v).replace(a, b),
    "split": lambda v, sep=",": _s(v).split(sep),
    "keys": lambda v: list(v.keys()), "values": lambda v: list(v.values()),
    "date": _date,
    "base64": lambda v: base64.b64encode(_s(v).encode()).decode(),
    "md5": lambda v: hashlib.md5(_s(v).encode()).hexdigest(),
    "sha256": lambda v: hashlib.sha256(_s(v).encode()).hexdigest(),
    "truncate": lambda v, n=100: _s(v)[: int(n)],
    "sum": lambda v: sum(float(x) for x in (v or [])),
}

FUNCS = {
    "len": len, "str": _s, "int": lambda v: int(float(v)), "float": float,
    "bool": bool, "round": round, "abs": abs, "min": min, "max": max,
    "sum": sum, "sorted": sorted, "list": list, "range": lambda *a: list(range(*a))[:10000],
    "now": lambda: datetime.now(timezone.utc).isoformat(),
    "uuid": lambda: str(uuid.uuid4()),
    "json_dumps": lambda v: json.dumps(v, ensure_ascii=False),
    "json_parse": json.loads,
}
STR_METHODS = {"lower", "upper", "strip", "lstrip", "rstrip", "split", "replace", "startswith",
               "endswith", "title", "capitalize", "find", "count", "zfill", "isdigit"}
DICT_METHODS = {"get", "keys", "values", "items"}
LIST_METHODS = {"count", "index"}
CONSTS = {"true": True, "false": False, "null": None, "None": None, "True": True, "False": False}


def _preprocess(src):
    out = []
    for i, part in enumerate(_STR_SPLIT.split(src.strip())):
        if i % 2 == 0:  # outside string literals
            part = re.sub(r"\$([A-Za-z_]\w*)", r"_\1", part)
            part = part.replace("===", "==").replace("!==", "!=").replace("&&", " and ").replace("||", " or ")
            part = re.sub(r"!(?!=)", " not ", part)
        out.append(part)
    return "".join(out)


class _Eval:
    def __init__(self, scope):
        self.scope = scope

    def ev(self, n):
        m = getattr(self, "v_" + type(n).__name__, None)
        if not m:
            raise ExprError(f"'{type(n).__name__}' is not allowed in expressions")
        return m(n)

    def v_Expression(self, n): return self.ev(n.body)
    def v_Constant(self, n): return n.value

    def v_Name(self, n):
        if n.id in CONSTS:
            return CONSTS[n.id]
        if n.id in self.scope:
            return self.scope[n.id]
        raise ExprError(f"Unknown name '{n.id.lstrip('_') if n.id.startswith('_') else n.id}'")

    def v_List(self, n): return [self.ev(e) for e in n.elts]
    def v_Tuple(self, n): return tuple(self.ev(e) for e in n.elts)
    def v_Dict(self, n): return {self.ev(k): self.ev(v) for k, v in zip(n.keys, n.values)}

    def v_JoinedStr(self, n):
        return "".join(_s(self.ev(v.value)) if isinstance(v, ast.FormattedValue) else v.value for v in n.values)

    def v_Attribute(self, n):
        obj = self.ev(n.value)
        if n.attr.startswith("_"):
            raise ExprError("Names starting with '_' are not allowed")
        if isinstance(obj, dict):
            return obj.get(n.attr)
        if obj is None:
            return None
        raise ExprError(f"Cannot read '.{n.attr}' on {type(obj).__name__}")

    def v_Subscript(self, n):
        obj = self.ev(n.value)
        if isinstance(n.slice, ast.Slice):
            sl = slice(*(self.ev(x) if x else None for x in (n.slice.lower, n.slice.upper, n.slice.step)))
            return obj[sl] if obj is not None else None
        key = self.ev(n.slice)
        if obj is None:
            return None
        try:
            return obj[key]
        except (KeyError, IndexError):
            return None
        except TypeError:
            raise ExprError(f"Cannot index {type(obj).__name__} with {key!r}")

    def v_UnaryOp(self, n):
        v = self.ev(n.operand)
        if isinstance(n.op, ast.Not): return not v
        if isinstance(n.op, ast.USub): return -v
        if isinstance(n.op, ast.UAdd): return +v
        raise ExprError("Operator not allowed")

    def v_BoolOp(self, n):
        if isinstance(n.op, ast.And):
            r = True
            for x in n.values:
                r = self.ev(x)
                if not r: return r
            return r
        r = False
        for x in n.values:
            r = self.ev(x)
            if r: return r
        return r

    def v_IfExp(self, n): return self.ev(n.body) if self.ev(n.test) else self.ev(n.orelse)

    def v_Compare(self, n):
        left = self.ev(n.left)
        for op, c in zip(n.ops, n.comparators):
            right = self.ev(c)
            try:
                ok = {ast.Eq: lambda: left == right, ast.NotEq: lambda: left != right,
                      ast.Lt: lambda: left < right, ast.LtE: lambda: left <= right,
                      ast.Gt: lambda: left > right, ast.GtE: lambda: left >= right,
                      ast.In: lambda: left in right, ast.NotIn: lambda: left not in right,
                      ast.Is: lambda: left is right, ast.IsNot: lambda: left is not right}[type(op)]()
            except TypeError:
                raise ExprError(f"Cannot compare {type(left).__name__} and {type(right).__name__}")
            if not ok: return False
            left = right
        return True

    def v_BinOp(self, n):
        if isinstance(n.op, ast.BitOr):  # filter:  value | name  or  value | name(arg)
            left = self.ev(n.left)
            r = n.right
            name, args = (r.id, []) if isinstance(r, ast.Name) else (
                (r.func.id, [self.ev(a) for a in r.args]) if isinstance(r, ast.Call) and isinstance(r.func, ast.Name) else (None, None))
            if name is None:
                raise ExprError("Right side of | must be a filter name")
            if name not in FILTERS:
                raise ExprError(f"Unknown filter '{name}'. Available: {', '.join(sorted(FILTERS))}")
            try:
                return FILTERS[name](left, *args)
            except ExprError:
                raise
            except Exception as e:
                raise ExprError(f"Filter '{name}' failed: {e}")
        a, b = self.ev(n.left), self.ev(n.right)
        try:
            if isinstance(n.op, ast.Add): return a + b
            if isinstance(n.op, ast.Sub): return a - b
            if isinstance(n.op, ast.Mult):
                if isinstance(a, (str, list)) and isinstance(b, int) and len(a) * b > 100_000:
                    raise ExprError("Result too large")
                return a * b
            if isinstance(n.op, ast.Div): return a / b
            if isinstance(n.op, ast.FloorDiv): return a // b
            if isinstance(n.op, ast.Mod): return a % b
            if isinstance(n.op, ast.Pow):
                if abs(b) > 100 or abs(a) > 1e6: raise ExprError("Exponent too large")
                return a ** b
        except ZeroDivisionError:
            raise ExprError("Division by zero")
        except TypeError:
            raise ExprError(f"Cannot apply operator to {type(a).__name__} and {type(b).__name__}")
        raise ExprError("Operator not allowed")

    def v_Call(self, n):
        args = [self.ev(a) for a in n.args]
        if n.keywords:
            raise ExprError("Keyword arguments are not supported")
        f = n.func
        if isinstance(f, ast.Name):
            if f.id not in FUNCS:
                raise ExprError(f"Unknown function '{f.id}'")
            return FUNCS[f.id](*args)
        if isinstance(f, ast.Attribute):
            obj, name = self.ev(f.value), f.attr
            allowed = (STR_METHODS if isinstance(obj, str) else DICT_METHODS if isinstance(obj, dict)
                       else LIST_METHODS if isinstance(obj, list) else ())
            if name in allowed:
                return getattr(obj, name)(*args)
            raise ExprError(f"Method '{name}' is not available on {type(obj).__name__}")
        raise ExprError("Unsupported call")


def evaluate(src, scope):
    if len(src) > 4000:
        raise ExprError("Expression too long")
    code = _preprocess(src).strip()
    try:
        tree = ast.parse(code, mode="eval")
    except SyntaxError as e:
        raise ExprError(f"Syntax error in {{{{ {src.strip()} }}}} ({e.msg}). Use Python-style syntax: and / or / not")
    try:
        return _Eval(scope).ev(tree)
    except ExprError as e:
        raise ExprError(f"{{{{ {src.strip()} }}}} → {e}")
    except RecursionError:
        raise ExprError("Expression too deep")
    except Exception as e:
        raise ExprError(f"{{{{ {src.strip()} }}}} → {e}")


def resolve(value, scope):
    """Resolve templates in strings (recursively through dicts/lists). A lone {{ expr }} keeps its type."""
    if isinstance(value, str):
        if "{{" not in value:
            return value
        ms = list(TEMPLATE.finditer(value))
        if len(ms) == 1 and ms[0].span() == (0, len(value)):
            return evaluate(ms[0].group(1), scope)
        return TEMPLATE.sub(lambda m: _s(evaluate(m.group(1), scope)), value)
    if isinstance(value, dict):
        return {k: resolve(v, scope) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve(v, scope) for v in value]
    return value
