"""Lecture des fichiers .conf / .meta Splunk et calcul de précédence.

Ce module reproduit la façon dont Splunk (et `btool`) lit et fusionne la configuration :
- lecture brute des fichiers .conf (stanzas, clés, continuations de ligne, doublons, en-têtes commentés) ;
- modélisation des couches de configuration (<app>/default, <app>/local, system/...) ;
- fusion attribut par attribut selon l'ordre de précédence Splunk, dans deux contextes :
  « global » (indexation) et « app/user » (recherche).

Compatible Python 3.9 (Python embarqué dans Splunk 9.4), bibliothèque standard uniquement.
"""
import os  # accès au système de fichiers (chemins, listes de dossiers)

from . import confsyntax as CS  # règle commune de lecture des .conf (commentaires, continuations)

STANZA_RE = CS.STANZA_RE  # motif d'une ligne d'en-tête de stanza : « [nom] », espaces tolérés autour


class Entry(object):
    """Une clé définie dans une stanza d'un fichier précis (valeur brute + provenance)."""
    # __slots__ : objets très nombreux (une instance par clé lue) -> économie de mémoire.
    __slots__ = ("key", "value", "line", "layer")

    def __init__(self, key, value, line, layer):
        self.key = key      # nom de la clé, ex. « TRANSFORMS-route »
        self.value = value  # valeur brute (les continuations « \ » sont jointes par des retours à la ligne)
        self.line = line    # numéro de ligne (1 = première ligne du fichier) où la clé est déclarée
        self.layer = layer  # couche (Layer) d'origine : permet de savoir app + default/local

    def __repr__(self):
        # Représentation lisible pour le débogage : clé, début de valeur, couche et ligne.
        return "Entry(%s=%r @%s:%s)" % (self.key, self.value[:40], self.layer, self.line)


class ConfFile(object):
    """Contenu d'un fichier .conf : stanzas -> {clé: Entry}, avec détection des doublons."""

    def __init__(self, path, layer):
        self.path = path          # chemin absolu du fichier .conf
        self.layer = layer        # couche à laquelle appartient le fichier
        self.stanzas = {}         # nom de stanza -> dict(clé -> Entry)
        self.stanza_line = {}     # nom de stanza -> ligne de sa première déclaration
        self.duplicates = []      # clés définies deux fois : (stanza, clé, ligne écrasée, ligne gagnante)
        self.bad_lines = []       # lignes illisibles (ni stanza, ni « clé = valeur ») : (ligne, texte)
        # En-têtes commentés suivis de clés actives : (ligne, nom commenté, stanza qui reçoit les clés, 1re clé)
        self.commented_stanzas = []
        self._parse()             # lecture immédiate du fichier

    def _parse(self):
        """Lit le fichier selon la règle commune de syntaxe Splunk (module confsyntax)."""
        try:
            # Lecture binaire puis décodage tolérant : un caractère invalide ne bloque pas l'analyse.
            with open(self.path, "rb") as fh:
                raw = fh.read()
        except (IOError, OSError):
            return  # fichier absent ou illisible : stanzas vides
        stanza = "default"  # avant tout en-tête, Splunk range les clés dans la stanza [default]
        pending = None      # en-tête commenté pas encore suivi d'une clé active : (ligne, nom, stanza courante)
        for start, kind, a, b in CS.iter_conf(raw.decode("utf-8", "replace")):
            if kind == "commented_stanza":
                pending = (start, a, stanza)
            elif kind == "stanza":
                pending = None
                stanza = a                                # nouvelle stanza courante
                self.stanzas.setdefault(stanza, {})       # une stanza répétée se cumule
                self.stanza_line.setdefault(stanza, start)
            elif kind == "bad":
                self.bad_lines.append((start, a))         # ligne non conforme
            else:
                key, value = a, b
                if pending:
                    # Les clés qui suivent un en-tête commenté restent dans la stanza précédente.
                    self.commented_stanzas.append(pending + (start,))
                    pending = None
                sd = self.stanzas.setdefault(stanza, {})
                self.stanza_line.setdefault(stanza, start)
                if key in sd:
                    # Même clé deux fois dans la même stanza : Splunk garde la dernière, on le signale.
                    self.duplicates.append((stanza, key, sd[key].line, start))
                sd[key] = Entry(key, value, start, self.layer)


