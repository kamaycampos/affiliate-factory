"""GitHub Actions expressions (${{ ... }}), the part the kit's workflows use.

Supports: contexts (secrets.X, vars.X, inputs.X, github.X, matrix.X, env.X,
needs.J.outputs.X, needs.J.result, steps.S.outputs.X, github.event.inputs.X),
string / number / true / false / null literals, ! && || == != < <= > >=, ( ),
and the functions fromJSON, toJSON, contains, startsWith, endsWith, format, join,
success, failure, always, cancelled.

Semantics follow GitHub: `a || b` gives the first truthy value, `a && b` the last
value when all are truthy; '' 0 null false are falsy; == between strings ignores
case; a missing property is null.
"""
import json
import re

_TOK = re.compile(r"""\s*(?:
    (?P<str>'(?:[^']|'')*')
  | (?P<num>-?\d+(?:\.\d+)?)
  | (?P<op>&&|\|\||==|!=|<=|>=|<|>|!|\(|\)|,|\[|\]|\.|\*)
  | (?P<id>[A-Za-z_][A-Za-z0-9_-]*)
)""", re.X)


def _tokens(s):
    out, i = [], 0
    while i < len(s):
        if s[i:].strip() == "":
            break
        m = _TOK.match(s, i)
        if not m:
            raise ValueError(f"cannot read expression at: {s[i:]!r}")
        i = m.end()
        for k in ("str", "num", "op", "id"):
            if m.group(k) is not None:
                out.append((k, m.group(k)))
                break
    return out


def truthy(v):
    return v not in (None, False, "", 0) and not (isinstance(v, float) and v != v)


def _num(v):
    if v is None:
        return 0
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        return v
    try:
        return float(v) if str(v).strip() else 0
    except ValueError:
        return float("nan")


def _eq(a, b):
    if isinstance(a, str) and isinstance(b, str):
        return a.lower() == b.lower()
    if type(a) == type(b):
        return a == b
    return _num(a) == _num(b)


def to_str(v):
    if v is None:
        return ""
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, (dict, list)):
        return json.dumps(v)
    return str(v)


class _P:
    def __init__(self, toks, ctx, status):
        self.t, self.i, self.ctx, self.status = toks, 0, ctx, status

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else (None, None)

    def take(self, val=None):
        tok = self.peek()
        if val is not None and tok[1] != val:
            raise ValueError(f"expected {val!r}, got {tok[1]!r}")
        self.i += 1
        return tok

    def parse(self):
        v = self.or_()
        if self.i != len(self.t):
            raise ValueError(f"unexpected {self.peek()[1]!r}")
        return v

    def or_(self):
        v = self.and_()
        while self.peek()[1] == "||":
            self.take()
            r = self.and_()
            v = v if truthy(v) else r
        return v

    def and_(self):
        v = self.cmp()
        while self.peek()[1] == "&&":
            self.take()
            r = self.cmp()
            v = r if truthy(v) else v
        return v

    def cmp(self):
        v = self.unary()
        while self.peek()[1] in ("==", "!=", "<", "<=", ">", ">="):
            op = self.take()[1]
            r = self.unary()
            if op == "==":
                v = _eq(v, r)
            elif op == "!=":
                v = not _eq(v, r)
            else:
                a, b = (v.lower(), r.lower()) if isinstance(v, str) and isinstance(r, str) else (_num(v), _num(r))
                v = {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]
        return v

    def unary(self):
        if self.peek()[1] == "!":
            self.take()
            return not truthy(self.unary())
        return self.postfix()

    def postfix(self):
        v = self.primary()
        while self.peek()[1] in (".", "["):
            if self.take()[1] == ".":
                k = self.take()[1]
                v = v.get(k) if isinstance(v, dict) else None
            else:
                k = self.or_()
                self.take("]")
                if isinstance(v, dict):
                    v = v.get(k)
                elif isinstance(v, list) and isinstance(k, (int, float)) and 0 <= int(k) < len(v):
                    v = v[int(k)]
                else:
                    v = None
        return v

    def primary(self):
        kind, val = self.take()
        if kind == "str":
            return val[1:-1].replace("''", "'")
        if kind == "num":
            return float(val) if "." in val else int(val)
        if val == "(":
            v = self.or_()
            self.take(")")
            return v
        if kind == "id":
            low = val.lower()
            if low == "true":
                return True
            if low == "false":
                return False
            if low == "null":
                return None
            if self.peek()[1] == "(":
                self.take()
                args = []
                while self.peek()[1] != ")":
                    args.append(self.or_())
                    if self.peek()[1] == ",":
                        self.take()
                self.take(")")
                return self.call(low, args)
            return self.ctx.get(val)
        raise ValueError(f"unexpected {val!r}")

    def call(self, name, a):
        if name == "fromjson":
            return json.loads(a[0]) if isinstance(a[0], str) and a[0].strip() else a[0]
        if name == "tojson":
            return json.dumps(a[0], indent=2)
        if name == "contains":
            h, n = a
            if isinstance(h, list):
                return any(_eq(x, n) for x in h)
            return to_str(n).lower() in to_str(h).lower()
        if name == "startswith":
            return to_str(a[0]).lower().startswith(to_str(a[1]).lower())
        if name == "endswith":
            return to_str(a[0]).lower().endswith(to_str(a[1]).lower())
        if name == "format":
            s = to_str(a[0])
            for n, x in enumerate(a[1:]):
                s = s.replace("{%d}" % n, to_str(x))
            return s
        if name == "join":
            sep = to_str(a[1]) if len(a) > 1 else ","
            return sep.join(to_str(x) for x in a[0]) if isinstance(a[0], list) else to_str(a[0])
        if name == "success":
            return self.status == "success"
        if name == "failure":
            return self.status == "failure"
        if name == "always":
            return True
        if name == "cancelled":
            return self.status == "cancelled"
        if name == "hashfiles":
            return ""
        raise ValueError(f"unknown function {name}")


def evaluate(expr, ctx, status="success"):
    return _P(_tokens(expr), ctx, status).parse()


_INTERP = re.compile(r"\$\{\{(.*?)\}\}", re.S)


def interpolate(text, ctx, status="success"):
    """Replace every ${{ ... }} in a string. A string that is ONE expression keeps its type."""
    if not isinstance(text, str):
        return text
    m = _INTERP.fullmatch(text.strip())
    if m and text.strip() == text:
        return evaluate(m.group(1), ctx, status)
    return _INTERP.sub(lambda m: to_str(evaluate(m.group(1), ctx, status)), text)


def condition(cond, ctx, status="success"):
    """A job/step `if:`. No status function in it means success() && (cond)."""
    if cond is None:
        return status == "success"
    if isinstance(cond, bool):
        return cond and status == "success"
    c = str(cond).strip()
    m = _INTERP.fullmatch(c)
    if m:
        c = m.group(1).strip()
    if not re.search(r"\b(success|failure|always|cancelled)\s*\(", c):
        if status != "success":
            return False
    return truthy(evaluate(c, ctx, status))
