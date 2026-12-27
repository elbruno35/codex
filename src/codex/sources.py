"""Sources externes aux TA : lookup des relais syslog (index par défaut) et inputs des heavy forwarders.

Ces informations ne figurent pas dans les TA eux-mêmes :
- pour le syslog, l'index par défaut est fixé par le relais à partir d'une lookup partagée ;
- pour les collectes API, l'index est déclaré dans les inputs, présents uniquement sur les HF.
"""
import csv  # lecture/écriture des lookups CSV
import io   # écriture texte avec encodage explicite
import os   # chemins et parcours de dossiers
import re   # analyse des lignes de sortie btool

from .i18n import _  # traduction des textes affichés (français / anglais)

# Nom par défaut de la lookup partagée avec les relais syslog (colonnes index, host, sourcetype).
RELAY_LOOKUP_DEFAULT = "syslog_relays.csv"
# Nom du fichier consolidé des inputs HF, produit par le script et chargeable comme lookup dans l'app.
HF_INPUTS_LOOKUP = "codex_hf_inputs.csv"
# Colonnes du fichier consolidé des inputs HF.
HF_INPUT_COLUMNS = ["hf", "app", "stanza", "type", "index", "sourcetype", "disabled", "interval"]
# Types d'inputs écartés : récepteurs réseau et inputs techniques, qui ne fixent pas l'index d'une collecte.
NON_API_INPUT_TYPES = ("batch", "fschange", "splunktcp", "splunktcp-ssl", "tcp", "udp", "http", "splunktcptoken")


def find_lookup(name, lookup_dirs):
    """Localise une lookup : chemin tel quel s'il existe, sinon recherche du nom de fichier dans
    les dossiers lookups/ fournis (ceux des apps lues). Retourne le chemin absolu ou None."""
    if not name:
        return None
    if os.path.isfile(name):
        return os.path.abspath(name)
    for d in lookup_dirs:
        p = os.path.join(d, os.path.basename(name))
        if os.path.isfile(p):
            return p
    return None


def _read_csv(path):
    """Lit un CSV en dictionnaires ; détecte le séparateur (« ; » ou « , ») et ignore le BOM UTF-8."""
    with open(path, "rb") as fh:
        text = fh.read().decode("utf-8-sig", "replace")
    sample = text[:4096]  # échantillon pour deviner le séparateur
    delim = ";" if sample.count(";") > sample.count(",") else ","
    return list(csv.DictReader(io.StringIO(text), delimiter=delim))


def load_relay_lookup(path):
    """Charge la lookup partagée avec les relais (colonnes index, host, sourcetype, casse indifférente).
    Retour : (par_sourcetype {sourcetype: {index: [hôtes]}}, anomalies [(n° de ligne, message)], nb de lignes)."""
    by_st = {}
    anomalies = []
    rows = _read_csv(path)
    for i, r in enumerate(rows, start=2):  # ligne 1 = en-tête, donc la première donnée est en ligne 2
        r = dict((k.strip().lower(), (v or "").strip()) for k, v in r.items() if k)  # normalise les noms de colonnes
        st, idx, host = r.get("sourcetype", ""), r.get("index", ""), r.get("host", "")
        if not st or not idx:
            anomalies.append((i, _("ligne sans %s (host=%s)") % ("sourcetype" if not st else "index", host or "?")))
            continue
        by_st.setdefault(st, {}).setdefault(idx, []).append(host or "?")
    return by_st, anomalies, len(rows)


# Ligne de « splunk btool … list --debug » : chemin du fichier .conf, puis le contenu de la ligne.
BTOOL_LINE = re.compile(r"^(\S+\.conf)\s+(.*)$")


def _parse_conf_text(text, origin_path=None):
    """Analyse un inputs.conf ou une sortie « splunk btool inputs list --debug ».
    Retour : [(app d'origine, stanza, {clé: valeur})]. L'app est déduite du chemin (…/apps/<app>/…)."""
    stanzas = []
    cur = None  # stanza en cours de lecture
    for raw in text.splitlines():
        line = raw.rstrip()
        path = origin_path
        m = BTOOL_LINE.match(line.strip())
        if m:
            path, line = m.group(1), m.group(2)  # format btool : le chemin précède chaque ligne
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("[") and s.endswith("]"):
            app = ""
            if path:
                parts = re.split(r"[\\/]", path)  # séparateurs Linux et Windows
                if "apps" in parts and parts.index("apps") + 1 < len(parts):
                    app = parts[parts.index("apps") + 1]
                elif "system" in parts:
                    app = "system"
            cur = (app, s[1:-1], {})
            stanzas.append(cur)
            continue
        if "=" in s and cur is not None:
            k, v = s.split("=", 1)
            cur[2][k.strip()] = v.strip()
    return stanzas


def load_hf_inputs(paths):
    """Charge les inputs des HF à partir de fichiers btool / inputs.conf (un par HF : le nom du fichier
    sert de nom de HF), de dossiers, ou d'un CSV codex_hf_inputs.csv déjà consolidé.
    Retour : liste de dicts aux colonnes HF_INPUT_COLUMNS, sans doublon (HF, stanza)."""
    out = []
    files = []
    for p in paths or []:
        if os.path.isdir(p):
            for root, _dirs, fs in os.walk(p):  # _dirs : ne masque pas la fonction _()
                for f in fs:
                    if f.endswith((".conf", ".txt", ".csv", ".log")):
                        files.append(os.path.join(root, f))
        elif os.path.isfile(p):
            files.append(p)
    for f in sorted(files):
        if f.lower().endswith(".csv"):
            # CSV consolidé : déjà au bon format.
            for r in _read_csv(f):
                out.append(dict((c, (r.get(c) or "").strip()) for c in HF_INPUT_COLUMNS))
            continue
        with open(f, "rb") as fh:
            text = fh.read().decode("utf-8", "replace")
        hf = os.path.splitext(os.path.basename(f))[0]  # nom du HF = nom du fichier sans extension
        stanzas = _parse_conf_text(text, f if f.endswith(".conf") else None)
        defaults = {}  # valeurs de la stanza [default] (ex. index par défaut de tous les inputs)
        for app, st, kv in stanzas:
            if st == "default":
                defaults.update(kv)
        for app, st, kv in stanzas:
            if "://" not in st:
                continue  # seules les stanzas d'input (type://nom) nous intéressent
            typ = st.split("://", 1)[0]
            if typ in NON_API_INPUT_TYPES:
                continue  # récepteurs réseau et inputs techniques : ne fixent pas l'index d'une collecte API
            out.append({"hf": hf, "app": app, "stanza": st, "type": typ,
                        "index": kv.get("index") or defaults.get("index") or _("main (défaut Splunk)"),
                        "sourcetype": kv.get("sourcetype", ""), "disabled": kv.get("disabled", "0"),
                        "interval": kv.get("interval", "")})
    # Dédoublonnage : un même input peut apparaître dans plusieurs fichiers fournis.
    seen, uniq = set(), []
    for r in out:
        k = (r["hf"], r["stanza"])
        if k not in seen:
            seen.add(k)
            uniq.append(r)
    return uniq


def write_hf_inputs_csv(rows, path):
    """Écrit la liste consolidée des inputs HF au format CSV (à charger comme lookup dans l'app Splunk)."""
    with io.open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=HF_INPUT_COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow(dict((c, r.get(c, "")) for c in HF_INPUT_COLUMNS))