# Fichiers analysés : None = tous les .conf ; sinon ensemble de noms sans « .conf » (réglage « fichiers
# analysés » de l'app ou du script). app.conf et codex.conf (identité de l'app, technologie) sont toujours lus.
ANALYZED = None
ALWAYS = frozenset(("app", "codex"))
# Lookups : en-tête (colonnes) lu dans lookups/ ; False = lookups non analysés.
LOOKUPS = True


def set_analyzed(files=None, lookups=True):
    """Restreint les fichiers lus : files = liste de noms (« props.conf » ou « props ») ou None pour tous."""
    global ANALYZED, LOOKUPS
    if files is None:
        ANALYZED = None
    else:
        ANALYZED = frozenset(f[:-5] if f.endswith(".conf") else f for f in files if f)
    LOOKUPS = bool(lookups)


def analyzed(name):
    """Vrai si le fichier « <name>.conf » fait partie des fichiers analysés."""
    return ANALYZED is None or name in ANALYZED or name in ALWAYS


class Layer(object):
    """Un répertoire de configuration : <app>/default, <app>/local, system/local..."""

    def __init__(self, app, kind, path, root_label=""):
        self.app = app                # nom du dossier d'app, ou « system »
        self.kind = kind              # « default » ou « local »
        self.path = path              # chemin absolu du dossier
        self.root_label = root_label  # étiquette de la racine d'origine (ex. « ALL », « HF_SH »)
        self._files = {}              # cache : nom de conf -> ConfFile (ou None si absent)

    @property
    def label(self):
        """Libellé court « app/default » ou « app/local », utilisé dans les documents."""
        return "%s/%s" % (self.app, self.kind)

    def conf(self, name):
        """Retourne le ConfFile « <name>.conf » de cette couche (None s'il n'existe pas), avec cache."""
        if not analyzed(name):
            return None  # fichier hors de la liste des fichiers analysés
        if name not in self._files:
            p = os.path.join(self.path, name + ".conf")
            self._files[name] = ConfFile(p, self) if os.path.isfile(p) else None
        return self._files[name]

    def conf_names(self):
        """Liste triée des fichiers .conf présents dans la couche (sans l'extension)."""
        try:
            return sorted(f[:-5] for f in os.listdir(self.path) if f.endswith(".conf") and analyzed(f[:-5]))
        except OSError:
            return []  # dossier absent

    def __repr__(self):
        return self.label


def parse_meta(path):
    """Lit un fichier .meta et retourne {objet: {clé: valeur}} ; l'objet '' représente toute l'app."""
    res = {}
    if not os.path.isfile(path):
        return res
    cf = ConfFile(path, None)  # même syntaxe qu'un .conf
    for st, kv in cf.stanzas.items():
        # Les clés hors stanza sont rangées par ConfFile dans « default » : pour un .meta, c'est l'app entière.
        res[st if st != "default" else ""] = dict((k, e.value) for k, e in kv.items())
    # La stanza explicite « [] » désigne aussi l'app entière : elle prime sur les clés hors stanza.
    if "" in cf.stanzas:
        res[""] = dict((k, e.value) for k, e in cf.stanzas[""].items())
    return res


