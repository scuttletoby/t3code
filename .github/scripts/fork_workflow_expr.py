"""Fork only: GitHub Actions expressions evaluated as GitHub does, for the fork workflow tests
(fork-contracts.test.py, fork-owned-paths.test.py). Not run by any workflow."""

import json
import re


def gh_eval(text, ctx, raw=False):
    """A GitHub Actions expression, as GitHub evaluates it, for the few forms fork workflows use:
    literals, contexts (a missing property is null), !, ==, != (strings ignore case; operands of two
    different types are both turned into numbers first, so 5 == '5'), &&, || (each
    gives one of its operands), parentheses, format(), startsWith(), endsWith(), contains(), fromJSON(), the object
    filter `.*` (needs.*.result) and the status functions success(), failure(), cancelled() and always()
    (ctx["status"]). Anything else raises ValueError. True or false, or with
    raw the value itself (what a ${{ }} inside a string puts there)."""
    tokens = re.findall(r"'(?:[^']|'')*'|[A-Za-z_][\w.*-]*|\d+|==|!=|&&|\|\||[!(),]|\S", text)
    pos = 0

    def truthy(v):
        return v not in (None, False, 0, "")

    def kind(v):
        return ("null" if v is None else "boolean" if isinstance(v, bool) else
                "number" if isinstance(v, (int, float)) else "string" if isinstance(v, str) else "object")

    def number(v):
        """GitHub's number coercion (the runner's ExpressionUtility.ParseNumber, .NET): null 0, a boolean 0 or 1, a
        string trimmed: blank 0; a decimal with an optional sign, point and exponent; a lowercase 0x hex or 0o octal
        integer within 32 bits (as a signed 32-bit int); Infinity or -Infinity; anything else NaN (so 1_000, 0b1,
        0X1, inf and nan are NaN, though Python's float() or int(v, 0) would take some of them)."""
        if kind(v) in ("null", "boolean", "number"):
            return float(v or 0)
        if kind(v) != "string":
            return float("nan")
        t = v.strip()
        if not t:
            return 0.0
        if re.fullmatch(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?", t):
            return float(t)
        m = re.fullmatch(r"0x([0-9a-fA-F]+)|0o([0-7]+)", t)
        if m:
            n = int(m.group(1), 16) if m.group(1) is not None else int(m.group(2), 8)
            return float("nan") if n >= 2 ** 32 else float(n - 2 ** 32 if n >= 2 ** 31 else n)
        return {"Infinity": float("inf"), "-Infinity": float("-inf")}.get(t, float("nan"))

    def equal(a, b):
        if kind(a) != kind(b):
            return number(a) == number(b)
        if kind(a) == "string":
            return a.lower() == b.lower()
        return a == b

    def peek():
        return tokens[pos] if pos < len(tokens) else None

    def take(expected=None):
        nonlocal pos
        if pos >= len(tokens) or (expected and tokens[pos] != expected):
            raise ValueError(f"expected {expected or 'more'} in {text!r}")
        pos += 1
        return tokens[pos - 1]

    def primary():
        tok = take()
        if tok == "(":
            v = disjunction()
            take(")")
            return v
        if tok == "!":
            return not truthy(primary())
        if tok.startswith("'"):
            return tok[1:-1].replace("''", "'")
        if tok.isdigit():
            return int(tok)
        if tok in ("true", "false", "null"):
            return {"true": True, "false": False, "null": None}[tok]
        if not re.fullmatch(r"[A-Za-z_][\w.*-]*", tok):
            raise ValueError(f"cannot read {tok!r} in {text!r}")
        if peek() == "(":
            take("(")
            args = []
            while peek() != ")":
                args.append(disjunction())
                if peek() == ",":
                    take(",")
            take(")")
            if tok == "format":
                return re.sub(r"\{(\d+)\}", lambda m: str(args[int(m.group(1)) + 1]), str(args[0]))
            if tok == "startsWith":
                return str(args[0]).lower().startswith(str(args[1]).lower())
            if tok == "endsWith":
                return str(args[0]).lower().endswith(str(args[1]).lower())
            if tok == "fromJSON":
                return json.loads(str(args[0]))
            if tok == "contains":  # an array: an item equal to it (strings ignore case); else a substring
                a, b = args
                if isinstance(a, list):
                    return any((x.lower() if isinstance(x, str) else x) == (b.lower() if isinstance(b, str) else b)
                               for x in a)
                return str(b).lower() in str(a).lower()
            # A job's status functions: ctx["status"] is "success" (the default), "failure" or "cancelled".
            if tok in ("success", "failure", "cancelled", "always") and not args:
                status = ctx.get("status", "success")
                return tok == "always" or status == tok
            raise ValueError(f"function {tok} is not known here")
        value, spread = ctx, False
        for part in tok.split("."):
            if part == "*":  # the object filter: the values, as an array
                value = list(value.values()) if isinstance(value, dict) else []
                spread = True
            elif spread:
                value = [v.get(part) for v in value if isinstance(v, dict)]
            else:
                value = value.get(part) if isinstance(value, dict) else None
        return value

    def comparison():
        left = primary()
        while peek() in ("==", "!="):
            op = take()
            right = primary()
            left = equal(left, right) if op == "==" else not equal(left, right)
        return left

    def conjunction():
        left = comparison()
        while peek() == "&&":
            take()
            right = comparison()
            left = right if truthy(left) else left
        return left

    def disjunction():
        left = conjunction()
        while peek() == "||":
            take()
            right = conjunction()
            left = left if truthy(left) else right
        return left

    value = disjunction()
    if pos != len(tokens):
        raise ValueError(f"cannot read the end of {text!r}")
    return value if raw else truthy(value)
