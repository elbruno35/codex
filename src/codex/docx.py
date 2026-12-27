"""Écriture d'un .docx (Office Open XML) en bibliothèque standard — compatible import Word de Confluence.

Un .docx est une archive ZIP contenant des parties XML (WordprocessingML) reliées par des fichiers
de relations (.rels). Ce module génère directement ce XML sous forme de chaînes, sans dépendance
externe (pas de python-docx), pour pouvoir tourner dans le Python embarqué de Splunk.

Unités utilisées dans le XML Word :
- twip (= DXA, « twentieth of a point ») : 1/20 de point, soit 1/1440 de pouce ; tailles de page,
  marges, largeurs de tableaux et de colonnes, espacements de paragraphes ;
- demi-point : tailles de police (w:sz) — 20 = 10 pt ;
- EMU (English Metric Unit) : 1/914400 de pouce ; dimensions des images (DrawingML) ;
- huitième de point : épaisseur des bordures (w:sz des bordures).
"""
import datetime                       # horodatage des propriétés du document (création / modification)
import io                             # tampon mémoire (BytesIO) dans lequel l'archive ZIP est écrite
import re                             # expression régulière des caractères interdits en XML
import struct                         # lecture binaire des dimensions dans l'en-tête PNG
import zipfile                        # création de l'archive .docx (un .docx est un ZIP)
from xml.sax.saxutils import escape   # échappement de &, < et > dans les textes insérés dans le XML

from . import i18n                    # langue courante (w:lang du document)
from .i18n import _                   # traduction des textes visibles

# Format de page en twips : A4 paysage = 297 mm x 210 mm = 16838 x 11906 twips ;
# marge de 720 twips = 0,5 pouce = 1,27 cm sur les quatre côtés.
PAGE_W, PAGE_H, MARGIN = 16838, 11906, 720       # A4 paysage, marges 1,27 cm (twips)
# Largeur utile entre les marges (twips/DXA) : la somme des largeurs de colonnes des tableaux du
# modèle (document.py) vaut cette valeur, pour que chaque tableau occupe toute la largeur.
CONTENT_W = PAGE_W - 2 * MARGIN                   # 15398
# Conversion twips -> EMU : 914400 EMU/pouce ÷ 1440 twips/pouce = 635 EMU par twip.
EMU_PER_TWIP = 635
# Couleur d'accent (hexadécimal RRGGBB, sans « # ») : titres de niveau 1 et filet du sous-titre.
ACCENT = "1D4ED8"
# Couleur de fond des cellules d'en-tête de tableau.
HEAD_FILL = "E8EEF9"
# Fond de la 1re cellule des lignes du tableau des alertes, selon la sévérité affichée.
SEV_FILL = {"Bloquant": "FDE2E2", "Attention": "FEF3C7", "Info": "E0F2FE"}
# Caractères interdits en XML 1.0 : caractères de contrôle (sauf tabulation \x09, saut de ligne \x0a
# et retour chariot \x0d) et les non-caractères U+FFFE / U+FFFF. Présents dans une valeur de .conf,
# ils rendraient le document illisible par Word ; ils sont donc supprimés par x().
_BAD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")

# Déclarations des espaces de noms XML utilisés dans word/document.xml :
# wpc (canevas Word 2010), r (relations, pour référencer les images), w (WordprocessingML : texte,
# paragraphes, tableaux), wp (positionnement des dessins dans le texte), a (DrawingML commun),
# pic (images DrawingML).
W_NS = ('xmlns:wpc="http://schemas.microsoft.com/office/word/2010/wordprocessingCanvas" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"')


def x(s):
    """Prépare un texte pour le XML : None -> "", suppression des caractères interdits, puis
    échappement de &, < et >. Retour : chaîne insérable dans un nœud texte ou un attribut entre guillemets
    (les noms passés en attribut ne contiennent pas de guillemet)."""
    return escape(_BAD.sub("", s or ""))


