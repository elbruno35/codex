"""Évaluateur restreint d'expressions eval Splunk (calculated fields EVAL-, INGEST_EVAL), pour le testeur de log.

Couvre les constructions les plus utilisées dans les TA : littéraux, champs ('nom' ou nom), opérateurs
arithmétiques, de comparaison, logiques (AND OR NOT XOR), concaténation « . », LIKE, IN, et les fonctions
courantes (if, case, coalesce, isnull, lower, replace, match, split, mvindex…). Une fonction ou une
construction inconnue lève Unsupported : l'appelant indique alors « non évalué » plutôt que d'inventer
un résultat.

Valeurs : None (nul), str, int/float, bool, list (champ multivalué). Comme dans Splunk, la plupart des
opérations avec une valeur nulle renvoient nul.
"""
import math        # fonctions numériques (round, floor, ceil, log…)
import re          # match, replace, like
import ipaddress   # cidrmatch
import urllib.parse  # urldecode

from .i18n import _  # messages d'erreur traduits


class Unsupported(Exception):
    """Construction eval non prise en charge par cet évaluateur (le résultat ne peut pas être calculé)."""


# Jetons : nombre, chaîne "…", champ '…', opérateurs (2 caractères d'abord), parenthèses/virgule, identifiant.
_TOKEN_RE = re.compile(r"""
    \s*(?:
      (?P<num>\d+\.\d*|\.\d+|\d+)
    | (?P<str>"(?:[^"\\]|\\.)*")
    | (?P<qfield>'(?:[^'\\]|\\.)*')
    | (?P<op>==|!=|<=|>=|[-+*/%.<>=!(),])
    | (?P<id>[A-Za-z_](?:[\w.:{}@]*[\w{}@])?)
    )""", re.X)


def tokenize(expr):
    """Découpe une expression eval en jetons (type, valeur). Lève Unsupported sur un caractère inconnu."""
    out = []
    pos = 0
    expr = expr or ""
    while pos < len(expr):
        if expr[pos:].strip() == "":
            break
        m = _TOKEN_RE.match(expr, pos)
        if not m or m.end() == pos:
            raise Unsupported(_("caractère inattendu : %r") % expr[pos:pos + 10])
        pos = m.end()
        kind = m.lastgroup
        val = m.group(kind)
        if kind in ("str", "qfield"):
            # Dans une chaîne eval, seuls \" et \\ sont des échappements : « \d » d'une regex est conservé.
            val = re.sub(r'\\(["\'\\])', r"\1", val[1:-1])
        elif kind == "num":
            val = float(val) if "." in val else int(val)
        elif kind == "id" and val.upper() in ("AND", "OR", "NOT", "XOR", "LIKE", "IN"):
            kind, val = "op", val.upper()
        out.append((kind, val))
    return out


class _Parser(object):
    """Analyseur à descente récursive : produit un arbre de tuples (type, …)."""

    # Précédence des opérateurs binaires (du moins au plus prioritaire).
    LEVELS = [("OR",), ("XOR",), ("AND",), ("=", "==", "!=", "<", ">", "<=", ">=", "LIKE", "IN"),
              ("+", "-", "."), ("*", "/", "%")]

    def __init__(self, tokens):
        self.t = tokens
        self.i = 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else (None, None)

    def take(self):
        tok = self.peek()
        self.i += 1
        return tok

    def expect(self, val):
        k, v = self.take()
        if v != val:
            raise Unsupported(_("« %s » attendu") % val)

    def parse(self):
        node = self.binary(0)
        if self.i != len(self.t):
            raise Unsupported(_("syntaxe non reconnue"))
        return node

    def binary(self, level):
        if level >= len(self.LEVELS):
            return self.unary()
        left = self.binary(level + 1)
        while True:
            k, v = self.peek()
            if k == "op" and v in self.LEVELS[level]:
                self.take()
                if v == "IN":
                    # champ IN (v1, v2, …)
                    self.expect("(")
                    items = [self.binary(0)]
                    while self.peek()[1] == ",":
                        self.take()
                        items.append(self.binary(0))
                    self.expect(")")
                    left = ("in", left, items)
                    continue
                right = self.binary(level + 1)
                left = ("bin", v, left, right)
            else:
                return left

    def unary(self):
        k, v = self.peek()
        if k == "op" and v in ("LIKE", "IN") and self.i + 1 < len(self.t) and self.t[self.i + 1][1] == "(":
            # like(champ, motif) / in(champ, v1, …) écrits comme des fonctions
            self.t[self.i] = ("id", v.lower())
            return self.primary()
        if k == "op" and v == "NOT":
            self.take()
            return ("not", self.unary())
        if k == "op" and v == "!":
            self.take()
            return ("not", self.unary())
        if k == "op" and v == "-":
            self.take()
            return ("neg", self.unary())
        return self.primary()

    def primary(self):
        k, v = self.take()
        if k == "num":
            return ("lit", v)
        if k == "str":
            return ("lit", v)
        if k == "qfield":
            return ("field", v)
        if k == "op" and v == "(":
            node = self.binary(0)
            self.expect(")")
            return node
        if k == "id":
            if self.peek()[1] == "(":
                self.take()
                args = []
                if self.peek()[1] != ")":
                    args.append(self.binary(0))
                    while self.peek()[1] == ",":
                        self.take()
                        args.append(self.binary(0))
                self.expect(")")
                return ("call", v.lower(), args)
            if v.lower() == "true":
                return ("lit", True)
            if v.lower() == "false":
                return ("lit", False)
            if v.lower() == "null":
                return ("lit", None)
            return ("field", v)
        raise Unsupported(_("expression incomplète"))


