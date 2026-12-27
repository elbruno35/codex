"""Analyse syntaxique des valeurs de directives Splunk (regex, FORMAT, alias, lookups, eval).

Fonctions pures, sans état : chacune prend la valeur brute d'une directive (telle que lue dans un
.conf) et en extrait une structure exploitable par le moteur d'analyse.
"""
import re  # toutes les analyses reposent sur des expressions régulières Python

# Groupe nommé PCRE ou Python : « (?<nom> » ou « (?P<nom> » -> capture le nom du champ créé.
NAMED_GROUP_RE = re.compile(r"\(\?P?<([A-Za-z_][\w]*)>")
# Paire d'un FORMAT de transforms : « champ::valeur » (champ ou valeur éventuellement entre guillemets).
FORMAT_PAIR_RE = re.compile(r"(\"[^\"]*\"|[^\s:\"]+)::(\"[^\"]*\"|\S+)")


def unquote(s):
    """Retire les guillemets simples ou doubles qui entourent une valeur, après suppression des espaces."""
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        return s[1:-1]
    return s


def named_groups(regex):
    """Noms des groupes nommés d'une regex (= champs créés par un EXTRACT ou un REPORT),
    dans l'ordre d'apparition et sans doublon. Les groupes _KEY_n / _VAL_n sont traités à part."""
    out = []
    for g in NAMED_GROUP_RE.findall(regex or ""):
        if g not in out:
            out.append(g)
    return out


def has_dynamic_kv_groups(regex):
    """Vrai si la regex utilise la convention Splunk _KEY_n / _VAL_n (noms de champs pris dans le log)."""
    return bool(re.search(r"\(\?P?<_(KEY|VAL)_\w+>", regex or ""))


def split_extract(value):
    """Découpe « EXTRACT-x = <regex> [in <champ>] » en (regex, champ source).
    Le champ source vaut None si l'extraction porte sur _raw."""
    m = re.match(r"^(.*\S)\s+in\s+([\w.{}:\-]+)\s*$", value or "", re.S)
    if m and named_groups(m.group(1)):
        return m.group(1), m.group(2)
    return value, None


def parse_format(fmt):
    """Analyse « FORMAT = a::$1 b::$2 … » -> [(nom, valeur)] ; le nom peut lui-même être dynamique ($1)."""
    return [(unquote(a), unquote(b)) for a, b in FORMAT_PAIR_RE.findall(fmt or "")]


def capture_groups(regex):
    """Contenu de chaque groupe capturant, dans l'ordre d'ouverture des parenthèses (comme $1, $2…).
    Analyse caractère par caractère : ignore les échappements et les classes [ … ], distingue les
    groupes capturants des groupes non capturants ou des assertions. Approximation suffisante pour
    retrouver par exemple « traffic|utm|event » derrière $1."""
    groups = []   # contenu des groupes capturants (index 0 = $1)
    stack = []    # parenthèses ouvertes : (position, capturant ?, index dans groups)
    i = 0
    s = regex or ""
    while i < len(s):
        c = s[i]
        if c == "\\":
            i += 2  # caractère échappé : on saute l'antislash et le caractère suivant
            continue
        if c == "[":
            # Classe de caractères : on la traverse sans interpréter les parenthèses qu'elle contient.
            j = i + 1
            if j < len(s) and s[j] == "^":
                j += 1  # classe négative « [^ »
            if j < len(s) and s[j] == "]":
                j += 1  # « ] » littéral placé en premier dans la classe
            while j < len(s) and s[j] != "]":
                if s[j] == "\\":
                    j += 1
                j += 1
            i = j + 1
            continue
        if c == "(":
            capturing = True
            if s[i + 1:i + 2] == "?":
                # « (?<nom> » et « (?P<nom> » capturent ; « (?: », « (?= », « (?<= »… ne capturent pas.
                capturing = s[i + 2:i + 3] in ("<", "P") and s[i + 3:i + 4] not in ("=", "!")
            stack.append((i, capturing, len(groups)))
            if capturing:
                groups.append(None)  # réserve la place : le numéro dépend de l'ordre d'ouverture
        elif c == ")" and stack:
            start, capturing, idx = stack.pop()
            if capturing:
                inner = s[start + 1:i]
                inner = re.sub(r"^\?P?<\w+>", "", inner)  # retire le préfixe de nommage éventuel
                groups[idx] = inner
        i += 1
    return groups