def run(text, bold=False, mono=False, color=None, size=None, italic=False):
    """Construit un « run » Word (<w:r>) : portion de texte avec une mise en forme homogène.

    text : texte (les « \\n » deviennent des sauts de ligne <w:br/>) ; bold / italic : gras / italique ;
    mono : police à chasse fixe Consolas ; color : couleur RRGGBB ; size : taille en demi-points
    (16 = 8 pt). Retour : XML du run.
    """
    # rpr accumule les propriétés de caractère (<w:rPr>) demandées.
    rpr = ""
    if mono:
        # Police appliquée aux trois plages de caractères : ASCII, haut ANSI (accents) et scripts complexes.
        rpr += '<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas" w:cs="Consolas"/>'
    if bold:
        rpr += "<w:b/>"
    if italic:
        rpr += "<w:i/>"
    if color:
        rpr += '<w:color w:val="%s"/>' % color
    if size:
        # w:sz : taille des scripts latins ; w:szCs : taille des scripts complexes (gardée identique).
        rpr += '<w:sz w:val="%d"/><w:szCs w:val="%d"/>' % (size, size)
    # Un <w:t> ne peut pas contenir de saut de ligne : on découpe et on relie les morceaux par <w:br/>.
    parts = (text or "").split("\n")
    # xml:space="preserve" conserve les espaces en début / fin (sinon Word les supprime).
    body = '<w:br/>'.join('<w:t xml:space="preserve">%s</w:t>' % x(p) for p in parts)
    # <w:rPr> n'est émis que s'il y a au moins une propriété (élément vide inutile sinon).
    return "<w:r>%s%s</w:r>" % ("<w:rPr>%s</w:rPr>" % rpr if rpr else "", body)


def para(content, style=None, align=None, spacing_after=None, keep_next=False):
    """Construit un paragraphe Word (<w:p>) autour de runs déjà générés.

    content : XML des runs ; style : identifiant de style (voir STYLES, ex. « Heading1 ») ;
    align : alignement w:jc (« center »…) ; spacing_after : espace après le paragraphe, en twips ;
    keep_next : garder le paragraphe sur la même page que le suivant (image + légende).
    Retour : XML du paragraphe.
    """
    # ppr accumule les propriétés de paragraphe (<w:pPr>), dans l'ordre imposé par le schéma OOXML :
    # pStyle, keepNext, spacing, jc.
    ppr = ""
    if style:
        ppr += '<w:pStyle w:val="%s"/>' % style
    if keep_next:
        ppr += "<w:keepNext/>"
    # Test « is not None » : 0 est une valeur valide (aucun espace après).
    if spacing_after is not None:
        ppr += '<w:spacing w:after="%d"/>' % spacing_after
    if align:
        ppr += '<w:jc w:val="%s"/>' % align
    return "<w:p>%s%s</w:p>" % ("<w:pPr>%s</w:pPr>" % ppr if ppr else "", content)


def cell(content_xml, width, fill=None, header=False):
    """Construit une cellule de tableau (<w:tc>).

    content_xml : XML du contenu (au moins un paragraphe, exigé par Word) ; width : largeur en DXA ;
    fill : couleur de fond RRGGBB ; header : indicateur d'en-tête (non utilisé dans le XML, l'en-tête
    étant porté par la ligne via <w:tblHeader/>). Retour : XML de la cellule.
    """
    # Largeur de cellule explicite en DXA (twips), cohérente avec la grille du tableau.
    tcpr = '<w:tcW w:w="%d" w:type="dxa"/>' % width
    if fill:
        # Trame de fond unie : w:val="clear" (pas de motif), w:fill = couleur de fond.
        tcpr += '<w:shd w:val="clear" w:color="auto" w:fill="%s"/>' % fill
    return "<w:tc><w:tcPr>%s</w:tcPr>%s</w:tc>" % (tcpr, content_xml)