class App(object):
    """Une app (TA) : ses deux couches default/local et ses métadonnées de partage."""

    def __init__(self, name, path, root_label=""):
        self.name = name              # nom du dossier (identifiant Splunk de l'app)
        self.path = path              # chemin absolu de l'app
        self.root_label = root_label  # racine d'origine (dossier GitLab ALL, HF_SH, ou « SH »)
        self.local = Layer(name, "local", os.path.join(path, "local"), root_label)
        self.default = Layer(name, "default", os.path.join(path, "default"), root_label)
        # Métadonnées : default.meta puis local.meta qui le complète/surcharge.
        meta = parse_meta(os.path.join(path, "metadata", "default.meta"))
        lmeta = parse_meta(os.path.join(path, "metadata", "local.meta"))
        for k, v in lmeta.items():
            meta.setdefault(k, {}).update(v)
        self.meta = meta
        # Dossiers ressemblant à default/local (ex. « default.old.2025… ») : Splunk ne les lit pas.
        self.extra_dirs = []
        try:
            for d in os.listdir(path):
                full = os.path.join(path, d)
                if os.path.isdir(full) and d.startswith(("default", "local")) and d not in ("default", "local", "default.d"):
                    self.extra_dirs.append(d)
        except OSError:
            pass

    def exported(self, conf):
        """Vrai si les objets de type `conf` (props, transforms…) sont exportés (export = system),
        donc visibles depuis les autres apps à la recherche."""
        val = None
        g = self.meta.get("", {})      # réglage global de l'app
        if "export" in g:
            val = g["export"]
        o = self.meta.get(conf, {})    # réglage propre au type d'objet, prioritaire
        if "export" in o:
            val = o["export"]
        return (val or "none").strip() == "system"

    def app_conf(self):
        """Contenu fusionné de app.conf (default puis local) : {stanza: {clé: valeur}}."""
        out = {}
        for layer in (self.default, self.local):
            cf = layer.conf("app")
            if cf:
                for st, kv in cf.stanzas.items():
                    for k, e in kv.items():
                        out.setdefault(st, {})[k] = e.value
        return out

    def codex_conf(self):
        """Contenu fusionné de codex.conf (fichier optionnel qu'un TA peut porter pour nommer
        et décrire sa technologie : [codex] technology / description)."""
        out = {}
        for layer in (self.default, self.local):
            cf = layer.conf("codex")
            if cf:
                for st, kv in cf.stanzas.items():
                    for k, e in kv.items():
                        out.setdefault(st, {})[k] = e.value
        return out

    @property
    def label(self):
        """Libellé affiché de l'app : [ui] label, à défaut la description, à défaut le nom du dossier."""
        ac = self.app_conf()
        return (ac.get("ui", {}).get("label") or ac.get("launcher", {}).get("description") or self.name).strip()

    @property
    def description(self):
        """Description de l'app ([launcher] description)."""
        return (self.app_conf().get("launcher", {}).get("description") or "").strip()

    @property
    def version(self):
        """Version de l'app ([launcher] version, à défaut [id] version)."""
        ac = self.app_conf()
        return (ac.get("launcher", {}).get("version") or ac.get("id", {}).get("version") or "").strip()

    def file(self, *parts):
        """Chemin absolu d'un fichier interne à l'app (ex. file("README", "inputs.conf.spec"))."""
        return os.path.join(self.path, *parts)


class Resolution(object):
    """Valeur effective d'un attribut après fusion, avec l'historique des valeurs écrasées."""
    __slots__ = ("key", "entry", "overridden", "stanza", "_conf")

    def __init__(self, key, entry, overridden, stanza):
        self.key = key                # nom de la clé
        self.entry = entry            # Entry gagnante (valeur effective)
        self.overridden = overridden  # Entry perdantes, de la plus prioritaire à la moins prioritaire
        self.stanza = stanza          # stanza concernée
        self._conf = "?"              # type de fichier (props, transforms…), renseigné par Config.resolve

    @property
    def value(self):
        """Valeur effective."""
        return self.entry.value

    @property
    def where(self):
        """Emplacement lisible de la valeur gagnante : « app/local/props.conf [stanza] l.12 »."""
        e = self.entry
        return "%s/%s.conf [%s] l.%d" % (e.layer.label, self._conf, self.stanza, e.line)


