"""Exports d'une technologie : .docx (import Word Confluence), HTML autonome, JSON.

Tous les exports partent du même modèle de document (document.build) : une liste de blocs
(titre, paragraphes, tableaux, figures…) et un dictionnaire de figures (canevas de diagram).
Ce module ne fait que traduire ces blocs dans chaque format de sortie.
"""
import base64  # décodage des images PNG reçues du navigateur en data URI base64
import json    # sérialisation de l'export JSON
import re      # nettoyage des noms de fichiers (safe_name)
from xml.sax.saxutils import escape  # échappement HTML de &, < et > dans les textes insérés

from . import diagram as D           # canevas des schémas : découpage, rendus SVG et PNG
from . import document as DOC        # construction du modèle de document (blocs + figures)
from .docx import build_docx         # écriture du .docx à partir des blocs et des images PNG
from . import i18n                   # langue courante (attribut lang de la page HTML)
from .i18n import _                  # traduction des textes visibles

# Feuille de style CSS embarquée dans l'export HTML (fichier autonome, sans ressource externe).
# Variables : --ink texte, --muted texte secondaire, --line bordures, --acc couleur d'accent (titres),
# --bg fond, --head fond des en-têtes de tableau. Les couleurs reprennent celles du .docx (docx.py).
# table-layout:fixed + <colgroup> : les largeurs de colonnes suivent les proportions du modèle ;
# overflow-wrap:anywhere : coupe les longues regex / chemins au lieu de déborder de la cellule ;
# tr.sev-* : fond de la 1re cellule des lignes d'alerte selon la sévérité (Bloquant / Attention / Info).
CSS = """
:root{--ink:#0F172A;--muted:#475569;--line:#E2E8F0;--acc:#1D4ED8;--bg:#FFFFFF;--head:#E8EEF9}
body{font-family:"Segoe UI",Helvetica,Arial,sans-serif;color:var(--ink);background:var(--bg);margin:0;padding:24px 32px;
line-height:1.45;font-size:14px;max-width:1500px}
h1.title{font-size:30px;margin:0 0 4px}.subtitle{color:var(--muted);border-bottom:3px solid var(--acc);padding-bottom:10px;margin-bottom:20px}
h1{font-size:22px;color:var(--acc);margin:32px 0 10px}h2{font-size:18px;margin:26px 0 8px}h3{font-size:15px;color:#334155;margin:18px 0 6px}h4{font-size:13px;color:#475569;font-style:italic;margin:14px 0 4px}
table{border-collapse:collapse;width:100%;margin:8px 0 16px;font-size:12px;table-layout:fixed}
th,td{border:1px solid var(--line);padding:5px 7px;vertical-align:top;text-align:left;overflow-wrap:anywhere}
th{background:var(--head);font-weight:600}td.mono{font-family:Consolas,Menlo,monospace;font-size:11.5px}
table.kv td:first-child{background:#F1F5F9;font-weight:600;width:22%}
tr.sev-Bloquant td:first-child{background:#FDE2E2}tr.sev-Attention td:first-child{background:#FEF3C7}tr.sev-Info td:first-child{background:#E0F2FE}
figure{margin:12px 0 20px;overflow-x:auto}figure svg{max-width:100%;height:auto}figcaption{color:#64748B;font-style:italic;font-size:12px;text-align:center}
"""

# Colonnes affichées en police à chasse fixe (indices 0-based), selon le « kind » du tableau :
# - fields  : Champ (0), Configuration (3), Champ(s) source (4) du tableau des champs par sourcetype ;
# - summary : Sourcetype (0), Champ (1), Configuration (3) du tableau récapitulatif.
# Mêmes règles que docx.table, pour un rendu homogène entre HTML et Word.
MONO_COLS = {"fields": {0, 3, 4}, "summary": {0, 1, 3}}


def figures_png(figures, scale=2):
    """Rendu PNG des figures via Pillow (utilisé par le script autonome, hors navigateur).

    figures : {id: Canvas} issu de document.build ; scale : facteur de suréchantillonnage
    (2 = image deux fois plus définie que le canevas, pour rester nette une fois réduite dans Word).
    Retour : {id: octets PNG}, ou {} si Pillow n'est pas installé (le .docx affichera alors un
    message à la place des schémas).
    """
    out = {}
    # Sans Pillow, aucun rendu raster possible : on renvoie un dictionnaire vide.
    if not D.pil_available():
        return out
    for fid, cv in figures.items():
        data = D.to_png(cv, scale)
        # to_png peut échouer (renvoie None/b"") : la figure est alors simplement omise.
        if data:
            out[fid] = data
    return out