def table(headers, rows, widths, kind=None):
    """Construit un tableau Word avec ligne d'en-tête répétée sur chaque page.

    headers : libellés des colonnes ; rows : liste de lignes (listes de valeurs, None accepté) ;
    widths : largeurs des colonnes en DXA (somme = CONTENT_W en général) ;
    kind : type de tableau qui pilote la mise en forme — « fields » / « summary » (colonnes en chasse
    fixe), « alerts » (fond de la 1re cellule selon la sévérité), None (tableau ordinaire).
    Retour : XML du tableau suivi d'un petit paragraphe d'espacement.
    """
    # Largeur totale du tableau (DXA).
    total = sum(widths)
    # Grille du tableau : une <w:gridCol> par colonne ; indispensable avec une mise en page fixe.
    grid = "".join('<w:gridCol w:w="%d"/>' % w for w in widths)
    # Propriétés du tableau :
    # - tblStyle CodexTable : bordures et marges de cellules définies dans STYLES ;
    # - tblW en DXA : largeur absolue (Confluence et LibreOffice respectent mieux le DXA que le pourcentage) ;
    # - tblLayout fixed : Word n'ajuste pas les colonnes au contenu, les largeurs fournies sont respectées ;
    # - tblLook 04A0 : style conditionnel (1re ligne mise en forme, pas de bandes verticales).
    out = ['<w:tbl><w:tblPr><w:tblStyle w:val="CodexTable"/><w:tblW w:w="%d" w:type="dxa"/>'
           '<w:tblLayout w:type="fixed"/><w:tblLook w:val="04A0" w:firstRow="1" w:lastRow="0" w:firstColumn="0" '
           'w:lastColumn="0" w:noHBand="0" w:noVBand="1"/></w:tblPr><w:tblGrid>%s</w:tblGrid>' % (total, grid)]
    # Cellules d'en-tête : texte gras 8,5 pt (17 demi-points), couleur foncée, fond HEAD_FILL.
    hdr = "".join(cell(para(run(h, bold=True, size=17, color="0F172A"), "TableText"), w, HEAD_FILL, True)
                  for h, w in zip(headers, widths))
    # Ligne d'en-tête : tblHeader la répète en haut de chaque page ; cantSplit empêche de la couper.
    out.append('<w:tr><w:trPr><w:tblHeader/><w:cantSplit/></w:trPr>%s</w:tr>' % hdr)
    # Indices (0-based) des colonnes affichées en Consolas selon le type de tableau
    # (mêmes règles que export.MONO_COLS pour le HTML).
    mono_cols = set()
    if kind == "fields":
        # Tableau des champs : Champ, Configuration, Champ(s) source.
        mono_cols = {0, 3, 4}
    elif kind == "summary":
        # Tableau récapitulatif : Sourcetype, Champ, Configuration.
        mono_cols = {0, 1, 3}
    elif kind is None:
        mono_cols = set()
    # Lignes de données.
    for i, r in enumerate(rows):
        cells = []
        fill = None
        if kind == "alerts":
            # Couleur de fond de la sévérité (1re colonne) ; None si libellé inconnu.
            # Libellé éventuellement traduit : on revient au libellé français, clé de SEV_FILL.
            fill = SEV_FILL.get(_sev_key(r[0]))
        for j, (v, w) in enumerate(zip(r, widths)):
            # Chasse fixe : colonnes de mono_cols, ou 2e colonne d'un tableau ordinaire à 5 colonnes dont
            # l'en-tête commence par « Valeur » (tableau « Directives effectives » : valeurs de props.conf).
            mono = j in mono_cols or (kind is None and j in (1,) and len(headers) == 5 and
                                      (headers[1].startswith("Valeur") or headers[1] == _("Valeur effective")))
            # None -> cellule vide ; les autres valeurs sont converties en texte.
            txt = "" if v is None else str(v)
            # Texte 8 pt (16 demi-points) ; 1re colonne en gras pour les tableaux « fields » et « alerts » ;
            # le fond de sévérité ne s'applique qu'à la 1re cellule de la ligne.
            cells.append(cell(para(run(txt, bold=(j == 0 and kind in ("fields", "alerts")), mono=mono, size=16),
                                   "TableText"), w, fill if j == 0 else None))
        # cantSplit : une ligne n'est jamais coupée entre deux pages.
        out.append("<w:tr><w:trPr><w:cantSplit/></w:trPr>%s</w:tr>" % "".join(cells))
    out.append("</w:tbl>")
    # Paragraphe vide après le tableau (espace de 60 twips = 3 pt) : sépare deux tableaux consécutifs,
    # que Word fusionnerait sinon en un seul.
    return "".join(out) + para("", spacing_after=60)


def _sev_key(label):
    """Libellé français d'une sévérité (clé de SEV_FILL) à partir du libellé affiché, éventuellement traduit."""
    from .document import sev_key  # import local : document importe diagram, inutile au chargement de docx
    return sev_key(label)


def png_size(data):
    """Dimensions (largeur, hauteur) en pixels d'une image PNG, ou None si ce n'est pas un PNG."""
    # Signature PNG sur les 8 premiers octets.
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    # Le premier bloc est IHDR : largeur et hauteur en entiers 32 bits big-endian aux octets 16 à 23
    # (8 signature + 4 longueur + 4 type « IHDR »).
    w, h = struct.unpack(">II", data[16:24])
    return w, h