def expand_alternation(regex, n):
    """Si le groupe n est une simple alternative de littéraux « (a|b|c) », renvoie ['a', 'b', 'c'] ;
    sinon None (contenu non énumérable)."""
    g = capture_groups(regex)
    if n < 1 or n > len(g) or g[n - 1] is None:
        return None
    inner = g[n - 1]
    if re.fullmatch(r"[\w:.\-]+(\|[\w:.\-]+)*", inner or ""):
        return inner.split("|")
    return None


def expand_template(template, regex):
    """Développe un FORMAT dynamique : « fortigate_$1 » + regex « (traffic|utm) »
    -> (['fortigate_traffic', 'fortigate_utm'], True).
    Retourne ([template], True) si le modèle n'a pas de $n, ([template], False) s'il n'est pas énumérable."""
    refs = sorted(set(int(x) for x in re.findall(r"\$(\d+)", template)))  # numéros $n utilisés
    if not refs:
        return [template], True
    if len(refs) == 1:
        alts = expand_alternation(regex, refs[0])
        if alts:
            return [template.replace("$%d" % refs[0], a) for a in alts], True
    return [template], False


# Alias de champ : « source AS cible » ou « source ASNEW cible » (noms éventuellement entre guillemets).
ALIAS_RE = re.compile(r"(\"[^\"]+\"|'[^']+'|\S+)\s+(AS|ASNEW)\s+(\"[^\"]+\"|'[^']+'|\S+)", re.I)


def parse_fieldalias(value):
    """Analyse « FIELDALIAS-x = a AS b c ASNEW d » -> [(source, cible, 'AS' ou 'ASNEW')]."""
    return [(unquote(a), unquote(c), b.upper()) for a, b, c in ALIAS_RE.findall(value or "")]


def parse_lookup(value):
    """Analyse « LOOKUP-x = <table> (<champ_lookup> [AS <champ_evt>])+ [OUTPUT|OUTPUTNEW (<champ> [AS <champ>])+] ».
    Retour : (table, entrées [(champ_lookup, champ_évt)], mode OUTPUT/OUTPUTNEW/None, sorties [(champ_lookup, champ_évt)])."""
    v = (value or "").replace(",", " ")  # les virgules séparent les champs comme des espaces
    toks = re.findall(r"\"[^\"]*\"|'[^']*'|\S+", v)  # mots, en gardant les chaînes entre guillemets entières
    if not toks:
        return None, [], None, []
    table = unquote(toks[0])  # premier mot : nom de la définition de lookup (stanza transforms)
    ins, outs, mode = [], [], None
    cur = ins                 # on remplit d'abord les champs d'entrée
    i = 1
    while i < len(toks):
        t = toks[i]
        if t.upper() in ("OUTPUT", "OUTPUTNEW"):
            mode = t.upper()
            cur = outs        # bascule vers les champs de sortie
            i += 1
            continue
        name = unquote(t)
        if i + 2 < len(toks) + 1 and i + 1 < len(toks) and toks[i + 1].upper() == "AS" and i + 2 < len(toks):
            cur.append((name, unquote(toks[i + 2])))  # « champ AS renommé »
            i += 3
        else:
            cur.append((name, name))                  # champ sans renommage
            i += 1
    return table, ins, mode, outs


# Mots réservés du langage eval, à ne pas confondre avec des noms de champs.
EVAL_FUNCS_KEYWORDS = set("""AND OR NOT XOR IN LIKE true false null TRUE FALSE NULL""".split())
# Jetons d'une expression eval : 'champ entre apostrophes' | "chaîne" | identifiant (suivi ou non de « ( »).
EVAL_TOKEN_RE = re.compile(r"'([^']+)'|\"(?:[^\"\\]|\\.)*\"|([A-Za-z_][\w.{}:]*)(\s*\()?")


def eval_references(expr):
    """Champs lus par une expression eval (approximation lexicale) : identifiants qui ne sont ni
    des appels de fonction, ni des mots réservés, ni des nombres ; les chaînes littérales sont ignorées."""
    refs = []
    for m in EVAL_TOKEN_RE.finditer(expr or ""):
        if m.group(1):
            name = m.group(1)  # 'nom de champ' entre apostrophes
        elif m.group(2):
            if m.group(3):     # identifiant suivi de « ( » : appel de fonction
                continue
            name = m.group(2)
            if name in EVAL_FUNCS_KEYWORDS or re.fullmatch(r"\d+", name):
                continue
        else:
            continue           # chaîne littérale "…"
        if name not in refs:
            refs.append(name)
    return refs