def to_docx(tech, images=None, source_label=""):
    """Produit le .docx d'une technologie.

    tech : modèle d'une technologie (Analyzer.technology) ; images : {id: octets PNG} déjà rendus
    (typiquement par le navigateur dans l'app Splunk) ; source_label : origine de la configuration
    affichée dans le cartouche. Retour : octets du fichier .docx.
    """
    # sliced=True : les grands schémas sont découpés en parties qui tiennent sur une page A4 paysage.
    blocks, figures = DOC.build(tech, source_label=source_label, sliced=True)
    # Copie défensive : on ne modifie pas le dictionnaire fourni par l'appelant.
    imgs = dict(images or {})
    # Aucune image fournie (exécution en script) : rendu PNG local via Pillow si disponible.
    if not imgs:
        imgs = figures_png(figures)
    # Le nom de la technologie sert de titre aux propriétés du document (docProps/core.xml).
    return build_docx(blocks, imgs, tech["name"])


def figures_svg(tech, sliced=False):
    """Schémas SVG d'une technologie, pour un rendu PNG côté navigateur.

    sliced=True : découpés en pages pour l'export Word (mêmes identifiants que dans to_docx).
    Retour : {id: {"svg": texte SVG, "w": largeur, "h": hauteur visible}} — la hauteur est celle de la
    vue (vh) pour une partie découpée, sinon la hauteur totale du canevas.
    """
    # Seules les figures servent ici ; les blocs sont ignorés.
    blocks, figures = DOC.build(tech, sliced=sliced)
    return dict((fid, {"svg": D.to_svg(cv), "w": cv.w, "h": cv.vh if cv.vh is not None else cv.h})
                for fid, cv in figures.items())


def to_html(tech, source_label=""):
    """Produit une page HTML autonome (CSS et schémas SVG intégrés) pour une technologie.

    Les schémas ne sont pas découpés (le navigateur défile horizontalement si besoin).
    Retour : texte HTML complet.
    """
    blocks, figures = DOC.build(tech, source_label=source_label)
    return blocks_to_html(blocks, figures, _("%s — traitement des logs") % tech["name"])