def image(rid, idx, name, w_px, h_px, max_w_twips=CONTENT_W, max_h_twips=PAGE_H - 2 * MARGIN - 900):
    """Construit le run d'une image en ligne (DrawingML <wp:inline>).

    rid : identifiant de relation vers le fichier word/media/… ; idx : identifiant numérique unique du
    dessin ; name : nom affiché ; w_px / h_px : taille souhaitée en pixels du canevas (96 dpi) ;
    max_w_twips / max_h_twips : boîte maximale en twips — largeur utile, et hauteur utile moins
    900 twips (≈ 1,6 cm) réservés à la légende sous l'image.
    Retour : XML du run contenant l'image, réduite si nécessaire en conservant ses proportions.
    """
    # 1 px du canevas = 1/96 pouce = 15 twips
    tw, th = w_px * 15.0, h_px * 15.0
    # Facteur de réduction pour tenir dans la boîte maximale ; plafonné à 1 (jamais d'agrandissement).
    k = min(1.0, max_w_twips / tw, max_h_twips / th)
    # Dimensions finales converties en EMU (unité exigée par DrawingML).
    cx, cy = int(tw * k * EMU_PER_TWIP), int(th * k * EMU_PER_TWIP)
    # Structure DrawingML d'une image en ligne :
    # - wp:inline : image dans le flux du texte (pas flottante), sans marge (dist* = 0) ;
    # - wp:extent : taille affichée (EMU) ; wp:docPr : identifiant et nom du dessin ;
    # - a:graphicFrameLocks noChangeAspect : verrouille les proportions lors d'un redimensionnement ;
    # - pic:pic : image ; a:blip r:embed : référence (rid) au fichier PNG du paquet ;
    # - a:stretch/a:fillRect : l'image remplit son cadre ; a:xfrm : position (0,0) et taille ;
    # - a:prstGeom rect : forme rectangulaire.
    return ('<w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="%d" cy="%d"/>'
            '<wp:docPr id="%d" name="%s"/><wp:cNvGraphicFramePr><a:graphicFrameLocks noChangeAspect="1"/>'
            '</wp:cNvGraphicFramePr><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            '<pic:pic><pic:nvPicPr><pic:cNvPr id="%d" name="%s"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill>'
            '<a:blip r:embed="%s"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill><pic:spPr><a:xfrm><a:off x="0" y="0"/>'
            '<a:ext cx="%d" cy="%d"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic>'
            '</a:graphicData></a:graphic></wp:inline></w:drawing></w:r>') % (cx, cy, idx, x(name), idx, x(name), rid, cx, cy)