class Config(object):
    """Ensemble d'apps + calcul de précédence par contexte.

    - contexte 'global' (indexation) : system/local, puis tous les <app>/local par ordre
      lexicographique ASCII croissant, puis tous les <app>/default, puis system/default.
    - contexte 'search' (app/user, app courante = aucune des TA) : pour chaque app par
      ordre lexicographique DÉCROISSANT : local puis default (uniquement les objets
      exportés), puis system/local, system/default.
    """

    def __init__(self, apps, system_local=None, system_default=None):
        self.apps = dict((a.name, a) for a in apps)  # nom -> App
        self.app_names = sorted(self.apps)           # tri Python = tri ASCII, identique à celui de Splunk
        self.system_local = system_local             # couche etc/system/local (optionnelle)
        self.system_default = system_default         # couche etc/system/default (optionnelle)
        self._cache = {}                             # cache des fusions : (conf, stanza, contexte, exclusions) -> résultat

    def layers(self, context, conf=None, exclude=frozenset()):
        """Couches dans l'ordre de priorité décroissante pour un contexte.
        conf : type d'objet, pour filtrer les apps non exportées en contexte recherche.
        exclude : apps absentes du tier considéré (ex. TA déployés uniquement sur les HF,
        pour la vue des indexeurs)."""
        out = []
        names = [n for n in self.app_names if n not in exclude]
        if context == "global":
            if self.system_local:
                out.append(self.system_local)                  # 1. system/local
            out += [self.apps[n].local for n in names]         # 2. tous les local, A -> Z
            out += [self.apps[n].default for n in names]       # 3. tous les default, A -> Z
            if self.system_default:
                out.append(self.system_default)                # 4. system/default
        else:
            for n in reversed(names):                          # apps Z -> A
                a = self.apps[n]
                if conf and not a.exported(conf):
                    continue                                   # objets non exportés : invisibles hors de l'app
                out += [a.local, a.default]                    # local puis default de chaque app
            if self.system_local:
                out.append(self.system_local)
            if self.system_default:
                out.append(self.system_default)
        return out

    def stanza_entries(self, conf, stanza, context, exclude=frozenset()):
        """Liste [(Layer, {clé: Entry})] des couches qui déclarent la stanza, par priorité décroissante."""
        res = []
        for layer in self.layers(context, conf, exclude):
            cf = layer.conf(conf)
            if cf and stanza in cf.stanzas:
                res.append((layer, cf.stanzas[stanza]))
        return res

    def resolve(self, conf, stanza, context, exclude=frozenset()):
        """Fusion attribut par attribut d'une stanza : {clé: Resolution}.
        Pour chaque clé, la première couche (la plus prioritaire) gagne ; les suivantes sont
        conservées comme valeurs écrasées."""
        exclude = frozenset(exclude or ())
        ck = (conf, stanza, context, exclude)  # clé de cache
        if ck in self._cache:
            return self._cache[ck]
        merged = {}
        for layer, kv in self.stanza_entries(conf, stanza, context, exclude):
            for k, e in kv.items():
                if k in merged:
                    merged[k].overridden.append(e)  # valeur perdante, gardée pour la documentation
                else:
                    r = Resolution(k, e, [], stanza)  # première occurrence = valeur effective
                    r._conf = conf
                    merged[k] = r
        self._cache[ck] = merged
        return merged

    def all_stanzas(self, conf):
        """{stanza: [Layer...]} : toutes les stanzas d'un type de fichier, sur toutes les couches,
        sans filtre d'export (inventaire)."""
        res = {}
        for layer in self.layers("global"):
            cf = layer.conf(conf)
            if cf:
                for st in cf.stanzas:
                    res.setdefault(st, []).append(layer)
        return res

    def conf_files(self, conf):
        """Itère sur tous les fichiers `conf` présents, toutes couches confondues."""
        for layer in self.layers("global"):
            cf = layer.conf(conf)
            if cf:
                yield cf


def load_apps(roots, include_system=None):
    """Charge les apps de une ou plusieurs racines et construit la Config.
    roots : liste de (chemin, étiquette). Chaque sous-dossier contenant default/ ou local/
    est une app. Si plusieurs racines contiennent la même app, la dernière l'emporte.
    include_system : chemin de etc/system pour ajouter system/local et system/default."""
    apps = {}
    for root, label in roots:
        if not os.path.isdir(root):
            continue  # racine inexistante : ignorée
        for name in sorted(os.listdir(root)):
            p = os.path.join(root, name)
            if not os.path.isdir(p) or name.startswith("."):
                continue  # fichiers et dossiers cachés ignorés
            if os.path.isdir(os.path.join(p, "default")) or os.path.isdir(os.path.join(p, "local")):
                apps[name] = App(name, p, label)
    sys_local = sys_default = None
    if include_system:
        sl = os.path.join(include_system, "local")
        sd = os.path.join(include_system, "default")
        if os.path.isdir(sl):
            sys_local = Layer("system", "local", sl)
        if os.path.isdir(sd):
            sys_default = Layer("system", "default", sd)
    return Config(list(apps.values()), sys_local, sys_default)