def split_top_level(expr, sep=","):
    """Découpe une expression sur `sep` uniquement au premier niveau : ignore les séparateurs
    situés entre parenthèses ou dans des chaînes (utile pour INGEST_EVAL = a=f(x, y), b=…)."""
    parts, depth, cur, q = [], 0, [], None  # morceaux, profondeur de parenthèses, morceau courant, guillemet ouvert
    i = 0
    while i < len(expr):
        c = expr[i]
        if q:
            # Dans une chaîne : on recopie tel quel jusqu'au guillemet fermant (échappements compris).
            cur.append(c)
            if c == "\\" and i + 1 < len(expr):
                cur.append(expr[i + 1])
                i += 2
                continue
            if c == q:
                q = None
        elif c in "\"'":
            q = c
            cur.append(c)
        elif c == "(":
            depth += 1
            cur.append(c)
        elif c == ")":
            depth -= 1
            cur.append(c)
        elif c == sep and depth == 0:
            parts.append("".join(cur))  # séparateur de premier niveau : fin du morceau
            cur = []
        else:
            cur.append(c)
        i += 1
    if cur:
        parts.append("".join(cur))
    return [p.strip() for p in parts if p.strip()]


def parse_ingest_eval(value):
    """Analyse « INGEST_EVAL = f1=expr, f2:=expr » -> [(champ, '=' ou ':=', expression)].
    « := » écrase la valeur existante, « = » l'ajoute (champ multivalué)."""
    out = []
    for part in split_top_level(value or ""):
        m = re.match(r"^\s*('?)([^\s=:']+(?::[^\s=:']+)*)\1\s*(:=|=)(?!=)\s*(.*)$", part, re.S)
        if m:
            out.append((m.group(2), m.group(3), m.group(4)))
    return out


def is_catch_all(regex):
    """Vrai si la regex correspond à tout événement (« . », « (.*) »…) : le transform s'applique toujours."""
    r = (regex or "").strip()
    return r in (".", "(.)", ".*", "(.*)", "^", "^.*", "^(.*)$", "[\\s\\S]", "(.+)", ".+", "^.", "^(.)", "(?s).*")


def pcre_to_python(regex):
    """Adapte une regex PCRE (syntaxe Splunk) au moteur Python : « (?<nom> » -> « (?P<nom> »,
    suppression des délimiteurs \\Q \\E."""
    r = re.sub(r"\(\?<([A-Za-z_]\w*)>", r"(?P<\1>", regex or "")
    r = r.replace("(?<=", "(?<=").replace("\\Q", "").replace("\\E", "")
    return r


def check_regex(regex):
    """Compile la regex en Python (après conversion PCRE -> Python). Retourne None si elle est valide
    ou non testable, sinon le message d'erreur. Certaines constructions PCRE (possessifs, \\K,
    récursion…) n'existent pas en Python : elles ne sont pas testées pour éviter les faux positifs."""
    r = pcre_to_python(regex)
    if re.search(r"\\K|\(\?R\)|\(\?\d|\+\+|\*\+|\?\+|\(\?>|\\[pP]\{|\(\?\||\\h|\\R", r):
        return None
    import warnings  # import local : seul cet usage en a besoin
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # masque les FutureWarning de Python sur certaines classes
            re.compile(r)
        return None
    except re.error as e:
        msg = str(e)
        # PCRE accepte les options inline en milieu de motif ((?i) …) : pas une erreur côté Splunk.
        if "global flags not at the start" in msg:
            return None
        return msg
    except Exception:
        return None


def glob_to_regex(pat):
    """Convertit un motif de stanza source:: / host:: Splunk en regex Python :
    « ... » = n'importe quelle suite (récursif), « * » = tout sauf un séparateur de chemin,
    « ? » = un caractère, « | » et parenthèses conservés, le reste échappé."""
    out = []
    i = 0
    while i < len(pat):
        if pat.startswith("...", i):
            out.append(".*")
            i += 3
        elif pat[i] == "*":
            out.append("[^/\\\\]*")
            i += 1
        elif pat[i] == "?":
            out.append(".")
            i += 1
        elif pat[i] == "|":
            out.append("|")
            i += 1
        elif pat[i] in "()":
            out.append(pat[i])
            i += 1
        else:
            out.append(re.escape(pat[i]))
            i += 1
    return "^(?:" + "".join(out) + ")$"
