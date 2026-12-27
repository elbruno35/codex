"""Règle unique de lecture d'un fichier .conf, partagée par le moteur, le rôle de l'instance, les empreintes
des instantanés et le collecteur du TA.

Règles appliquées (alignées sur la documentation Splunk « How to edit a configuration file ») :
- une ligne dont le premier caractère non blanc est « # » est un commentaire, même indentée ;
- le commentaire est reconnu avant la continuation : une ligne de commentaire terminée par « \\ » ne
  rattache pas la ligne suivante (à valider sur une instance avec « splunk btool <conf> list --debug ») ;
- « ; » n'est pas un commentaire ;
- un « # » après une valeur n'est pas un commentaire : il fait partie de la valeur ;
- une valeur terminée par « \\ » se poursuit sur la ligne suivante, y compris une ligne commençant par « # » ;
- un en-tête de stanza tient sur une seule ligne.

Compatible Python 3.9, bibliothèque standard uniquement.
"""
import re

STANZA_RE = re.compile(r"^\s*\[(.*)\]\s*$")
# En-tête de stanza commenté : « #[nom] » ou « # [nom] ».
COMMENTED_STANZA_RE = re.compile(r"^\s*#+\s*\[([^\]]+)\]\s*$")
# Préfixes de clés props.conf dont la valeur est une liste de noms ou une expression : un « # » précédé
# d'un blanc y est presque toujours un commentaire mal placé (EXTRACT et REGEX exclus : « # » y est littéral).
INLINE_COMMENT_KEYS = ("REPORT-", "TRANSFORMS-", "EVAL-", "FIELDALIAS-", "LOOKUP-")


def iter_conf(text):
    """Parcourt le texte d'un fichier .conf.

    Produit des tuples (ligne, type, a, b), ligne en base 1 :
    - (n, "stanza", nom, None) : en-tête de stanza ;
    - (n, "kv", clé, valeur) : clé et valeur (continuations jointes par des retours à la ligne) ;
    - (n, "bad", texte, None) : ligne ni stanza ni « clé = valeur » ;
    - (n, "commented_stanza", nom, None) : en-tête de stanza commenté."""
    if text.startswith("\ufeff"):
        text = text[1:]  # BOM UTF-8 éventuel (fichiers édités sous Windows)
    lines = text.splitlines()
    i, n = 0, len(lines)
    while i < n:
        start = i + 1
        line = lines[i]
        i += 1
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            m = COMMENTED_STANZA_RE.match(line)
            if m:
                yield start, "commented_stanza", m.group(1).strip(), None
            continue
        while line.rstrip("\r").endswith("\\") and i < n:
            line = line.rstrip("\r")[:-1] + "\n" + lines[i]
            i += 1
        m = STANZA_RE.match(line) if "\n" not in line else None
        if m:
            yield start, "stanza", m.group(1).strip(), None
            continue
        if "=" not in line:
            yield start, "bad", stripped[:120], None
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key:
            yield start, "bad", stripped[:120], None
            continue
        yield start, "kv", key, value.strip()


def read_text(text):
    """{stanza: {clé: valeur}} ; les clés avant tout en-tête sont rangées dans [default]."""
    out, cur = {}, "default"
    for _n, kind, a, b in iter_conf(text):
        if kind == "stanza":
            cur = a
            out.setdefault(cur, {})
        elif kind == "kv":
            out.setdefault(cur, {})[a] = b
    return out


def inline_comment(value):
    """Position du « # » qui suit un blanc hors guillemets dans une valeur, sinon -1."""
    quote = None
    for i, c in enumerate(value):
        if quote:
            if c == "\\":
                continue
            if c == quote and (i == 0 or value[i - 1] != "\\"):
                quote = None
        elif c in "\"'":
            quote = c
        elif c == "#" and i > 0 and value[i - 1] in " \t\n":
            return i
    return -1


def has_inline_comment(key, value):
    """Vrai si la clé est concernée (INLINE_COMMENT_KEYS) et sa valeur contient un « # » en fin de ligne."""
    return key.startswith(INLINE_COMMENT_KEYS) and inline_comment(value) >= 0
