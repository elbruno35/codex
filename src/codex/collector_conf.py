"""Configuration du collecteur du TA (codex_collector.conf), avec la précédence de Splunk.

Lue, du plus fort au plus faible, dans :
  1. $SPLUNK_HOME/etc/system/local/codex_collector.conf   dérogation posée à la main sur un hôte ;
  2. <TA>/local/codex_collector.conf                       écran du TA (HF, tout-en-un) ou fichier déposé
                                                               dans le bundle du cluster manager (indexeurs) ;
  3. <TA>/default/codex_collector.conf                     valeurs livrées.
L'index et la fréquence de collecte sont des paramètres natifs de l'entrée modulaire (inputs.conf).
Ce module sert aussi à l'app (validation du nom d'index, liste des fichiers analysés).
"""
import os
import re

from . import confsyntax as CS  # règle commune de lecture des .conf

DEFAULTS = {
    "collector": {
        # Fichiers de configuration analysés (noms de fichiers .conf), et lookups (nom, taille, colonnes).
        "analyzed_files": "inputs.conf, props.conf, transforms.conf",
        "lookups": "1",
        "full_every_hours": "24",
        "roots": "auto",
        "group": "",
        "role": "auto",
        "peer_content_hosts": "",
        "exclude_apps": "",
        "exclude_files": "",
        "mask_keys": "",
        "max_file_kb": "2048",
        "sh_apps": "",
        "sh_apps_regex": "",
    },
    "logging": {"max_size_mb": "10", "backup_count": "5", "level": "INFO"},
}
CONF = "codex_collector.conf"
CONF_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+\.conf$")
INDEX_RE = re.compile(r"^[a-z0-9_][a-z0-9_-]{0,79}$")
# Index internes de Splunk : jamais utilisés pour les instantanés (nom commençant par « _ » accepté pour les autres).
RESERVED_INDEXES = ("_audit", "_internal", "_introspection", "_metrics", "_metrics_rollup", "_telemetry",
                    "_thefishbucket", "_configtracker", "_dsappevent", "_dsclient", "_dsphonehome")


def _read(path):
    """{stanza: {clé: valeur}} d'un fichier .conf (règle commune : module confsyntax)."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return CS.read_text(fh.read())
    except OSError:
        return {}


def sources(splunk_home, ta_dir):
    """Fichiers candidats, du plus fort au plus faible."""
    return [os.path.join(splunk_home, "etc", "system", "local", CONF),
            os.path.join(ta_dir, "local", CONF),
            os.path.join(ta_dir, "default", CONF)]


def load(splunk_home, ta_dir):
    """Réglages effectifs {section: {clé: valeur}} + « _source » {section.clé: fichier qui l'a fixée}."""
    res = {s: dict(v) for s, v in DEFAULTS.items()}
    origin = {}
    for path in reversed(sources(splunk_home, ta_dir)):
        if not os.path.isfile(path):
            continue
        conf = _read(path)
        for section, keys in DEFAULTS.items():
            for k, v in (conf.get(section) or {}).items():
                if k in keys:
                    res[section][k] = v
                    origin[section + "." + k] = path
    res["_source"] = origin
    return res


def analyzed_files(value):
    """Liste normalisée des fichiers .conf analysés (noms invalides ignorés), dans l'ordre donné."""
    out = []
    for name in re.split(r"[,\s]+", value or ""):
        name = name.strip()
        if name and not name.endswith(".conf"):
            name += ".conf"
        if name and CONF_NAME_RE.match(name) and name not in out:
            out.append(name)
    return out


def truthy(value):
    return str(value).strip().lower() in ("1", "true", "yes", "oui", "on")


def valid_index(name):
    """Nom d'index de l'app : minuscules, chiffres, « _ » et « - », 80 caractères au plus, sans « - » en tête, au moins
    une lettre ou un chiffre, sans le mot « kvstore ». Un « _ » en tête est accepté (index « interne », à créer par
    indexes.conf : Splunk Web et la CLI le refusent) ; les index internes de Splunk sont refusés."""
    name = name or ""
    return (bool(INDEX_RE.match(name)) and "kvstore" not in name and re.search(r"[a-z0-9]", name) is not None
            and name not in RESERVED_INDEXES)