def blocks_to_html(blocks, figures, title):
    """Page HTML autonome à partir d'une liste de blocs de document (titre de l'onglet : title)."""
    # En-tête du document : encodage UTF-8, viewport mobile, titre de l'onglet et feuille de style inline.
    # Attribut lang selon la langue courante.
    out = ['<!DOCTYPE html><html lang="%s"><head><meta charset="utf-8"><meta name="viewport" '
           'content="width=device-width,initial-scale=1"><title>%s</title><style>%s</style></head><body>'
           % (i18n.get_lang(), escape(title), CSS)]
    # Traduction de chaque bloc du modèle en HTML ; b[0] est le type de bloc.
    for b in blocks:
        k = b[0]
        if k == "title":
            # Titre principal du document (classe dédiée pour une taille plus grande que les h1 de section).
            out.append('<h1 class="title">%s</h1>' % escape(b[1]))
        elif k == "subtitle":
            out.append('<div class="subtitle">%s</div>' % escape(b[1]))
        elif k in ("h1", "h2", "h3", "h4"):
            # Le type de bloc est directement le nom de la balise HTML de titre.
            out.append("<%s>%s</%s>" % (k, escape(b[1]), k))
        elif k == "p":
            out.append("<p>%s</p>" % escape(b[1]))
        elif k == "bullets":
            # b[1] : liste de textes, un <li> par élément.
            out.append("<ul>%s</ul>" % "".join("<li>%s</li>" % escape(i) for i in b[1]))
        elif k in ("meta", "kpis"):
            # Tableau clé / valeur à deux colonnes (cartouche, indicateurs) : b[1] = [(libellé, valeur)].
            out.append('<table class="kv">%s</table>' % "".join(
                "<tr><td>%s</td><td>%s</td></tr>" % (escape(a), escape(v)) for a, v in b[1]))
        elif k == "table":
            # Bloc ("table", en-têtes, lignes, largeurs en DXA[, kind]) ; kind est optionnel.
            _k, headers, rows, widths = b[:4]  # _k : type de bloc (pas « _ », réservé à la traduction)
            kind = b[4] if len(b) > 4 else None
            # Les largeurs DXA (pensées pour Word) sont converties en pourcentages de la largeur totale.
            tot = float(sum(widths))
            cols = "".join('<col style="width:%.1f%%">' % (100 * w / tot) for w in widths)
            mono = MONO_COLS.get(kind, set())
            body = []
            for r in rows:
                # Tableau des alertes : la classe de ligne porte la sévérité (1re colonne) pour la couleur.
                # Classe toujours fondée sur le libellé français (CSS sev-Bloquant…), même si le libellé est traduit.
                cls = ' class="sev-%s"' % DOC.sev_key(r[0]) if kind == "alerts" else ""
                # Chaque valeur : None -> vide, échappée, retours à la ligne convertis en <br>.
                body.append("<tr%s>%s</tr>" % (cls, "".join(
                    '<td%s>%s</td>' % (' class="mono"' if j in mono else "", escape("" if v is None else str(v)).replace("\n", "<br>"))
                    for j, v in enumerate(r))))
            out.append("<table><colgroup>%s</colgroup><thead><tr>%s</tr></thead><tbody>%s</tbody></table>" % (
                cols, "".join("<th>%s</th>" % escape(h) for h in headers), "".join(body)))
        elif k == "figure":
            # Bloc ("figure", id, légende, largeur, hauteur) : SVG inséré tel quel, puis sa légende.
            _k, fid, caption, w, h = b
            out.append("<figure>%s<figcaption>%s</figcaption></figure>" % (D.to_svg(figures[fid]), escape(caption)))
    out.append("</body></html>")
    return "\n".join(out)


def metrics_html(doc, source_label=""):
    """Page HTML autonome de la documentation d'un TA métrique (metrics.doc_for_app)."""
    from . import metrics as M
    return blocks_to_html(M.build_blocks(doc, source_label=source_label), {}, _("%s — métriques") % doc["app"])


def metrics_docx(doc, source_label=""):
    """Fichier .docx de la documentation d'un TA métrique (metrics.doc_for_app)."""
    from . import metrics as M
    return build_docx(M.build_blocks(doc, source_label=source_label), {}, _("%s — métriques") % doc["app"])


def to_json(tech):
    """Sérialise le modèle d'une technologie en JSON lisible (indentation 1, accents conservés)."""
    def clean(o):
        """Rend l'objet sérialisable : retire les clés « resolution » (détails internes de précédence,
        volumineux), convertit tuples en listes et ensembles en listes triées (sortie déterministe)."""
        if isinstance(o, dict):
            return dict((k, clean(v)) for k, v in o.items() if k != "resolution")
        if isinstance(o, (list, tuple)):
            return [clean(v) for v in o]
        if isinstance(o, set):
            return sorted(o)
        # Types scalaires (str, int, bool, None…) : renvoyés tels quels.
        return o
    return json.dumps(clean(tech), ensure_ascii=False, indent=1)


def safe_name(s):
    """Nom de fichier sûr : toute suite de caractères hors lettres/chiffres/_/- devient « _ » ;
    les « _ » en bord sont retirés ; « technologie » si le résultat est vide."""
    return re.sub(r"[^\w\-]+", "_", s).strip("_") or "technologie"


def decode_images(payload):
    """Décode les images envoyées par le navigateur : {id: 'data:image/png;base64,...'} -> {id: bytes}.

    Accepte aussi du base64 brut (sans préfixe data:). Les entrées non décodables sont ignorées.
    """
    out = {}
    for k, v in (payload or {}).items():
        # Data URI : on ne garde que la partie après la première virgule (les données base64).
        if isinstance(v, str) and "," in v:
            v = v.split(",", 1)[1]
        try:
            out[k] = base64.b64decode(v)
        except Exception:
            # Base64 invalide ou type inattendu : l'image est ignorée (le .docx affichera un message).
            continue
    return out
