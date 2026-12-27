"""Traduction des textes produits par CODEX (documents, schémas, alertes, messages) : français / anglais.

Principe (comme gettext) : le texte source est écrit en français dans le code et sert de clé ; _(texte)
renvoie ce texte tel quel en français, ou sa traduction anglaise lue dans les catalogues
locales/en_*.json (un fichier par module : {texte français: texte anglais}). Pour un texte formaté, c'est
le MODÈLE qui est traduit, avant le formatage : _("%d champ(s)") % n.

La langue est un réglage global du processus (set_lang) : l'appelant la fixe AVANT de construire
l'Analyzer et les documents (les textes sont produits à ce moment-là). Un texte absent du catalogue reste
en français (repli sûr, jamais d'erreur)."""
import json  # lecture des catalogues
import os    # chemin du dossier locales/

LANGS = ("fr", "en")  # langues prises en charge ; « fr » = langue source
_state = {"lang": "fr", "catalog": None}  # langue courante et catalogue anglais (chargé à la demande)


def set_lang(lang):
    """Fixe la langue courante (« fr » ou « en » ; toute autre valeur commençant par « fr » -> fr, sinon en)."""
    lang = (lang or "fr").strip().lower()
    _state["lang"] = "fr" if lang.startswith("fr") else "en"


def get_lang():
    """Langue courante : « fr » ou « en »."""
    return _state["lang"]


def _catalog():
    """Catalogue anglais fusionné (tous les fichiers locales/en_*.json), chargé une seule fois."""
    if _state["catalog"] is None:
        cat = {}
        d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "locales")
        if os.path.isdir(d):
            for f in sorted(os.listdir(d)):
                if f.startswith("en_") and f.endswith(".json"):
                    with open(os.path.join(d, f), "rb") as fh:
                        cat.update(json.loads(fh.read().decode("utf-8")))
        _state["catalog"] = cat
    return _state["catalog"]


def _(text):
    """Traduction du texte source français dans la langue courante (texte inchangé en français ou si absent)."""
    if _state["lang"] == "fr" or not text:
        return text
    return _catalog().get(text, text)