# Partie word/styles.xml : définition des styles référencés par para() et table().
# - docDefaults : police Calibri 10 pt (sz 20 demi-points), langue __LANG__ = fr-FR ou en-US (correcteur, césure),
#   6 pt après chaque paragraphe (after 120 twips) et interligne 1,1 (line 264 / 240, lineRule auto) ;
# - Normal : style par défaut, texte gris-bleu foncé ;
# - Title : 26 pt gras ; Subtitle : 12 pt gris, filet bas couleur d'accent (sz 12 = 1,5 pt, space 6 pt) ;
# - Heading1/2/3 : 17 / 13,5 / 11 pt gras, keepNext (titre jamais isolé en bas de page) ; outlineLvl
#   0/1/2 alimente le plan du document et la hiérarchie des titres à l'import Confluence ;
# - Caption : légende 8,5 pt italique grise ; TableText : texte de cellule 8 pt sans espace après,
#   interligne simple (line 240) ;
# - ListBullet : paragraphe de liste lié à la numérotation numId 1 (puces, voir NUMBERING) ;
# - TableNormal : style de tableau par défaut (marges gauche/droite 108 twips) ;
# - CodexTable : bordures fines (sz 4 = 0,5 pt) gris clair, extérieures plus marquées qu'intérieures,
#   marges de cellule 50 twips (haut/bas) et 90 twips (gauche/droite).
# Le %(acc)s est remplacé par la couleur d'accent ACCENT via l'opérateur %.
STYLES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri" w:eastAsia="Calibri"/>
<w:sz w:val="20"/><w:szCs w:val="20"/><w:lang w:val="__LANG__"/></w:rPr></w:rPrDefault>
<w:pPrDefault><w:pPr><w:spacing w:after="120" w:line="264" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/>
<w:rPr><w:color w:val="1E293B"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>
<w:pPr><w:spacing w:after="60"/></w:pPr><w:rPr><w:b/><w:color w:val="0F172A"/><w:sz w:val="52"/><w:szCs w:val="52"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Subtitle"><w:name w:val="Subtitle"/><w:basedOn w:val="Normal"/><w:qFormat/>
<w:pPr><w:pBdr><w:bottom w:val="single" w:sz="12" w:space="6" w:color="%(acc)s"/></w:pBdr><w:spacing w:after="240"/></w:pPr>
<w:rPr><w:color w:val="475569"/><w:sz w:val="24"/><w:szCs w:val="24"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>
<w:pPr><w:keepNext/><w:spacing w:before="360" w:after="120"/><w:outlineLvl w:val="0"/></w:pPr>
<w:rPr><w:b/><w:color w:val="%(acc)s"/><w:sz w:val="34"/><w:szCs w:val="34"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>
<w:pPr><w:keepNext/><w:spacing w:before="280" w:after="100"/><w:outlineLvl w:val="1"/></w:pPr>
<w:rPr><w:b/><w:color w:val="0F172A"/><w:sz w:val="27"/><w:szCs w:val="27"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading3"><w:name w:val="heading 3"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>
<w:pPr><w:keepNext/><w:spacing w:before="200" w:after="80"/><w:outlineLvl w:val="2"/></w:pPr>
<w:rPr><w:b/><w:color w:val="334155"/><w:sz w:val="22"/><w:szCs w:val="22"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading4"><w:name w:val="heading 4"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>
<w:pPr><w:keepNext/><w:spacing w:before="160" w:after="60"/><w:outlineLvl w:val="3"/></w:pPr>
<w:rPr><w:b/><w:i/><w:color w:val="475569"/><w:sz w:val="20"/><w:szCs w:val="20"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Caption"><w:name w:val="caption"/><w:basedOn w:val="Normal"/><w:qFormat/>
<w:pPr><w:spacing w:before="40" w:after="200"/></w:pPr><w:rPr><w:i/><w:color w:val="64748B"/><w:sz w:val="17"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="TableText"><w:name w:val="Table Text"/><w:basedOn w:val="Normal"/>
<w:pPr><w:spacing w:after="0" w:line="240" w:lineRule="auto"/></w:pPr><w:rPr><w:sz w:val="16"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="ListBullet"><w:name w:val="List Bullet"/><w:basedOn w:val="Normal"/>
<w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr><w:spacing w:after="60"/></w:pPr></w:style>
<w:style w:type="table" w:default="1" w:styleId="TableNormal"><w:name w:val="Normal Table"/><w:tblPr><w:tblInd w:w="0" w:type="dxa"/>
<w:tblCellMar><w:top w:w="0" w:type="dxa"/><w:left w:w="108" w:type="dxa"/><w:bottom w:w="0" w:type="dxa"/><w:right w:w="108" w:type="dxa"/></w:tblCellMar></w:tblPr></w:style>
<w:style w:type="table" w:styleId="CodexTable"><w:name w:val="Codex Table"/><w:basedOn w:val="TableNormal"/><w:tblPr>
<w:tblBorders><w:top w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/><w:left w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>
<w:bottom w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/><w:right w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>
<w:insideH w:val="single" w:sz="4" w:space="0" w:color="E2E8F0"/><w:insideV w:val="single" w:sz="4" w:space="0" w:color="E2E8F0"/></w:tblBorders>
<w:tblCellMar><w:top w:w="50" w:type="dxa"/><w:left w:w="90" w:type="dxa"/><w:bottom w:w="50" w:type="dxa"/><w:right w:w="90" w:type="dxa"/></w:tblCellMar></w:tblPr></w:style>
</w:styles>""" % {"acc": ACCENT}

# Partie word/numbering.xml : définition des puces utilisées par le style ListBullet.
# - abstractNum 0 : modèle de liste ; niveau 0 à puce « • » ; retrait gauche 360 twips (0,25 pouce)
#   avec retrait négatif de 270 twips pour la première ligne (la puce dépasse à gauche du texte) ;
# - num 1 : instance concrète référencée par <w:numId w:val="1"/> dans ListBullet.
NUMBERING = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:abstractNum w:abstractNumId="0"><w:multiLevelType w:val="hybridMultilevel"/><w:lvl w:ilvl="0"><w:start w:val="1"/>
<w:numFmt w:val="bullet"/><w:lvlText w:val="•"/><w:lvlJc w:val="left"/><w:pPr><w:ind w:left="360" w:hanging="270"/></w:pPr></w:lvl></w:abstractNum>
<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num></w:numbering>"""