def parse(expr):
    """Arbre syntaxique d'une expression eval (lève Unsupported si elle n'est pas reconnue)."""
    return _Parser(tokenize(expr)).parse()


def _num(v):
    """Conversion numérique Splunk : nombre, chaîne numérique, sinon None."""
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, list):
        v = v[0] if v else None
    if isinstance(v, str):
        try:
            return int(v) if re.fullmatch(r"[-+]?\d+", v.strip()) else float(v)
        except ValueError:
            return None
    return None


def _str(v):
    """Représentation texte d'une valeur (nombre entier sans « .0 »)."""
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, list):
        return v[0] if v else None
    return str(v)


def _truth(v):
    """Valeur booléenne d'un résultat (nul -> faux)."""
    if v is None:
        return False
    if isinstance(v, list):
        return bool(v)
    if isinstance(v, str):
        return v != ""
    return bool(v)


def _cmp(op, a, b):
    """Comparaison Splunk : numérique si les deux valeurs le sont, sinon lexicographique."""
    if a is None or b is None:
        return None
    if isinstance(a, list):
        return any(_cmp(op, x, b) for x in a)
    na, nb = _num(a), _num(b)
    if na is not None and nb is not None and not (isinstance(a, str) and isinstance(b, str) and
                                                  (_num(a) is None or _num(b) is None)):
        a, b = na, nb
    else:
        a, b = _str(a), _str(b)
    return {"=": a == b, "==": a == b, "!=": a != b, "<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[op]


def like_to_regex(pattern):
    """Motif LIKE (% = toute suite, _ = un caractère) -> regex Python ancrée."""
    out = []
    for c in pattern:
        out.append(".*" if c == "%" else "." if c == "_" else re.escape(c))
    return "^" + "".join(out) + "$"


def _mv(v):
    """Valeur sous forme de liste (multivalué)."""
    if v is None:
        return []
    return list(v) if isinstance(v, list) else [v]


def evaluate(node, fields, pyre=None):
    """Évalue un arbre sur les champs (dict nom -> valeur). pyre : fonction de conversion PCRE -> Python."""
    conv = pyre or (lambda r: r)
    kind = node[0]
    if kind == "lit":
        return node[1]
    if kind == "field":
        return fields.get(node[1])
    if kind == "not":
        v = evaluate(node[1], fields, pyre)
        return None if v is None else not _truth(v)
    if kind == "neg":
        v = _num(evaluate(node[1], fields, pyre))
        return None if v is None else -v
    if kind == "in":
        v = evaluate(node[1], fields, pyre)
        if v is None:
            return None
        return any(_cmp("=", v, evaluate(x, fields, pyre)) for x in node[2])
    if kind == "bin":
        op = node[1]
        if op in ("AND", "OR", "XOR"):
            a = _truth(evaluate(node[2], fields, pyre))
            if op == "AND" and not a:
                return False
            if op == "OR" and a:
                return True
            b = _truth(evaluate(node[3], fields, pyre))
            return (a and b) if op == "AND" else (a or b) if op == "OR" else (a != b)
        a = evaluate(node[2], fields, pyre)
        b = evaluate(node[3], fields, pyre)
        if op == ".":
            if a is None or b is None:
                return None
            return _str(a) + _str(b)
        if op == "LIKE":
            if a is None or b is None:
                return None
            return re.match(like_to_regex(_str(b)), _str(a), re.S) is not None
        if op in ("=", "==", "!=", "<", ">", "<=", ">="):
            return _cmp(op, a, b)
        if op == "+" and (isinstance(a, str) and _num(a) is None or isinstance(b, str) and _num(b) is None):
            return None if a is None or b is None else _str(a) + _str(b)  # « + » concatène deux chaînes
        na, nb = _num(a), _num(b)
        if na is None or nb is None:
            return None
        if op == "+":
            return na + nb
        if op == "-":
            return na - nb
        if op == "*":
            return na * nb
        if op == "/":
            return None if nb == 0 else na / nb
        if op == "%":
            return None if nb == 0 else na % nb
    if kind == "call":
        return _call(node[1], node[2], fields, pyre, conv)
    raise Unsupported(kind)


def _call(name, args, fields, pyre, conv):
    """Fonctions eval prises en charge."""
    ev = lambda i: evaluate(args[i], fields, pyre)  # évaluation paresseuse de l'argument i
    n = len(args)
    if name == "if":
        return ev(1) if _truth(ev(0)) else (ev(2) if n > 2 else None)
    if name == "case":
        for i in range(0, n - 1, 2):
            if _truth(ev(i)):
                return ev(i + 1)
        return None
    if name == "coalesce":
        for i in range(n):
            v = ev(i)
            if v is not None and v != "":
                return v
        return None
    if name == "null":
        return None
    if name == "true":
        return True
    if name == "false":
        return False
    if name == "isnull":
        return ev(0) is None
    if name == "isnotnull":
        return ev(0) is not None
    if name == "isnum":
        v = ev(0)
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if name == "isstr":
        return isinstance(ev(0), str)
    if name == "isint":
        v = ev(0)
        return isinstance(v, int) and not isinstance(v, bool)
    if name == "nullif":
        a, b = ev(0), ev(1)
        return None if _cmp("=", a, b) else a
    if name == "validate":
        for i in range(0, n - 1, 2):
            if not _truth(ev(i)):
                return ev(i + 1)
        return None
    if name in ("lower", "upper", "trim", "ltrim", "rtrim", "len", "urldecode"):
        v = ev(0)
        if v is None:
            return None
        if isinstance(v, list):
            return [_call(name, [("lit", x)] + list(args[1:]), fields, pyre, conv) for x in v]
        s = _str(v)
        if name == "lower":
            return s.lower()
        if name == "upper":
            return s.upper()
        if name == "len":
            return len(s)
        if name == "urldecode":
            return urllib.parse.unquote_plus(s)
        chars = _str(ev(1)) if n > 1 else None
        return {"trim": s.strip, "ltrim": s.lstrip, "rtrim": s.rstrip}[name](chars)
    if name == "substr":
        s = _str(ev(0))
        if s is None:
            return None
        start = int(_num(ev(1)) or 1)
        length = int(_num(ev(2))) if n > 2 else None
        i = start - 1 if start > 0 else len(s) + start
        return s[i:] if length is None else s[i:i + length]
    if name == "replace":
        s, rx, rep = ev(0), _str(ev(1)), _str(ev(2))
        if s is None or rx is None or rep is None:
            return None
        rep = re.sub(r"\\(\d)", r"\\g<\1>", rep)
        return [re.sub(conv(rx), rep, _str(x)) for x in s] if isinstance(s, list) else re.sub(conv(rx), rep, _str(s))
    if name == "match":
        s, rx = ev(0), _str(ev(1))
        if s is None or rx is None:
            return None
        return re.search(conv(rx), _str(s)) is not None
    if name == "like":
        s, p = ev(0), _str(ev(1))
        if s is None or p is None:
            return None
        return re.match(like_to_regex(p), _str(s), re.S) is not None
    if name == "in":
        v = ev(0)
        if v is None:
            return None
        return any(_cmp("=", v, ev(i)) for i in range(1, n))
    if name == "pow":
        a, b = _num(ev(0)), _num(ev(1))
        return None if a is None or b is None else a ** b
    if name == "searchmatch":
        raise Unsupported(name)
    if name == "tonumber":
        v = ev(0)
        if v is None:
            return None
        base = int(_num(ev(1))) if n > 1 else 10
        try:
            return int(_str(v), base) if base != 10 else _num(v)
        except ValueError:
            return None
    if name == "tostring":
        v = ev(0)
        if v is None:
            return None
        fmt = _str(ev(1)) if n > 1 else None
        if fmt == "hex" and _num(v) is not None:
            return hex(int(_num(v)))
        if fmt == "commas" and _num(v) is not None:
            return "{:,}".format(_num(v))
        return _str(v)
    if name in ("round", "floor", "ceil", "ceiling", "abs", "sqrt", "exp", "ln", "log"):
        v = _num(ev(0))
        if v is None:
            return None
        if name == "round":
            d = int(_num(ev(1)) or 0) if n > 1 else 0
            r = round(v, d)
            return int(r) if d == 0 else r
        if name == "floor":
            return math.floor(v)
        if name in ("ceil", "ceiling"):
            return math.ceil(v)
        if name == "abs":
            return abs(v)
        if name == "sqrt":
            return math.sqrt(v) if v >= 0 else None
        if name == "exp":
            return math.exp(v)
        if name == "ln":
            return math.log(v) if v > 0 else None
        base = _num(ev(1)) if n > 1 else 10
        return math.log(v, base) if v > 0 else None
    if name in ("min", "max"):
        vals = [x for i in range(n) for x in _mv(ev(i))]
        nums = [_num(x) for x in vals]
        if vals and all(x is not None for x in nums):
            return (min if name == "min" else max)(nums)
        vals = [_str(x) for x in vals]
        return (min if name == "min" else max)(vals) if vals else None
    if name == "split":
        s, d = _str(ev(0)), _str(ev(1))
        if s is None or d is None:
            return None
        return s.split(d) if d else list(s)
    if name == "mvindex":
        v = _mv(ev(0))
        if not v:
            return None
        a = int(_num(ev(1)) or 0)
        if n > 2:
            b = int(_num(ev(2)))
            b = b + len(v) if b < 0 else b
            a = a + len(v) if a < 0 else a
            r = v[a:b + 1]
            return r if len(r) != 1 else r[0]
        try:
            return v[a]
        except IndexError:
            return None
    if name == "mvcount":
        v = ev(0)
        return None if v is None else len(_mv(v))
    if name == "mvjoin":
        v = _mv(ev(0))
        d = _str(ev(1))
        return None if not v or d is None else d.join(_str(x) for x in v)
    if name == "mvappend":
        out = []
        for i in range(n):
            out += _mv(ev(i))
        return out or None
    if name == "mvdedup":
        out = []
        for x in _mv(ev(0)):
            if x not in out:
                out.append(x)
        return out or None
    if name == "mvfind":
        rx = conv(_str(ev(1)) or "")
        for i, x in enumerate(_mv(ev(0))):
            if re.search(rx, _str(x)):
                return i
        return None
    if name == "cidrmatch":
        cidr, ip = _str(ev(0)), ev(1)
        if cidr is None or ip is None:
            return None
        try:
            net = ipaddress.ip_network(cidr, strict=False)
            return any(ipaddress.ip_address(_str(x).strip()) in net for x in _mv(ip))
        except ValueError:
            return False
    if name == "printf":
        fmt = _str(ev(0))
        if fmt is None:
            return None
        vals = tuple(ev(i) for i in range(1, n))
        try:
            return fmt % vals
        except (TypeError, ValueError):
            raise Unsupported(name)
    if name in ("now", "time", "relative_time", "strftime", "strptime", "random", "md5", "sha1", "sha256",
                "spath", "json_extract", "lookup", "mvfilter", "mvmap", "mvzip", "mvsort", "commands",
                "typeof", "searchmatch", "sigfig", "exact"):
        raise Unsupported(name)
    raise Unsupported(name)


def eval_expr(expr, fields, pyre=None):
    """Évalue une expression eval sur un dict de champs. Lève Unsupported si non prise en charge."""
    return evaluate(parse(expr), fields, pyre)


def result_literals(expr):
    """Valeurs littérales que peut RENVOYER une expression eval (et non ses arguments internes).

    Sert à INGEST_EVAL = sourcetype=… / index=… : seules les valeurs renvoyées sont des sourcetypes ou index
    possibles. Les chaînes passées en argument à une fonction (motif de replace(), séparateur de split()…)
    n'en sont pas. Retour : (liste de valeurs, exact) ; exact = False si au moins une branche renvoie une valeur
    calculée (champ, replace(), concaténation…), connue seulement à l'exécution. Lève Unsupported si
    l'expression n'est pas reconnue."""
    def walk(n):
        k = n[0]
        if k == "lit":
            return ([n[1]] if isinstance(n[1], str) and n[1] != "" else []), True
        if k == "call" and n[1] in ("if", "case", "coalesce", "nullif", "validate"):
            args = n[2]
            if n[1] == "if":
                branches = args[1:3]
            elif n[1] in ("case", "validate"):
                branches = args[1::2]
            elif n[1] == "nullif":
                branches = args[:1]
            else:
                branches = args
            vals, exact = [], True
            for b in branches:
                v, e = walk(b)
                vals += [x for x in v if x not in vals]
                exact = exact and e
            return vals, exact
        if k == "call" and n[1] in ("null",):
            return [], True
        return [], False  # champ, fonction de calcul, opération : valeur connue seulement à l'exécution
    return walk(parse(expr))