def build_docx(blocks, images, title="Documentation"):
    """Assemble le fichier .docx complet.

    blocks : modèle de document.build (liste de tuples dont le 1er élément est le type de bloc) ;
    images : {id de figure: octets PNG} ; title : titre enregistré dans les propriétés du document.
    Retour : les octets du .docx (archive ZIP).
    """
    body = []     # fragments XML du corps du document, dans l'ordre
    rels = []     # relations supplémentaires vers les images (word/_rels/document.xml.rels)
    media = []    # (nom de fichier, octets PNG) à écrire dans word/media/
    img_idx = 1   # compteur d'images : sert aux identifiants de relation, de dessin et aux noms de fichiers
    # Traduction de chaque bloc du modèle en XML WordprocessingML.
    for b in blocks:
        k = b[0]
        if k == "title":
            body.append(para(run(b[1]), "Title"))
        elif k == "subtitle":
            body.append(para(run(b[1]), "Subtitle"))
        elif k in ("h1", "h2", "h3", "h4"):
            # « h2 » -> style « Heading2 » : le chiffre du type de bloc donne le niveau de titre.
            body.append(para(run(b[1]), "Heading" + k[1]))
        elif k == "p":
            body.append(para(run(b[1])))
        elif k == "bullets":
            # Un paragraphe de style ListBullet par élément de la liste.
            for it in b[1]:
                body.append(para(run(it), "ListBullet"))
        elif k in ("meta", "kpis"):
            # Tableau clé / valeur : 1re colonne de 3600 twips (2,5 pouces), la 2e prend le reste.
            rows = [[a, v] for a, v in b[1]]
            w = [3600, CONTENT_W - 3600] if k == "meta" else [3600, CONTENT_W - 3600]
            body.append(_kv_table(rows, w))
        elif k == "table":
            # Bloc ("table", en-têtes, lignes, largeurs DXA[, kind]) ; kind est optionnel.
            _k, headers, rows, widths = b[:4]  # _k : type de bloc (pas « _ », réservé à la traduction)
            kind = b[4] if len(b) > 4 else None
            body.append(table(headers, rows, widths, kind))
        elif k == "figure":
            # Bloc ("figure", id, légende, largeur, hauteur du canevas en pixels).
            _k, fid, caption, w, h = b
            data = images.get(fid)
            # L'image n'est intégrée que si un PNG valide a été fourni pour cette figure.
            if data and png_size(data):
                rid = "rIdImg%d" % img_idx    # identifiant de relation, référencé par a:blip r:embed
                fn = "image%d.png" % img_idx  # nom du fichier dans word/media/
                media.append((fn, data))
                # Relation de type « image » du document principal vers le fichier media/imageN.png.
                rels.append('<Relationship Id="%s" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
                            'Target="media/%s"/>' % (rid, fn))
                pw, ph = png_size(data)
                # Le PNG est rendu à une échelle supérieure (ex. ×2) : ratio = pixels PNG / pixels canevas.
                # Diviser par ce ratio ramène l'image à la taille du canevas, sur laquelle image() raisonne.
                ratio = float(pw) / max(1, w)
                # Image centrée, sans espace après, et liée au paragraphe suivant (sa légende).
                body.append(para(image(rid, img_idx, fid, pw / ratio, ph / ratio), align="center", keep_next=True,
                                 spacing_after=0))
                img_idx += 1
            else:
                # Pas de PNG (Pillow absent, rendu navigateur échoué) : avertissement en italique orangé.
                body.append(para(run(_("[Schéma non intégré : rendu PNG indisponible. Voir l'export HTML.]"),
                                     italic=True, color="B45309")))
            # Légende centrée sous l'image (ou sous le message), dans tous les cas.
            body.append(para(run(caption), "Caption", align="center"))
    # Propriétés de section (dernier enfant de <w:body>) : page A4 en orientation paysage (w:w > w:h),
    # quatre marges de MARGIN twips, en-tête et pied de page à 400 twips du bord, pas de reliure.
    sect = ('<w:sectPr><w:pgSz w:w="%d" w:h="%d" w:orient="landscape"/><w:pgMar w:top="%d" w:right="%d" '
            'w:bottom="%d" w:left="%d" w:header="400" w:footer="400" w:gutter="0"/></w:sectPr>') % (
        PAGE_W, PAGE_H, MARGIN, MARGIN, MARGIN, MARGIN)
    # Partie principale word/document.xml : espaces de noms, corps, puis propriétés de section.
    doc = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<w:document %s><w:body>%s%s</w:body></w:document>'
           % (W_NS, "".join(body), sect))
    # Date courante UTC au format W3CDTF (ISO 8601) attendu dans docProps/core.xml.
    now = datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    # L'archive est construite en mémoire, puis ses octets sont renvoyés.
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        # [Content_Types].xml : type MIME de chaque partie du paquet — par extension (rels, xml, png)
        # ou par partie explicite (document principal, styles, numérotation, propriétés).
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/>'
                   '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                   '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
                   '<Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/>'
                   '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
                   '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>'
                   '</Types>')
        # _rels/.rels : relations du paquet — document principal, propriétés de base et étendues.
        z.writestr("_rels/.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
                   '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
                   '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>'
                   '</Relationships>')
        # word/_rels/document.xml.rels : relations du document principal — styles, numérotation et images.
        z.writestr("word/_rels/document.xml.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rIdStyles" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
                   '<Relationship Id="rIdNum" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering" Target="numbering.xml"/>'
                   + "".join(rels) + '</Relationships>')
        # Parties de contenu : corps, styles et numérotation.
        z.writestr("word/document.xml", doc)
        # Langue du document (correcteur, césure) : fr-FR ou en-US selon la langue courante.
        z.writestr("word/styles.xml", STYLES.replace("__LANG__", "en-US" if i18n.get_lang() == "en" else "fr-FR"))
        z.writestr("word/numbering.xml", NUMBERING)
        # Fichiers PNG des schémas, référencés par les relations rIdImgN.
        for fn, data in media:
            z.writestr("word/media/" + fn, data)
        # docProps/core.xml : propriétés Dublin Core — titre, auteur « codex », dates de création/modif.
        z.writestr("docProps/core.xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
                   'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
                   'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><dc:title>%s</dc:title><dc:creator>codex</dc:creator>'
                   '<dcterms:created xsi:type="dcterms:W3CDTF">%s</dcterms:created>'
                   '<dcterms:modified xsi:type="dcterms:W3CDTF">%s</dcterms:modified></cp:coreProperties>' % (x(title), now, now))
        # docProps/app.xml : propriétés étendues — nom de l'application productrice.
        z.writestr("docProps/app.xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
                   '<Application>codex</Application></Properties>')
    return buf.getvalue()


def _kv_table(rows, widths):
    """Tableau clé / valeur sans ligne d'en-tête (cartouche « meta », indicateurs « kpis »).

    rows : [[libellé, valeur]] ; widths : [largeur libellé, largeur valeur] en DXA.
    Retour : XML du tableau suivi d'un paragraphe d'espacement.
    """
    # Même style, largeur absolue en DXA et mise en page fixe que table(), avec sa grille de colonnes.
    out = ['<w:tbl><w:tblPr><w:tblStyle w:val="CodexTable"/><w:tblW w:w="%d" w:type="dxa"/><w:tblLayout w:type="fixed"/>'
           '</w:tblPr><w:tblGrid>%s</w:tblGrid>' % (sum(widths), "".join('<w:gridCol w:w="%d"/>' % w for w in widths))]
    for k, v in rows:
        # Libellé en gras 9 pt (18 demi-points) sur fond gris clair ; valeur en 9 pt sans fond.
        out.append("<w:tr>%s%s</w:tr>" % (cell(para(run(k, bold=True, size=18), "TableText"), widths[0], "F1F5F9"),
                                         cell(para(run(v, size=18), "TableText"), widths[1])))
    out.append("</w:tbl>")
    # Paragraphe vide de 60 twips : évite la fusion avec un tableau suivant.
    return "".join(out) + para("", spacing_after=60)
