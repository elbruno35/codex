"""Schémas du cheminement des logs : modèle de dessin + rendus SVG (pur Python) et PNG (Pillow optionnel).

Organisation du module :
- outils de texte (estimation de largeur, troncature, retour à la ligne) sans dépendance graphique ;
- Canvas : liste d'opérations de dessin (rectangles, textes, polylignes) indépendante du format de sortie ;
- découpage d'un Canvas en tranches de page (slices) puis rendus SVG (to_svg) et PNG (to_png) ;
- constructeurs de schémas : macro (vue globale d'une technologie, une zone par index),
  chain_detail (pipeline d'indexation pas à pas d'un sourcetype) et search_strip (bande « recherche »).

Toutes les coordonnées et tailles sont en pixels logiques (unités SVG) ; le PNG les multiplie par un facteur
d'échelle. L'axe y est orienté vers le bas et les textes sont positionnés sur leur ligne de base.
"""
import io   # tampon mémoire pour produire les octets du PNG
import re   # découpage du texte en mots/espaces et nettoyage du libellé des modes de collecte
from xml.sax.saxutils import escape  # échappement XML (&, <, >) des textes insérés dans le SVG

from .i18n import _  # traduction des textes affichés dans les schémas (français / anglais)

# Familles de polices déclarées dans le SVG (liste de repli CSS : la première disponible est utilisée).
FONT = "Segoe UI, Helvetica Neue, Arial, sans-serif"
# Police à chasse fixe pour les valeurs techniques (regex, FORMAT, SEDCMD…).
MONO = "Consolas, Menlo, monospace"

# Palette : un ton par étape du pipeline
# - couleurs simples : encre du texte (ink), texte secondaire (muted), flèches (line), grille, fond (bg) ;
# - tons d'étape : tuple (couleur de trait/accent, couleur de remplissage clair) utilisé par les boîtes.
C = {
    "ink": "#0F172A", "muted": "#475569", "line": "#94A3B8", "grid": "#E2E8F0", "bg": "#FFFFFF",
    "collect": ("#334155", "#F1F5F9"),  # collecte (relais, inputs) : ardoise
    "parse": ("#1D4ED8", "#EFF6FF"),    # entrée et parsing : bleu
    "index": ("#6D28D9", "#F5F3FF"),    # indexation : violet
    "search": ("#0F766E", "#F0FDFA"),   # sourcetype final / recherche : vert d'eau
    "cim": ("#B45309", "#FFFBEB"),      # data models CIM : ambre
    "drop": ("#B91C1C", "#FEF2F2"),     # suppression (nullQueue) et erreurs : rouge
    "foreign": ("#64748B", "#F8FAFC"),  # éléments d'une autre technologie ou non résolus : gris
}


# Couleurs des cheminements (schéma macro) : une couleur par collecte / entrée, pour suivre chaque flux de bout
# en bout. Teintes franches, lisibles sur fond blanc, sans gris (réservé aux tronçons communs à plusieurs flux).
PATH_COLORS = ["#2563EB", "#DC2626", "#16A34A", "#9333EA", "#EA580C", "#0891B2", "#DB2777", "#65A30D",
               "#CA8A04", "#4F46E5", "#0D9488", "#C026D3", "#B45309", "#0284C7", "#E11D48", "#7C3AED"]
# Couleur neutre des tronçons où plusieurs cheminements se confondent (boîte ou sourcetype partagés).
NEUTRAL = "#94A3B8"


def path_color(i):
    """Couleur du i-ème cheminement : palette fixe, puis teintes calculées (angle d'or) au-delà de 16 flux,
    pour que chaque cheminement garde une couleur distincte quel que soit leur nombre."""
    if i < len(PATH_COLORS):
        return PATH_COLORS[i]
    import colorsys  # import local : seulement utile au-delà de la palette fixe
    hue = (i * 0.618033988749895) % 1.0  # répartition régulière des teintes (suite de l'angle d'or)
    r, g, b = colorsys.hls_to_rgb(hue, 0.42, 0.75)  # luminosité moyenne, saturation forte : jamais grisâtre
    return "#%02X%02X%02X" % (int(r * 255), int(g * 255), int(b * 255))


def text_width(s, size, mono=False):
    """Estime la largeur en pixels du texte s rendu en taille size (px), sans moteur de polices.

    Chaque caractère reçoit une largeur en fraction de la taille de police (em) selon sa classe,
    approximation suffisante pour dimensionner les boîtes du SVG. mono=True : chasse fixe de 0,60 em.
    """
    w = 0.0  # largeur cumulée, en em
    for ch in s:
        if mono:
            w += 0.60  # police à chasse fixe : tous les glyphes ont la même largeur
        elif ch in "il.,:;|!'`":
            w += 0.28  # glyphes étroits
        elif ch in "mwMW@%":
            w += 0.85  # glyphes larges
        elif ch.isupper() or ch.isdigit():
            w += 0.64  # majuscules et chiffres, plus larges que les minuscules
        else:
            w += 0.54  # minuscule « moyenne » (et tout autre caractère)
    return w * size  # conversion em → pixels


def fit(s, width, size, mono=False):
    """Tronque s (avec « … ») pour qu'il tienne sur une ligne de width pixels ; retourne le texte ajusté."""
    s = s or ""  # tolère None
    width = width / 1.12  # marge : les polices réelles (PNG) sont plus larges que l'estimation
    if text_width(s, size, mono) <= width:
        return s  # tient déjà : texte inchangé
    # Retire un caractère à la fois jusqu'à ce que le texte suivi de l'ellipse tienne.
    while s and text_width(s + "…", size, mono) > width:
        s = s[:-1]
    return s + "…"


def wrap(s, width, size, mono=False):
    """Découpe un texte en lignes tenant dans width (coupure aux espaces, puis dans les mots longs :
    une regex n'est jamais tronquée, elle passe à la ligne).

    Les sauts de ligne explicites (« \\n ») sont conservés comme débuts de paragraphe.
    Retour : liste de lignes (au moins une, éventuellement vide).
    """
    width = width / 1.12  # même marge de sécurité que fit()
    out = []
    for para in (s or "").split("\n"):
        cur = ""  # ligne en cours de construction
        # Le groupe capturant conserve les espaces comme éléments : on recolle le texte à l'identique.
        for word in re.split(r"(\s+)", para):
            if not word:
                continue  # re.split produit des chaînes vides en bord de texte
            cand = cur + word
            if text_width(cand, size, mono) <= width:
                cur = cand  # le mot tient sur la ligne courante
                continue
            # Le mot déborde : on clôt la ligne courante (si elle contient autre chose que des espaces)…
            if cur.strip():
                out.append(cur.rstrip())
            # … et on commence une nouvelle ligne avec ce mot, sans ses espaces de tête.
            cur = word.lstrip()
            # Mot plus long qu'une ligne entière (regex, chemin…) : on le coupe en morceaux.
            while text_width(cur, size, mono) > width:
                n = max(1, len(cur))
                # Cherche le plus long préfixe qui tient (au moins 1 caractère pour garantir la progression).
                while n > 1 and text_width(cur[:n], size, mono) > width:
                    n -= 1
                out.append(cur[:n])
                cur = cur[n:]
        # Fin de paragraphe : on émet le reste, ou une ligne vide si rien n'a encore été produit.
        if cur.strip() or not out:
            out.append(cur.rstrip())
    return out


class Canvas(object):
    """Surface de dessin abstraite : enregistre des opérations, rendues ensuite en SVG ou en PNG.

    Chaque opération est un tuple dont le premier élément est le type :
    - ("rect", x, y, w, h, fill, stroke, épaisseur, rayon, pointillés)
    - ("text", x, y, texte, taille, couleur, graisse, ancrage, mono)
    - ("line", points, couleur, épaisseur, flèche, pointillés)
    Une « vue » (voir view()) partage la liste d'opérations mais n'en montre qu'une bande verticale.
    """

    def __init__(self, width, height, title=""):
        """width, height : dimensions en pixels ; title : titre (libellé accessible du SVG, nom des pages)."""
        self.w = width
        self.h = height      # hauteur totale ; souvent recalculée par l'appelant une fois le schéma construit
        self.title = title
        self.ops = []        # opérations de dessin, dans l'ordre de peinture (les suivantes recouvrent)
        self.vy = 0          # origine verticale de la vue (découpage en pages)
        self.vh = None       # hauteur de la vue (None = tout)

    def view(self, y0, y1, title=None):
        """Retourne une vue sur la bande [y0, y1[ du schéma (liste d'opérations partagée, non copiée)."""
        v = Canvas(self.w, y1 - y0, title or self.title)
        v.ops = self.ops  # partage volontaire : aucune copie des opérations pour chaque page
        v.vy = y0
        v.vh = y1 - y0
        return v

    def box_lines(self, w, title, lines, title_size=13, line_size=10.5, mono_lines=False):
        """Prépare le contenu d'une boîte de largeur w sans la dessiner.

        lines : chaînes, ou tuples (texte, couleur) pour colorer une ligne particulière.
        Retour : (lignes du titre, [(ligne, couleur, mono)], hauteur totale nécessaire en pixels).
        """
        tl = wrap(title, w - 24, title_size)  # 24 px = retrait gauche (14) + marge droite (10)
        out = []
        for ln in lines:
            col, mono = C["muted"], mono_lines  # couleur par défaut : texte secondaire
            if isinstance(ln, tuple):
                ln, col = ln[0], ln[1]  # couleur explicite fournie par l'appelant
            for part in wrap(ln, w - 24, line_size, mono):
                out.append((part, col, mono))
        # Hauteur : marge haute 12 + titre (interligne +4) + détails (interligne +5) + marge basse 10.
        h = 12 + len(tl) * (title_size + 4) + len(out) * (line_size + 5) + 10
        return tl, out, h

    def box_auto(self, x, y, w, tone, title, lines=(), title_size=13, line_size=10.5, mono_lines=False, dash=None,
                 min_h=0, accent=None):
        """Boîte dont la hauteur s'adapte au contenu ; retourne la hauteur.

        x, y : coin supérieur gauche ; w : largeur ; tone : clé de palette C (ex. "parse") ;
        title : titre en gras (retour à la ligne automatique) ; lines : lignes de détail (cf. box_lines) ;
        dash : motif de pointillés SVG (ex. "5 4") ou None ; min_h : hauteur minimale imposée
        (sert à aligner des boîtes voisines sur la même hauteur) ; accent : couleur du liseré gauche à la place
        de celle du ton (couleur du cheminement dans le schéma macro).
        """
        tl, out, h = self.box_lines(w, title, lines, title_size, line_size, mono_lines)
        h = max(h, min_h)
        stroke, fill = C[tone]
        self.rect(x, y, w, h, fill, stroke, 1.4, 8, dash)  # fond et contour arrondi (rayon 8)
        # Liseré coloré de 5 px à gauche : couleur de l'étape, ou du cheminement si accent est fourni.
        self.rect(x, y, 5 if not accent else 7, h, accent or stroke, accent or stroke, 0, 2)
        yy = y + 8 + title_size  # ligne de base du premier titre
        for t in tl:
            self.text(x + 14, yy, t, title_size, C["ink"], "bold")
            yy += title_size + 4
        yy += 2  # petit espace entre titre et détails
        for t, col, mono in out:
            self.text(x + 14, yy, t, line_size, col, mono=mono)
            yy += line_size + 5
        return h

    def rect(self, x, y, w, h, fill="#fff", stroke="#000", sw=1.2, r=8, dash=None):
        """Enregistre un rectangle arrondi (sw : épaisseur du trait en px, 0 = sans trait ; r : rayon)."""
        self.ops.append(("rect", x, y, w, h, fill, stroke, sw, r, dash))

    def text(self, x, y, s, size=12, color=None, weight="normal", anchor="start", mono=False):
        """Enregistre un texte ; (x, y) = point d'ancrage sur la ligne de base.

        anchor : "start" (aligné à gauche), "middle" (centré) ou "end" (aligné à droite), comme en SVG.
        """
        self.ops.append(("text", x, y, s, size, color or C["ink"], weight, anchor, mono))

    def line(self, pts, color=None, sw=1.4, arrow=True, dash=None):
        """Enregistre une polyligne passant par pts [(x, y), …] ; arrow=True : pointe au dernier point."""
        self.ops.append(("line", pts, color or C["line"], sw, arrow, dash))

    def label(self, x, y, s, size=10, color=None):
        """Étiquette sur fond blanc (conditions sur les flèches).

        (x, y) : centre horizontal et ligne de base ; le fond blanc masque la flèche sous le texte.
        """
        w = text_width(s, size) + 8  # largeur du fond : texte + 4 px de chaque côté
        # Fond ajouté directement dans ops (rect() n'est pas utilisé) ; il couvre de la hauteur des capitales
        # (y - size + 1) jusque sous la ligne de base (+5 px pour les jambages).
        self.ops.append(("rect", x - w / 2, y - size + 1, w, size + 5, "#FFFFFF", "#FFFFFF", 0, 3, None))
        self.text(x, y + 1, s, size, color or C["muted"], anchor="middle")

    def box(self, x, y, w, h, tone, title, lines=(), title_size=13, line_size=10.5, mono_lines=False, dash=None):
        """Boîte de hauteur fixe h : titre et lignes tronqués (« … »), lignes en trop omises.

        Variante de box_auto() pour les cas où la hauteur est imposée ; ne retourne rien.
        """
        stroke, fill = C[tone]
        self.rect(x, y, w, h, fill, stroke, 1.4, 8, dash)
        self.rect(x, y, 5, h, stroke, stroke, 0, 2)  # liseré gauche
        self.text(x + 14, y + 20, fit(title, w - 22, title_size), title_size, C["ink"], "bold")
        yy = y + 20 + line_size + 6  # ligne de base de la première ligne de détail
        for ln in lines:
            if yy > y + h - 4:
                break  # plus de place dans la boîte : on arrête l'affichage
            col = C["muted"]
            if isinstance(ln, tuple):
                ln, col = ln
            self.text(x + 14, yy, fit(ln, w - 22, line_size, mono_lines), line_size, col, mono=mono_lines)
            yy += line_size + 5

    def elbow(self, x1, y1, x2, y2, color=None, label=None, dash=None, label_at=0.5):
        """Flèche coudée de (x1, y1) vers (x2, y2) : horizontale, verticale, puis horizontale.

        label_at : position du segment vertical, en fraction (0 à 1) de la distance horizontale ;
        label : texte facultatif posé au milieu du dernier segment, juste au-dessus de la flèche.
        """
        mx = x1 + (x2 - x1) * label_at  # abscisse du segment vertical
        pts = [(x1, y1), (mx, y1), (mx, y2), (x2, y2)]
        self.line(pts, color, 1.4, True, dash)
        if label:
            self.label(mx + (x2 - mx) / 2, y2 - 4, label, 9.5)


# ------------------------------------------------------------------ rendus

def slices(cv, max_ratio):
    """Découpe verticale en vues de hauteur <= max_ratio * largeur, aux endroits sans boîte.

    max_ratio : rapport hauteur/largeur maximal d'une page. Les coupures sont cherchées en remontant
    depuis la hauteur limite : d'abord entre deux boîtes, sinon entre deux lignes de texte, sinon à la limite.
    Retour : [cv] si aucun découpage n'est nécessaire, sinon une liste de vues titrées « titre (i/n) ».
    """
    limit = int(cv.w * max_ratio)  # hauteur cible d'une page, en pixels
    if cv.h <= limit * 1.08:
        return [cv]  # tolérance de 8 % : pas de découpage pour un léger dépassement
    # Intervalles verticaux [haut, bas] occupés par les vraies boîtes : on ignore les petits rectangles
    # (hauteur <= 22, largeur <= 40 : liserés, fonds d'étiquettes) qui ne gênent pas une coupure.
    spans = sorted((op[2], op[2] + op[4]) for op in cv.ops if op[0] == "rect" and op[4] > 22 and op[3] > 40)

    # Intervalles verticaux occupés par les textes : de la hauteur des capitales (≈ 0,82 em au-dessus
    # de la ligne de base) au bas des jambages (≈ 0,24 em en dessous).
    texts = [(op[2] - op[4] * 0.82, op[2] + op[4] * 0.24) for op in cv.ops if op[0] == "text"]

    def free(y):
        """Vrai si l'ordonnée y ne traverse aucune boîte."""
        return all(not (a < y < b) for a, b in spans)

    def text_free(y):
        """Vrai si l'ordonnée y ne traverse aucune ligne de texte."""
        return all(not (a < y < b) for a, b in texts)

    cuts = [0]  # ordonnées des coupures, en commençant par le haut du schéma
    # Tant que le reste dépasse la limite (+15 % de tolérance pour éviter une dernière page minuscule)…
    while cv.h - cuts[-1] > limit * 1.15:
        start = cuts[-1]
        lo = start + limit * 0.35  # une page fait au moins 35 % de la hauteur cible
        y = start + limit
        # Remonte par pas de 2 px jusqu'à une ordonnée libre de toute boîte.
        while y > lo and not free(y):
            y -= 2
        if y <= lo:
            # aucune coupure entre deux boîtes : couper entre deux lignes de texte
            y = start + limit
            while y > lo and not text_free(y):
                y -= 1
            if y <= lo:
                y = start + limit  # dernier recours : coupure franche à la hauteur limite
        cuts.append(int(y))
    cuts.append(cv.h)  # la dernière page va jusqu'au bas du schéma
    n = len(cuts) - 1  # nombre de pages
    return [cv.view(cuts[i], cuts[i + 1], "%s (%d/%d)" % (cv.title, i + 1, n)) for i in range(n)]


def to_svg(cv):
    """Rend un Canvas (ou une vue) en SVG autonome ; retourne le texte du document.

    Pour une vue, toutes les opérations sont écrites et la viewBox ne montre que la bande [vy, vy + vh].
    """
    vh = cv.vh if cv.vh is not None else cv.h  # hauteur visible : celle de la vue, sinon tout le schéma
    out = ['<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 %d %d %d" '
           'font-family="%s" role="img" aria-label="%s">' % (cv.w, vh, cv.vy, cv.w, vh, FONT, escape(cv.title)),
           # Marqueurs de pointe de flèche : un par couleur de trait (la pointe prend la couleur du cheminement).
           '<defs>%s</defs>' % "".join(
               '<marker id="ar%s" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
               'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="%s"/></marker>' % (col.lstrip("#"), col)
               for col in sorted(set(op[2] for op in cv.ops if op[0] == "line" and op[4]))),
           # Fond blanc couvrant la zone visible.
           '<rect x="0" y="%d" width="%d" height="%d" fill="%s"/>' % (cv.vy, cv.w, vh, C["bg"])]
    for op in cv.ops:
        if op[0] == "rect":
            _, x, y, w, h, fill, stroke, sw, r, dash = op
            # L'attribut stroke-dasharray n'est ajouté que si des pointillés sont demandés.
            out.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" rx="%s" fill="%s" stroke="%s" '
                       'stroke-width="%s"%s/>' % (x, y, w, h, r, fill, stroke, sw,
                                                   ' stroke-dasharray="%s"' % dash if dash else ""))
        elif op[0] == "text":
            _, x, y, s, size, color, weight, anchor, mono = op
            # La police mono surcharge la police par défaut déclarée sur l'élément <svg>.
            out.append('<text x="%.1f" y="%.1f" font-size="%s" fill="%s" font-weight="%s" text-anchor="%s"%s>%s</text>'
                       % (x, y, size, color, weight, anchor, ' font-family="%s"' % MONO if mono else "", escape(s)))
        elif op[0] == "line":
            _, pts, color, sw, arrow, dash = op
            d = "M" + " L".join("%.1f,%.1f" % p for p in pts)  # chemin SVG : M x,y L x,y L …
            out.append('<path d="%s" fill="none" stroke="%s" stroke-width="%s"%s%s/>' % (
                d, color, sw, ' marker-end="url(#ar%s)"' % color.lstrip("#") if arrow else "",
                ' stroke-dasharray="%s"' % dash if dash else ""))
    out.append("</svg>")
    return "\n".join(out)


# Cache des polices Pillow, indexé par (taille arrondie, gras, mono) : évite de relire les fichiers TTF.
_FONT_CACHE = {}


def _font(size, bold=False, mono=False):
    """Retourne une police Pillow de taille size (px), en essayant des fichiers courants Windows/Linux/macOS.

    À défaut de toute police TrueType trouvée, utilise la police bitmap intégrée de Pillow.
    """
    from PIL import ImageFont  # import local : Pillow est optionnel
    key = (round(size), bold, mono)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    names = []
    # Noms de fichiers candidats par ordre de préférence (proches des polices déclarées dans le SVG).
    if mono:
        names = ["consola.ttf", "DejaVuSansMono.ttf", "LiberationMono-Regular.ttf", "Menlo.ttc"]
    elif bold:
        names = ["segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf", "Arial Bold.ttf"]
    else:
        names = ["segoeui.ttf", "arial.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf", "Arial.ttf"]
    f = None
    for n in names:
        # "" = laisser Pillow chercher dans ses chemins système ; puis dossiers de polices usuels.
        for base in ("", "C:/Windows/Fonts/", "/usr/share/fonts/truetype/dejavu/", "/usr/share/fonts/truetype/liberation/",
                     "/usr/share/fonts/dejavu/", "/Library/Fonts/", "/System/Library/Fonts/Supplemental/"):
            try:
                f = ImageFont.truetype(base + n, int(round(size)))
                break  # police trouvée dans ce dossier
            except Exception:
                continue  # fichier absent ou illisible : dossier suivant
        if f:
            break  # inutile d'essayer les noms suivants
    if f is None:
        f = ImageFont.load_default()
    _FONT_CACHE[key] = f
    return f


def pil_available():
    """Indique si Pillow est importable (le rendu PNG est alors possible)."""
    try:
        import PIL  # noqa
        return True
    except Exception:
        return False


def to_png(cv, scale=2):
    """Rendu PNG via Pillow (script autonome). Retourne None si Pillow est absent.

    scale : facteur multiplicatif appliqué à toutes les coordonnées (2 = image deux fois plus résolue).
    Le schéma complet est dessiné puis, pour une vue, recadré sur sa bande. Retour : octets du PNG.
    """
    try:
        from PIL import Image, ImageDraw
    except Exception:
        return None
    # Hauteur de l'image : au moins la hauteur déclarée et le bas de la vue…
    full_h = max(cv.h, cv.vy + (cv.vh or 0))
    # … et le bas de chaque rectangle (+4 px pour le trait), au cas où cv.h serait sous-estimée.
    for op in cv.ops:
        if op[0] == "rect":
            full_h = max(full_h, op[2] + op[4] + 4)
    img = Image.new("RGB", (int(cv.w * scale), int(full_h * scale)), C["bg"])
    dr = ImageDraw.Draw(img)
    S = lambda v: v * scale  # conversion pixels logiques → pixels de l'image
    for op in cv.ops:
        if op[0] == "rect":
            _, x, y, w, h, fill, stroke, sw, r, dash = op
            box = [S(x), S(y), S(x + w), S(y + h)]  # Pillow attend [x0, y0, x1, y1]
            # Les pointillés ne sont pas rendus en PNG (trait plein) ; sw = 0 → pas de contour.
            dr.rounded_rectangle(box, radius=S(r), fill=fill, outline=stroke if sw else None,
                                 width=max(1, int(S(sw))) if sw else 0)
        elif op[0] == "text":
            _, x, y, s, size, color, weight, anchor, mono = op
            f = _font(S(size), weight == "bold", mono)
            try:
                tw = dr.textlength(s, font=f)  # largeur réelle mesurée par Pillow
            except Exception:
                tw = text_width(s, S(size), mono)  # Pillow ancien ou police bitmap : estimation
            # Reproduit text-anchor du SVG : décalage de la moitié (middle) ou de toute (end) la largeur.
            xx = S(x) - (tw / 2 if anchor == "middle" else tw if anchor == "end" else 0)
            # Pillow positionne le texte par son coin haut : on remonte de ≈ 0,92 em depuis la ligne de base.
            dr.text((xx, S(y) - S(size) * 0.92), s, fill=color, font=f)
        elif op[0] == "line":
            _, pts, color, sw, arrow, dash = op
            P = [(S(a), S(b)) for a, b in pts]
            dr.line(P, fill=color, width=max(1, int(S(sw))), joint="curve")  # joint arrondi aux coudes
            if arrow and len(P) >= 2:
                # Pointe de flèche : triangle orienté selon le dernier segment.
                (x1, y1), (x2, y2) = P[-2], P[-1]
                import math
                ang = math.atan2(y2 - y1, x2 - x1)  # direction du dernier segment, en radians
                L = S(8)  # longueur de la pointe (8 px logiques)
                # Les deux autres sommets, de part et d'autre de l'axe, à ±0,45 rad (≈ 26°).
                a1 = (x2 - L * math.cos(ang - 0.45), y2 - L * math.sin(ang - 0.45))
                a2 = (x2 - L * math.cos(ang + 0.45), y2 - L * math.sin(ang + 0.45))
                dr.polygon([(x2, y2), a1, a2], fill=color)
    if cv.vh is not None:
        # Vue : ne garder que la bande [vy, vy + vh] (en pixels de l'image).
        img = img.crop((0, int(cv.vy * scale), int(cv.w * scale), int((cv.vy + cv.vh) * scale)))
    buf = io.BytesIO()
    # compress_level=6 sans optimize : 8 fois plus rapide (optimize essaie toutes les stratégies zlib) pour
    # des fichiers à peine plus gros (+2 % mesuré sur les schémas) ; l'export Word d'une grosse technologie
    # passe d'environ 20 s à 5 s.
    img.save(buf, "PNG", compress_level=6)
    return buf.getvalue()


# ------------------------------------------------------------------ helpers de contenu

def short_regex(rx, n=34):
    """Version courte d'une regex (une seule ligne, au plus n caractères, « … » si tronquée)."""
    rx = (rx or "").replace("\n", " ")
    return rx if len(rx) <= n else rx[:n - 1] + "…"


def _tr_counts(ch):
    """Retourne (nb d'actions TRANSFORMS, nb de règles RULESET) d'une chaîne d'indexation."""
    n_tr = sum(len(t["actions"]) for t in ch["transforms"])
    n_rs = sum(len(r["actions"]) for r in ch["rulesets"])
    return n_tr, n_rs


def column_header(cv, x, w, title, sub, tone):
    """En-tête de colonne en haut du schéma : titre centré (couleur de l'étape), sous-titre, filet horizontal.

    x, w : abscisse et largeur de la colonne ; occupe la bande y = 0 à 56 px.
    """
    stroke, fill = C[tone]
    cv.text(x + w / 2, 30, title, 13, stroke, "bold", "middle")
    cv.text(x + w / 2, 47, sub, 10.5, C["muted"], anchor="middle")
    cv.line([(x + 6, 56), (x + w - 6, 56)], stroke, 2, False)  # filet de 2 px, en retrait de 6 px


# ------------------------------------------------------------------ schéma « Où modifier ? »

def where_diagram(tech):
    """Schéma « Où modifier ? » : pour chaque flux, les TA impliqués dans l'ordre de précédence.

    Lecture de gauche à droite : du TA le moins prioritaire au plus prioritaire ; le TA le plus à droite est
    celui dont la configuration s'applique (★). Deux lignes par flux :
    - Indexation : directives d'indexation du sourcetype d'entrée, précédence globale (000_ gagne, zzz_ perd),
      sur le tier qui parse le flux ;
    - Recherche : extractions du ou des sourcetypes finaux, précédence app/user (zzz_ gagne).
    Pour une surcharge, seuls les noms des clés / champs concernés sont indiqués (pas le détail)."""
    blocks = tech.get("where") or []
    LBL, BW, GAP = 150, 260, 34  # largeur des libellés de ligne, des boîtes, espace entre boîtes (flèches)
    n_max = 1
    for b in blocks:
        n_max = max(n_max, 1 + len(b["index"]), *[1 + len(g["layers"]) for g in b["search"]] or [1])
    x0 = 24
    W = x0 + LBL + n_max * (BW + GAP) + 24
    cv = Canvas(W, 400, _("Où modifier ? — %s") % tech["name"])
    cv.text(x0, 30, _("Où modifier la configuration ?"), 14, C["ink"], "bold")
    cv.text(x0, 48, _("Lecture de gauche à droite, du TA le moins prioritaire au plus prioritaire : le TA le plus à "
                      "droite (★) porte la configuration qui s'applique. Indexation : 000_ gagne ; recherche : zzz_ gagne."),
            10.5, C["muted"])
    y = 70

    def row(y, label, sub, first, layers, phase, tone):
        """Dessine une ligne : libellé, boîte de départ, puis une boîte par TA ; retourne la hauteur."""
        cv.text(x0, y + 20, label, 11.5, C[tone][0], "bold")
        for i, ln in enumerate(wrap(sub, LBL - 10, 9.5)):
            cv.text(x0, y + 36 + 13 * i, ln, 9.5, C["muted"])
        boxes = [first]
        apps = [x["app"] for x in layers]
        for i, x in enumerate(layers):
            name = x["app"] + (" (%s)" % x["dir"] if apps.count(x["app"]) > 1 else "")
            lines = []
            if phase == "index":
                if x.get("pivot"):
                    lines.append((_("pivot : réécrit le sourcetype"), C["ink"]))
                if x["wins"]:
                    lines.append((_("surcharge : %s") % ", ".join(x["wins"]), C["ink"]))
                if x["loses"]:
                    lines.append((_("ignoré (écrasé à droite) : %s") % ", ".join(x["loses"]), "#B45309"))
            else:
                if x.get("fields"):
                    lines.append((_("surcharge des champs : %s") % ", ".join(x["fields"]), C["ink"]))
            last = i == len(layers) - 1
            if last:
                lines.append((_("★ configuration appliquée — créer / surcharger ici"), C[tone][0]))
            boxes.append((tone if last else "foreign", name, lines, last))
        if not layers:
            # Phrase complète par phase (traduisible d'un bloc).
            boxes.append(("foreign", _("aucune directive d'indexation") if phase == "index"
                          else _("aucune directive de recherche"),
                          [(_("valeurs par défaut Splunk"), C["muted"])], False))
        hs = [cv.box_lines(BW, t, l, 12, 10)[2] for _, t, l, _ in boxes]
        h = max(hs + [56])
        x = x0 + LBL
        for k, (tn, t, l, strong) in enumerate(boxes):
            cv.box_auto(x, y, BW, tn, t, l, 12, 10, min_h=h, accent=C[tn][0] if strong else None)
            if k:
                cv.line([(x - GAP, y + 22), (x - 1, y + 22)], C["line"], 1.3, True)  # une flèche par paire
            x += BW + GAP
        return h

    for bi, b in enumerate(blocks):
        if bi:
            cv.line([(x0, y - 12), (W - 24, y - 12)], C["grid"], 1, False)  # séparateur entre flux
        ents = b["entries"]
        head = _("Flux : %s%s") % (", ".join(ents), _("  (%d sourcetypes)") % len(ents) if len(ents) > 1 else "")
        for ln in wrap(head, W - 2 * x0, 11, True):
            cv.text(x0, y + 12, ln, 11, C["ink"], "bold", mono=True)
            y += 16
        y += 6
        hec = b.get("mode") == "hec"
        src_title = _("Syslog → HEC") if hec else (_("API / input (HF)") if b.get("mode") == "api" else _("Entrée"))
        src_lines = [(_("sourcetype d'entrée : %s") % (ents[0] if len(ents) == 1 else _("%d sourcetypes") % len(ents)),
                      C["muted"])]
        if not hec and b.get("mode") != "api" and b.get("status"):
            src_lines.append((b["status"], C["muted"]))  # ex. « attribué par source::… »
        for x in b["index"]:
            x["pivot"] = bool(b["redirects"]) and any(k.startswith("TRANSFORMS-") for k in x["keys"])
        tier = _("indexeurs") if hec else (_("heavy forwarders") if b.get("mode") == "api" else _("tier du flux d'origine"))
        y += row(y, _("INDEXATION"), tier, ("collect", src_title, src_lines, False), b["index"], "index", "index") + 14
        for g in b["search"]:
            fin = g["finals"]
            ft = ", ".join(fin) if len(fin) <= 6 else _("%s… (%d sourcetypes)") % (", ".join(fin[:6]), len(fin))
            y += row(y, _("RECHERCHE"), _("search heads"), ("parse", _("sourcetype final"), [(ft, C["ink"])], False),
                     g["layers"], "search", "search") + 14
        y += 22
    if not blocks:
        cv.text(x0, y + 20, _("Aucun flux identifié pour cette technologie."), 11, C["muted"])
        y += 40
    cv.h = int(y + 10)
    return cv


# ------------------------------------------------------------------ schéma macro

def _cond_text(f):
    """Libellé de la condition menant à un sourcetype final f (dictionnaire issu de l'analyse)."""
    if f.get("self"):
        return _("sinon (aucune règle ne s'applique)")  # le sourcetype reste inchangé
    if f.get("condition"):
        txt = _("si REGEX %s") % f["condition"]
        if f.get("capture"):
            txt += _(" — capture « %s »") % f["capture"]  # sourcetype tiré d'un groupe de capture
        return txt
    return _("toujours")  # redirection inconditionnelle


def _hosts_text(d):
    """Texte d'un index par défaut pour les schémas : l'origine (lookup des relais) pour le syslog, sans liste
    ni nombre d'hôtes ; pour une collecte HF, les inputs qui fixent l'index."""
    # Origine « lookup relais … » produite par l'analyse : préfixe « lookup » en français comme en anglais ;
    # on compare aussi au préfixe traduit, par sécurité.
    if d["origin"].startswith(("lookup", _("lookup relais %s").split()[0])):
        return d["origin"]  # flux syslog : seule l'origine est affichée (pas la liste des hôtes)
    return _("inputs : %s (%s)") % (", ".join(d["hosts"]), d["origin"])


def _default_index_lines(c):
    """Lignes « index par défaut » d'une chaîne c, colorées ; avertissement ambre si l'information manque."""
    out = []
    for d in c.get("default_indexes", []):
        # Motifs d'hôtes (lookup des relais) ou inputs (collecte HF) qui envoient vers cet index.
        out.append((_("par défaut : %s — %s") % (d["index"], _hosts_text(d)), C["ink"]))
    if not out:
        # Raison calculée par l'analyse (ce qui a été cherché et pas trouvé), à défaut libellé générique.
        out.append((_("par défaut : non renseigné — %s") % (c.get("missing_index_reason")
                                                            or _("lookup relais / inputs HF non fournis")), "#B45309"))
    return out


LANE = 7  # écart en pixels entre deux couloirs de flèches parallèles (schéma macro)


def _spread(top, height, n, i, first=14, step=7):
    """Ordonnée du i-ème de n points d'attache répartis sur le bord d'une boîte (top, height) : chaque flèche a
    son propre point, espacé de step px (resserré si la boîte est trop petite), à partir de top + first."""
    if n <= 1:
        return top + first + 8
    st = min(step, max(2.0, (height - first - 8) / float(n - 1)))
    return top + first + i * st


def macro(tech):
    """Cheminement global d'une technologie — toutes les informations, sans troncature.

    tech : document d'analyse d'une technologie (clés chains, sourcetypes, finals, name).
    Cinq colonnes : 1 collecte, 2 entrée et parsing, 3 indexation (une zone par index),
    4 sourcetype final, 5 CIM. Retour : Canvas dont la hauteur est calculée d'après le contenu.
    """
    chains = tech["chains"]  # chaînes d'indexation (une par sourcetype d'entrée)
    finals_doc = dict((s["sourcetype"], s) for s in tech["sourcetypes"])  # détail par sourcetype final
    # Chaînes qui redirigent vers au moins un autre sourcetype : dessinées individuellement.
    redirect = [c for c in chains if any(f["sourcetype"] != c["sourcetype"] for f in c["finals"])]
    # Chaînes sans redirection : regroupées dans une boîte commune.
    direct = [c for c in chains if c not in redirect]
    # Sourcetypes finaux atteints par les redirections, dans l'ordre de première apparition (sans doublon).
    reached = []
    for c in redirect:
        for f in c["finals"]:
            if f["sourcetype"] not in reached:
                reached.append(f["sourcetype"])
    # Sourcetypes finaux de la technologie sans chaîne d'entrée identifiée (ni atteints, ni directs).
    others = [s for s in tech["finals"] if s not in reached and s not in [c["sourcetype"] for c in direct]]

    # Couleurs des cheminements : chaque chaîne redirigée est un cheminement propre ; le groupe « direct » en est
    # un seul s'il ne contient qu'une chaîne (sinon plusieurs flux y sont confondus -> gris neutre).
    pcolor = {}  # sourcetype d'entrée -> couleur de son cheminement
    for i, c in enumerate(redirect):
        pcolor[c["sourcetype"]] = path_color(i)
    direct_color = path_color(len(redirect)) if len(direct) == 1 else NEUTRAL
    # Cheminements qui atteignent chaque sourcetype final : s'il y en a plusieurs, ils deviennent identiques à
    # partir de ce point et les tronçons qui y arrivent passent en gris.
    final_paths = {}  # sourcetype final -> ensemble des entrées (ou « direct ») qui y mènent
    for c in redirect:
        for f in c["finals"]:
            final_paths.setdefault(f["sourcetype"], set()).add(c["sourcetype"])
    for c in direct:
        final_paths.setdefault(c["sourcetype"], set()).add("direct")
    for x in reached:
        dd = finals_doc.get(x, {}).get("direct") or (False, "")
        if dd[0] and x not in pcolor:
            final_paths.setdefault(x, set()).add("arrivée directe")  # flux reçu tel quel, en plus des réécritures

    # Largeur des colonnes : collecte, entrée, indexation, sourcetype final, puis le CIM décomposé en trois
    # colonnes (eventtypes déclarés → tags → data models).
    colw = [200, 300, 300, 360, 250, 190, 250]
    # Aucune flèche ne doit en recouvrir une autre : chaque flèche a son propre couloir vertical (LANE px) entre
    # deux colonnes, et ses propres points de départ et d'arrivée. Les espaces entre colonnes s'élargissent donc
    # selon le nombre de flèches à y faire passer.
    n1 = len(redirect) + len(set(c["collection"] for c in direct))  # flèches collecte -> entrée
    maxz = max([1 + len(c.get("default_indexes", [])) + len(c["indexes"]) + len(c["drops"]) + 2
                for c in redirect] or [1])  # flèches entrée -> zones d'index, pour la chaîne qui en a le plus
    n3 = sum(len(c["finals"]) for c in redirect) + len(direct) + (1 if others else 0)  # flèches vers colonne 4
    gaps = [max(40, 24 + LANE * n1), max(40, 20 + LANE * maxz), max(90, 30 + LANE * n3), 40, 34, 34]
    xs = [24]  # abscisses des colonnes, marge gauche de 24 px
    for i, w in enumerate(colw[:-1]):
        xs.append(xs[-1] + w + gaps[i])
    W = xs[-1] + colw[-1] + 24  # largeur totale avec marge droite
    y0 = 76  # ordonnée du haut des boîtes, sous les en-têtes de colonnes
    cv = Canvas(W, 400, _("Cheminement des logs — %s") % tech["name"])  # hauteur provisoire, recalculée à la fin

    # Sous-titre de la colonne 2 selon les tiers (indexeurs / heavy forwarders) où passent les chaînes.
    # Tier déduit du champ technique collection_mode (hec -> indexeurs, api -> heavy forwarders), indépendant de
    # la langue du libellé « tier » ; à défaut, libellé « tier » (français ou traduit).
    tier_of = {"hec": "indexeurs", "api": "heavy forwarders"}
    tier_lbl = {_("indexeurs"): "indexeurs", _("heavy forwarders"): "heavy forwarders"}
    tiers = sorted(set(tier_of.get(c.get("collection_mode")) or tier_lbl.get(c.get("tier", ""), c.get("tier", ""))
                       for c in chains))
    sub2 = {("indexeurs",): _("indexeurs (sans les TA HF seuls)"),
            ("heavy forwarders",): _("heavy forwarders (tous les TA)")}.get(
        tuple(tiers), _("indexeurs (HEC) · heavy forwarders (API)"))  # cas mixte ou inconnu
    column_header(cv, xs[0], colw[0], _("1 · Collecte"), _("relais / input"), "collect")
    column_header(cv, xs[1], colw[1], _("2 · Entrée et parsing"), sub2, "parse")
    column_header(cv, xs[2], colw[2], _("3 · Indexation"), _("une zone par index (défaut, exceptions)"), "index")
    column_header(cv, xs[3], colw[3], _("4 · Sourcetype final"), _("search heads — extraction"), "search")
    column_header(cv, xs[4], colw[4], _("5 · Eventtypes"), _("eventtypes.conf (search head)"), "cim")
    column_header(cv, xs[5], colw[5], _("6 · Tags"), "tags.conf", "cim")
    column_header(cv, xs[6], colw[6], _("7 · Data models"), "CIM", "cim")

    # 1. collecte
    # Modes de collecte distincts, dans l'ordre d'apparition : une boîte par mode.
    modes = []
    for c in chains:
        if c["collection"] not in modes:
            modes.append(c["collection"])
    mode_y = {}  # mode → ordonnée du point de départ des flèches vers la colonne 2
    mode_box = {}  # mode → (y, hauteur) de sa boîte
    # Nombre de flèches qui partent de chaque boîte de collecte, et compteur de celles déjà tracées.
    mode_n = {}
    for c in redirect:
        mode_n[c["collection"]] = mode_n.get(c["collection"], 0) + 1
    for m in set(c["collection"] for c in direct):
        mode_n[m] = mode_n.get(m, 0) + 1
    mode_k = {}
    arrows1 = []  # flèches collecte -> entrée : (y départ, y arrivée, couleur)
    arrows3 = []  # flèches colonne 3 -> colonne 4 : (y départ, y arrivée, couleur, pointillés, épaisseur)

    def collect_arrow(m, y_end, color):
        """Flèche collecte -> entrée sans recouvrement : départ propre sur la boîte de collecte, couloir vertical
        propre, arrivée à y_end."""
        k = mode_k.get(m, 0)
        mode_k[m] = k + 1
        top, hh = mode_box.get(m, (y0, 40))
        ys = _spread(top, hh, mode_n.get(m, 1), k)
        arrows1.append((ys, y_end, color))  # tracée à la fin, une fois les couloirs attribués
    # Mode technique (hec / api / redirect) de chaque libellé de collecte : test indépendant de la langue.
    mode_kind = dict((c["collection"], c.get("collection_mode")) for c in chains)
    my = y0  # ordonnée courante dans la colonne 1
    for m in modes:
        kind_m = mode_kind.get(m)
        # Syslog : mode « hec » ; à défaut de mode, préfixe du libellé (« Syslog », identique en anglais).
        if kind_m == "hec" or (kind_m is None and m.startswith(("Syslog", _("Syslog")))):
            title, sub = _("Relais syslog → HEC"), [_("HEC /event sur les indexeurs"),
                                                    _("sourcetype et index fixés par le relais")]
        else:
            # Collecte API : la regex garde le texte entre parenthèses (ex. « API (Okta) » → « Okta »).
            title, sub = _("Input API (HF)"), [re.sub(r"^[^(]*\(|\)$", "", m), _("inputs modulaires sur heavy forwarder")]
        h = cv.box_auto(xs[0], my, colw[0], "collect", title, sub)
        mode_y[m] = my + 22  # 22 px sous le haut : à hauteur du titre de la boîte
        mode_box[m] = (my, h)  # boîte de collecte : les flèches partent de points distincts de son bord droit
        my += h + 16  # boîte suivante 16 px plus bas

    # 2-3. entrées et index
    ey = y0  # ordonnée courante dans les colonnes 2 et 3
    entry_anchor = {}  # sourcetype d'entrée → ordonnée de départ des flèches vers la colonne 4
    deferred = []  # groupes (direct/others) dont les flèches vers la colonne 4 sont tracées plus tard
    chain_box = {}  # entrée redirigée → (y, hauteur) de sa rangée
    for c in redirect:
        n_tr, n_rs = _tr_counts(c)
        hec = c["collection_mode"] == "hec"
        lines = []  # contenu de la boîte d'entrée (colonne 2)
        if c.get("tas"):
            # TA qui portent la chaîne (directives et transforms) : traçabilité directe depuis le schéma.
            lines.append((_("TA : %s") % ", ".join(c["tas"]), C["ink"]))
        if c["parsing"]:
            # En HEC /event, découpage/horodatage du props.conf ne s'appliquent pas : signalé en ambre.
            lines.append((_("Découpage/temps : %s") % (_("déclaré, ignoré en HEC /event (import manuel uniquement)")
                                                       if hec else _("appliqué")), "#B45309" if hec else C["muted"]))
        if c["sedcmd"]:
            lines.append(_("SEDCMD : %d réécriture(s) du _raw") % len(c["sedcmd"]))
        if c.get("upstream") and c.get("relevant_transforms") is not None:
            # Chaîne portée par le TA « pivot » d'une autre technologie : seules les transforms utiles citées.
            ntot = sum(len(t["actions"]) for t in c["transforms"])
            lines.append(_("TA pivot : %d transform(s) ; utiles ici : %s") % (ntot, ", ".join(c["relevant_transforms"])))
        else:
            for t in c["transforms"]:
                lines.append(_("%s : %s") % (t["key"], ", ".join(a["name"] for a in t["actions"])))
        for r in c["rulesets"]:
            lines.append(_("%s : %d règle(s) Ingest Actions") % (r["key"], len(r["actions"])))
        # Titre : sourcetype, suivi de la technologie amont si la chaîne vient d'un TA pivot.
        title = c["sourcetype"] + (" (%s)" % c["upstream_tech"] if c.get("upstream") and c.get("upstream_tech") else "")
        # zones d'index : une zone par index (défaut et exceptions regroupés)
        zmap = {}  # index → {"def": lignes « par défaut », "exc": lignes « exception »}
        order = []  # ordre d'affichage des index (première apparition)
        for d in c.get("default_indexes", []):
            if d["index"] not in zmap:
                zmap[d["index"]] = {"def": [], "exc": []}
                order.append(d["index"])
            zmap[d["index"]]["def"].append(_("par défaut — %s") % _hosts_text(d))  # motifs d'hôtes, pas de comptage
        for it in c["indexes"]:
            if it["index"] not in zmap:
                zmap[it["index"]] = {"def": [], "exc": []}
                order.append(it["index"])
            zmap[it["index"]]["exc"].append(_("exception : %s — via %s") % (
                (_("si REGEX %s") % it["condition"]) if it["condition"] else _("toujours"), it["via"]))
        # Zones de la colonne 3 : tuples (ton, titre, lignes, pointillés).
        zones = []
        if not c.get("default_indexes"):
            # Index par défaut inconnu (sources externes non fournies) : zone en pointillés.
            zones.append(("index", _("index par défaut : non renseigné"),
                          [(c.get("missing_index_reason") or _("lookup des relais / inputs HF non fournis"),
                            "#B45309")], "5 4"))
        for idx in order:
            z = zmap[idx]
            # Index atteint uniquement par exception (sans flux par défaut) : contour en pointillés.
            zones.append(("index", "index %s" % idx, z["def"] + z["exc"], None if z["def"] else "5 4"))
        if c.get("indexes_hidden"):
            # Exceptions d'index qui concernent d'autres sourcetypes du même TA pivot : simplement comptées.
            zones.append(("collect", _("+ %d exception(s) d'index") % c["indexes_hidden"],
                          [_("propres à d'autres sourcetypes de %s") % c["sourcetype"]], "5 4"))
        for dr in c["drops"]:
            zones.append(("drop", _("%s (supprimé)") % dr["queue"],
                          [(_("si REGEX %s") % dr["condition"]) if dr["condition"] else _("toujours"),
                           _("via ") + dr["via"]], None))
        # Réécritures de métadonnées (host, source…) : « champ = valeur [si REGEX …] ».
        meta = ["%s = %s%s" % (mm["field"], mm["value"], (_(" si REGEX ") + mm["condition"]) if mm["condition"] else "")
                for mm in c["meta"]]
        if meta and not c.get("upstream"):
            zones.append(("collect", _("Métadonnées réécrites"), meta, None))
        # Hauteurs : boîte d'entrée (h1), chaque zone (zh) et pile de zones espacées de 8 px (stack_h).
        h1 = cv.box_lines(colw[1], title, lines)[2]
        zh = [cv.box_lines(colw[2], z[1], z[2], 12, 10)[2] for z in zones]
        stack_h = sum(zh) + 8 * (len(zh) - 1)
        # La rangée prend la plus grande hauteur (70 px minimum) ; la boîte d'entrée est étirée d'autant.
        h = max(h1, stack_h, 70)
        col = pcolor[c["sourcetype"]]  # couleur du cheminement de cette entrée
        cv.box_auto(xs[1], ey, colw[1], "foreign" if c.get("upstream") else "parse", title,
                    lines or [_("aucune directive d'indexation")], min_h=h, accent=col)
        # Flèche depuis la boîte de collecte correspondante (à défaut, depuis le haut de la colonne 1),
        # dans la couleur du cheminement : plusieurs flux partent de la même collecte, chacun avec sa couleur.
        collect_arrow(c["collection"], ey + 22, col)
        zy = ey  # ordonnée courante de la pile de zones
        for zi, ((tone, ztitle, zlines, dash), zhh) in enumerate(zip(zones, zh)):
            cv.box_auto(xs[2], zy, colw[2], tone, ztitle, zlines, 12, 10, dash=dash)
            # Chaque flèche vers une zone a son point de départ et son couloir vertical propres (pas de tronc commun).
            sy = _spread(ey, h, len(zones), zi, first=14, step=LANE)
            mx = xs[1] + colw[1] + 10 + LANE * (len(zones) - 1 - zi)  # ordre inverse : pas de croisement
            # Flèche coudée de l'entrée vers la zone : couleur du cheminement (zones propres à cette entrée),
            # pointillés si la zone n'est atteinte que par exception.
            cv.line([(xs[1] + colw[1], sy), (mx, sy), (mx, zy + 18), (xs[2], zy + 18)],
                    col, 1.3, True, dash)
            zy += zhh + 8
        entry_anchor[c["sourcetype"]] = ey + 22
        chain_box[c["sourcetype"]] = (ey, h)  # rangée de la chaîne : points de départ vers la colonne 4
        ey += h + 18  # rangée suivante 18 px plus bas
    # Sans redirection (« direct ») et sans entrée connue (« others ») : une boîte par groupe.
    for kind, group in (("direct", direct), ("others", others)):
        if not group:
            continue
        # direct contient des chaînes (dict), others des noms de sourcetypes (str).
        names = [x["sourcetype"] if isinstance(x, dict) else x for x in group]
        title = (_("%d sourcetype(s) sans redirection") % len(names)) if kind == "direct" else \
            (_("%d sourcetype(s) sans entrée identifiée (réécriture d'origine inconnue)") % len(names))
        # Couleur du groupe : celle de son unique cheminement, sinon gris (flux confondus dans une même boîte).
        gcol = direct_color if kind == "direct" else NEUTRAL
        # TA des sourcetypes du groupe (chaînes « direct »), pour la traçabilité.
        gtas = sorted(set(a for x in group if isinstance(x, dict) for a in x.get("tas", [])))
        h = cv.box_auto(xs[1], ey, colw[1], "parse", title,
                        ([(_("TA : %s") % ", ".join(gtas), C["ink"])] if gtas else []) + [", ".join(names)],
                        line_size=10, accent=gcol)
        # Agrège les index par défaut du groupe : index → ensemble des sourcetypes concernés.
        agg = {}
        for x in group:
            if isinstance(x, dict):
                for d in x.get("default_indexes", []):
                    agg.setdefault(d["index"], set()).add(x["sourcetype"])
        # Zones d'index du groupe : (titre, ligne), construites directement (sans réanalyser un libellé, ce qui
        # ne marcherait pas une fois traduit).
        idx_l = [("index " + i.split(" (")[0], _("par défaut — %d sourcetype(s)") % len(v))
                 for i, v in sorted(agg.items())] or \
            [(_("index non renseigné"), _("par défaut — %s") % "; ".join(sorted(set(
                # Chaîne : raison calculée par l'analyse ; sourcetype sans chaîne : statut d'arrivée du document.
                (x.get("missing_index_reason") if isinstance(x, dict)
                 else (finals_doc.get(x, {}).get("direct") or [None, ""])[1])
                or _("lookup relais / inputs HF non fournis") for x in group))).rstrip(")"))]
        zy = ey
        for ztitle, zline in idx_l:
            zh_ = cv.box_auto(xs[2], zy, colw[2], "index", ztitle, [zline], 12, 10)
            zy += zh_ + 8
        h = max(h, zy - ey - 8)  # la rangée couvre au moins la pile de zones d'index
        if kind == "direct":
            # Une flèche depuis chaque mode de collecte utilisé par le groupe.
            for j, m in enumerate(sorted(set(x["collection"] for x in group))):
                collect_arrow(m, ey + 22 + LANE * j, gcol)  # arrivées décalées : pas de segment commun
        cv.line([(xs[1] + colw[1], ey + 22), (xs[2], ey + 22)], gcol, 1.3, True)
        deferred.append((ey, names, gcol, h))  # flèches vers la colonne 4 tracées après placement des finaux
        ey += h + 18

    # Sourcetypes déclarés mais non utilisés : simple liste grise en pointillés, sans flèche (aucun flux).
    if tech.get("unused"):
        h = cv.box_auto(xs[1], ey, colw[1], "foreign", _("%d sourcetype(s) déclaré(s), non utilisé(s)") % len(tech["unused"]),
                        [", ".join(u["sourcetype"] for u in tech["unused"]),
                         (_("aucun input actif / aucun flux utilisé ne les produit"), C["muted"])],
                        line_size=10, dash="5 4", accent=NEUTRAL)
        ey += h + 18

    # 4-5. sourcetypes finaux (conditions complètes) et CIM alignés
    fy = y0  # ordonnée courante dans les colonnes 4 et 5
    final_anchor = {}  # sourcetype final → ordonnée d'arrivée des flèches
    final_box = {}  # sourcetype final → (y, hauteur) de sa boîte : chaque flèche entrante y a son point d'arrivée
    any_cim = False  # au moins un data model affiché ?
    for s in reached:
        d = finals_doc.get(s, {})
        lines = []
        # Attention : réutilise le nom « direct » (tuple (booléen, libellé)) ; l'ancienne liste ne sert plus.
        direct = d.get("direct") or (False, "")
        if direct[0] and s not in [c["sourcetype"] for c in redirect]:
            lines.append((_("arrivée directe : %s") % direct[1], C["muted"]))
        # Une ligne par chaîne qui redirige vers s, avec sa condition complète.
        for c in redirect:
            for f in c["finals"]:
                if f["sourcetype"] == s:
                    lines.append((_("depuis %s : %s") % (c["sourcetype"], _cond_text(f)), C["ink"]))
        if "$" in s:
            # Sourcetype calculé (FORMAT avec $1…) : pas de doc de recherche, boîte grise en pointillés.
            lines.append((_("sourcetype dynamique (FORMAT non résolu)"), C["muted"]))
            h = cv.box_auto(xs[3], fy, colw[3], "foreign", s, lines, line_size=10, dash="5 4")
            final_anchor[s] = fy + 22
            final_box[s] = (fy, h)
            fy += h + 14
            continue
        # Nombre de champs extraits explicitement (hors métadonnées et champs dynamiques).
        nf = len([r for r in d.get("fields", []) if r["method"] not in ("META", "DYN")])
        kv = d.get("kv_mode", "?")
        lines.append(_("%d champs explicites · KV_MODE=%s") % (nf, kv.split()[0] if kv else "?"))
        if d.get("foreign"):
            lines.append((_("défini par une autre technologie"), C["muted"]))
        # Data models CIM : liste ordonnée de (modèle, [datasets enfants]) sans doublon.
        models = []
        for c in d.get("cim", []):
            for ds in c["datasets"]:
                if ds["model"] not in [m for m, _ in models]:
                    models.append((ds["model"], []))
                for m, l in models:
                    # Dataset ajouté s'il diffère du modèle racine, est nouveau et n'est pas un « All_* ».
                    if m == ds["model"] and ds["dataset"] != m and ds["dataset"] not in l and not ds["dataset"].startswith("All_"):
                        l.append(ds["dataset"])
        cim_lines = [(m + (" (" + ", ".join(l) + ")" if l else ""), C["ink"]) for m, l in models]
        # Eventtypes qui ciblent ce sourcetype, puis tags qu'ils portent (union), dans leurs colonnes.
        ets = [c["eventtype"] for c in d.get("cim", [])]
        tags = sorted(set(t for c in d.get("cim", []) for t in c["tags"]))
        et_lines = [(", ".join(ets), C["ink"])] if ets else []
        tag_lines = [(", ".join(tags), C["ink"])] if tags else []
        # Toutes les boîtes d'une même rangée (colonnes 4 à 7) ont la même hauteur (56 px minimum).
        h1 = cv.box_lines(colw[3], s, lines, line_size=10)[2]
        hs = [cv.box_lines(colw[4], _("Eventtypes"), et_lines, line_size=10)[2] if ets else 0,
              cv.box_lines(colw[5], _("Tags"), tag_lines, line_size=10)[2] if tags else 0,
              cv.box_lines(colw[6], _("Data models"), cim_lines, line_size=10.5)[2] if models else 0]
        h = max([h1, 56] + hs)
        srcs = final_paths.get(s, set())
        # Liseré : couleur du seul cheminement qui atteint ce sourcetype, gris neutre si plusieurs s'y rejoignent.
        acc = pcolor.get(next(iter(srcs))) if len(srcs) == 1 and next(iter(srcs)) in pcolor else NEUTRAL
        cv.box_auto(xs[3], fy, colw[3], "foreign" if d.get("foreign") else "search", s, lines, line_size=10, min_h=h,
                    accent=acc)
        final_anchor[s] = fy + 22
        final_box[s] = (fy, h)
        # Colonnes 5 à 7 : eventtypes -> tags -> data models, reliées par des flèches en pointillés dans la
        # couleur du cheminement (grise si plusieurs cheminements se sont rejoints sur ce sourcetype).
        cim_boxes = []
        if ets:
            cim_boxes.append((4, _("Eventtypes"), et_lines))
            if tags:
                cim_boxes.append((5, _("Tags"), tag_lines))
                if models:
                    cim_boxes.append((6, _("Data models"), cim_lines))
        prev = xs[3] + colw[3]
        for col, title, bl in cim_boxes:
            any_cim = True
            cv.box_auto(xs[col], fy, colw[col], "cim", title, bl, line_size=10, min_h=h, accent=acc)
            cv.line([(prev, fy + 22), (xs[col] - 1, fy + 22)], acc, 1.2, True, "4 3")
            prev = xs[col] + colw[col]
        fy += h + 14
    # Flèches vers la colonne 4 (groupes « direct »/« others » puis redirections). Aucune superposition :
    # chaque flèche a son couloir vertical, son point de départ et son point d'arrivée propres.
    xa = xs[2] + colw[2]  # bord droit de la colonne 3

    # Flèches entrantes par sourcetype final, pour répartir leurs points d'arrivée sur le bord de la boîte.
    incoming = {}
    for ry, names, gcol, gh in deferred:
        if all(n in final_anchor for n in names):
            for n in names:
                incoming[n] = incoming.get(n, 0) + 1
    for c in redirect:
        for f in c["finals"]:
            if f["sourcetype"] in final_anchor:
                incoming[f["sourcetype"]] = incoming.get(f["sourcetype"], 0) + 1
    arrived = {}
    def arrow3(sy, yb, color, dash=None, sw=1.3):
        """Enregistre une flèche colonne 3 -> colonne 4 ; tracée à la fin avec son couloir propre."""
        arrows3.append((sy, yb, color, dash, sw))

    def arrival(n):
        """Point d'arrivée suivant sur la boîte du sourcetype final n."""
        k = arrived.get(n, 0)
        arrived[n] = k + 1
        top, hh = final_box[n]
        return _spread(top, hh, incoming.get(n, 1), k)
    for ry, names, gcol, gh in deferred:
        known = [n for n in names if n in final_anchor]
        if known and len(known) == len(names):
            # Tous les sourcetypes du groupe ont déjà une boîte : une flèche vers chacune.
            for i, n in enumerate(known):
                arrow3(_spread(ry, gh, len(known), i), arrival(n), gcol, "5 4", 1.2)
            continue
        # Sinon : boîte « Sourcetype inchangé », ni au-dessus de la rangée source ni des boîtes déjà posées.
        by = max(ry, fy)
        h = cv.box_auto(xs[3], by, colw[3], "search", _("Sourcetype inchangé"),
                        [_("entrée = sourcetype final ; détail dans les tableaux par sourcetype")], line_size=10,
                        accent=gcol)
        arrow3(ry + 22, by + 22, gcol)
        fy = by + h + 14
    # Flèches de redirection : de chaque entrée vers ses sourcetypes finaux, dans la couleur du cheminement
    # (on voit quels flux arrivent sur chaque sourcetype ; s'ils s'y rejoignent, la boîte finale est grise).
    for c in redirect:
        top, hh = chain_box[c["sourcetype"]]
        outs = [f for f in c["finals"] if f["sourcetype"] in final_anchor]
        for j, f in enumerate(outs):
            arrow3(_spread(top, hh, len(outs), j), arrival(f["sourcetype"]), pcolor[c["sourcetype"]], None, 1.4)
    # Tracé des flèches avec un couloir vertical par flèche. Attribution : par ordre de départ croissant, la
    # première flèche prend le couloir le plus à droite ; pour des flèches descendantes, cela évite la plupart
    # des croisements (une flèche ne coupe pas le couloir de celles parties avant elle).
    used_h = []  # segments horizontaux déjà tracés : (y, x1, x2)

    def free_y(y, x1, x2):
        """Décale y de 3 px tant qu'un segment horizontal déjà tracé occupe la même ordonnée sur [x1, x2]."""
        while any(abs(y - uy) < 2.5 and x1 < ux2 and ux1 < x2 for uy, ux1, ux2 in used_h):
            y += 3
        used_h.append((y, x1, x2))
        return y

    def draw_lanes(arrows, x_from, x_to, base):
        """Trace les flèches (sy, yb, couleur, pointillés, épaisseur) de x_from à x_to, couloirs à base + k*LANE."""
        order = sorted(range(len(arrows)), key=lambda i: (arrows[i][0], arrows[i][1]))
        for rank, i in enumerate(order):
            sy, yb, color, dash, sw = arrows[i]
            lx = base + LANE * (len(arrows) - 1 - rank)
            sy = free_y(sy, x_from, lx)
            yb = free_y(yb, lx, x_to)
            cv.line([(x_from, sy), (lx, sy), (lx, yb), (x_to, yb)], color, sw, True, dash)
    draw_lanes([(a_[0], a_[1], a_[2], None, 1.3) for a_ in arrows1], xs[0] + colw[0], xs[1], xs[0] + colw[0] + 12)
    draw_lanes(arrows3, xa, xs[3], xa + 14)
    if not any_cim:
        cv.box_auto(xs[4], y0, colw[4], "cim", _("Aucun eventtype"), [_("aucun eventtype ne cible ces sourcetypes : "
                                                                        "pas de tag ni de data model CIM")])
    # Hauteur finale : bas de la colonne la plus longue + marge de 24 px.
    cv.h = int(max(my, ey, fy) + 24)
    return cv


# ------------------------------------------------------------------ schéma détaillé (indexation)

# Ton (clé de palette C) de la boîte d'une action de transforms, selon son type (kind).
ACTION_TONE = {"sourcetype": "search", "index": "index", "queue": "drop", "source": "parse", "host": "parse",
               "raw": "parse", "ingest_eval": "parse", "indexed_field": "index", "routing": "collect", "clone": "search",
               "autre": "collect"}
# Libellé en clair de l'effet d'une action, selon son type (texte source français : traduit par _() à l'usage).
ACTION_LABEL = {"sourcetype": "réécrit le sourcetype", "index": "réécrit l'index", "queue": "filtre (queue)",
                "source": "réécrit la source", "host": "réécrit le host", "raw": "réécrit le _raw",
                "ingest_eval": "INGEST_EVAL", "indexed_field": "crée un champ indexé", "routing": "routage",
                "clone": "clone le flux", "autre": "transform"}
MAX_STEP_LINES = 40  # au-delà, l'étape continue dans une boîte « (suite) » pour permettre le découpage en pages


def chain_detail(ch):
    """Pipeline d'indexation pas à pas — valeurs complètes (regex, FORMAT, SEDCMD, règles).

    ch : chaîne d'indexation d'un sourcetype d'entrée. Trois colonnes : entrée, étapes du pipeline
    dans l'ordre d'exécution Splunk (parsing, SEDCMD, TRANSFORMS, RULESET), puis résultats
    (sourcetypes finaux, index, filtres, métadonnées). Retour : Canvas.
    """
    # Étapes : tuples (ton, titre, sous-titre, lignes de détail).
    steps = []
    hec = ch.get("collection_mode") == "hec"
    if ch["parsing"]:
        steps.append(("parse", _("Découpage et horodatage"),
                      _("ignoré en HEC /event — appliqué en import manuel") if hec else _("appliqué"),
                      ["%s = %s" % (p["key"], p["value"]) for p in ch["parsing"]]))
    if ch["sedcmd"]:
        steps.append(("parse", "SEDCMD (%d)" % len(ch["sedcmd"]), _("réécriture du _raw"),
                      ["%s = %s" % (s["key"], s["value"]) for s in ch["sedcmd"]]))
    # Une étape par action de chaque clé TRANSFORMS-…, dans l'ordre d'exécution.
    for t in ch["transforms"]:
        for a in t["actions"]:
            if a.get("missing"):
                # Stanza référencée mais non définie là où elle s'exécute : étape signalée en rouge.
                if a.get("hf_only"):
                    steps.append(("drop", a["name"], t["key"] + _(" — ABSENT DES INDEXEURS"),
                                  [_("défini uniquement dans %s (HF seulement)") % ", ".join(a["hf_only"])]))
                else:
                    steps.append(("drop", a["name"], t["key"] + _(" — INTROUVABLE"),
                                  [_("stanza absente de transforms.conf")]))
                continue
            kind = a.get("kind", "autre")
            lines = []
            if a.get("source_key") and a["source_key"] != "_raw":
                lines.append("SOURCE_KEY = " + a["source_key"])  # affichée seulement si différente du défaut
            if a.get("regex") and kind != "ingest_eval":
                lines.append("REGEX = " + a["regex"])
            if kind == "ingest_eval":
                # Une ligne par affectation (champ, opérateur, expression).
                lines += [_("INGEST_EVAL : %s %s %s") % (f, op, e) for f, op, e in a.get("assign", [])]
            elif a.get("format"):
                lines.append("FORMAT = " + a["format"])
            lines.append("DEST_KEY = " + (a.get("dest_key") or "—"))
            # Paramètres avancés reproduits tels quels lorsqu'ils sont présents dans la stanza.
            for k in ("WRITE_META", "CLONE_SOURCETYPE", "LOOKAHEAD", "REPEAT_MATCH", "DEPTH_LIMIT"):
                if k in a.get("raw", {}):
                    lines.append("%s = %s" % (k, a["raw"][k]))
            steps.append((ACTION_TONE.get(kind, "collect"), a["name"],
                          "%s · %s%s" % (t["key"], _(ACTION_LABEL.get(kind, kind)),
                                          _(" (conditionnel)") if a.get("conditional") else ""),
                          lines))
    # Une étape par RULESET (Ingest Actions), exécutés après les TRANSFORMS.
    for r in ch["rulesets"]:
        missing = [a["name"] for a in r["actions"] if a.get("missing")]
        lines = []
        for a in r["actions"]:
            if a.get("missing"):
                lines.append((_("%s — INTROUVABLE") % a["name"], C["drop"][0]))
            elif a.get("kind") == "ingest_eval":
                lines.append("%s : %s" % (a["name"], "; ".join("%s %s %s" % x for x in a.get("assign", []))))
            else:
                lines.append("%s : REGEX %s" % (a["name"], a.get("regex") or "—"))
        # Étape rouge si au moins une règle est introuvable.
        steps.append(("drop" if missing else "parse", _("%s (%d règles)") % (r["key"], len(r["actions"])),
                      _("Ingest Actions — après les TRANSFORMS") + (_(" — %d introuvable(s)") % len(missing) if missing else ""),
                      lines))
    # découpe des étapes très longues
    split = []
    budget = 32  # lignes affichées (après retour à la ligne) par boîte : une boîte tient toujours sur une page

    def nwrap(ln):
        """Nombre de lignes affichées pour la ligne ln une fois coupée à la largeur de la colonne pipeline."""
        txt = ln[0] if isinstance(ln, tuple) else ln
        return len(wrap(txt, 520 - 24, 9.5, True))  # 520 = largeur de colonne (sw), police mono 9,5 px

    for tone, title, sub, lines in steps:
        # Paquets d'au plus « budget » lignes affichées (une ligne source n'est jamais scindée).
        parts, cur, n = [], [], 0
        for ln in lines:
            k = nwrap(ln)
            if cur and n + k > budget:
                parts.append(cur)
                cur, n = [], 0
            cur.append(ln)
            n += k
        if cur or not parts:
            parts.append(cur)  # dernier paquet (ou paquet vide pour une étape sans ligne)
        if len(parts) == 1:
            split.append((tone, title, sub, lines))  # étape courte : inchangée
            continue
        # Étape longue : « titre (1/n) » puis « titre (suite i/n) ».
        for i, part in enumerate(parts):
            split.append((tone, title + (_(" (suite %d/%d)") % (i + 1, len(parts)) if i else " (1/%d)" % len(parts)), sub, part))
    steps = split

    sw, rw = 520, 380  # largeurs des colonnes « pipeline » et « résultat »
    x0 = 24  # abscisse de la colonne « entrée » (largeur 220)
    xs = x0 + 220 + 40  # abscisse de la colonne pipeline (après 40 px d'espace)
    nf = len(ch.get("finals_all") or ch["finals"])  # flèches pipeline -> sourcetypes finaux
    # Espace pour les flèches coudées : un couloir vertical propre par flèche (aucune superposition).
    rx = xs + sw + max(60, 24 + LANE * nf)
    W = rx + rw + 24
    cv = Canvas(W, 400, _("Indexation pas à pas — %s") % ch["sourcetype"])
    column_header(cv, x0, 220, _("Entrée"), _("relais syslog → HEC") if hec else _("input API"), "collect")
    column_header(cv, xs, sw, _("Pipeline d'indexation (%s)") % ch.get("tier", "HF"), _("ordre d'exécution Splunk"), "parse")
    column_header(cv, rx, rw, _("Résultat"), _("sourcetype · index · métadonnées · filtres"), "search")
    cv.box_auto(x0, 76, 220, "collect", ch["sourcetype"],
                [_("sourcetype initial"), _("fixé par le relais") if hec else _("fixé par l'input")], min_h=70)
    y = 76  # ordonnée courante de la colonne pipeline
    if steps:
        cv.line([(x0 + 220, 98), (xs, 98)], C["line"], 1.3, True)  # entrée → 1re étape (y = 76 + 22)
    # Étapes empilées verticalement et numérotées ; la ligne de sous-titre prend la couleur de l'étape.
    for i, (tone, title, sub, lines) in enumerate(steps):
        h = cv.box_auto(xs, y, sw, tone, "%d. %s" % (i + 1, title), [(sub, C[tone][0])] + list(lines),
                        12.5, 9.5, mono_lines=True)
        y += h + 14
        if i < len(steps) - 1:
            # Flèche verticale dans l'espace de 14 px entre deux étapes, au centre de la colonne.
            cv.line([(xs + sw / 2, y - 14), (xs + sw / 2, y - 1)], C["line"], 1.3, True)
    if not steps:
        y += cv.box_auto(xs, 76, sw, "collect", _("Aucune directive d'indexation"), [_("valeurs par défaut Splunk")]) + 14

    ry = 76  # ordonnée courante de la colonne résultat
    finals = ch.get("finals_all") or ch["finals"]  # tous les sourcetypes finaux si disponibles
    for fi, f in enumerate(finals):
        h = cv.box_auto(rx, ry, rw, "search", "sourcetype = " + f["sourcetype"],
                        [_cond_text(f)] + ([_("via ") + f["via"]] if f.get("via") else []), 12.5, 9.5, True)
        # Flèche coudée du pipeline vers chaque sourcetype final : point de départ et couloir vertical propres,
        # pour qu'aucune flèche n'en recouvre une autre.
        sy = 90 + 6 * fi
        # Couloirs en ordre inverse (première flèche à droite) : flèches descendantes sans aucun croisement.
        lx = xs + sw + 12 + LANE * (nf - 1 - fi)
        cv.line([(xs + sw, sy), (lx, sy), (lx, ry + 22), (rx, ry + 22)], C["search"][0], 1.3, True)
        ry += h + 12
    for d in ch.get("default_indexes", []):
        h = cv.box_auto(rx, ry, rw, "index", _("index par défaut = %s") % d["index"],
                        [_hosts_text(d)], 12.5, 9.5, True)
        ry += h + 12
    if not ch.get("default_indexes"):
        h = cv.box_auto(rx, ry, rw, "index", _("index par défaut : non renseigné"),
                        [(_("fournir la lookup des relais ou les inputs des HF"), "#B45309")], 12.5, 9.5)
        ry += h + 12
    # Exceptions d'index (réécriture de _MetaData:Index par une transform).
    for it in ch["indexes"]:
        h = cv.box_auto(rx, ry, rw, "index", _("index = %s (exception)") % it["index"],
                        [_("toujours") if not it["condition"] else _("si REGEX %s") % it["condition"],
                         _("via ") + it["via"]], 12.5, 9.5, True)
        ry += h + 12
    # Filtres de queue ; pour nullQueue, le titre précise que l'événement est supprimé.
    for d in ch["drops"]:
        h = cv.box_auto(rx, ry, rw, "drop", _("%s (événement supprimé)") % d["queue"] if d["queue"] == "nullQueue" else d["queue"],
                        [_("toujours") if not d["condition"] else _("si REGEX %s") % d["condition"],
                         _("via ") + d["via"]], 12.5, 9.5, True)
        ry += h + 12
    # Métadonnées réécrites (host, source…).
    for m in ch["meta"]:
        h = cv.box_auto(rx, ry, rw, "parse", "%s = %s" % (m["field"], m["value"]),
                        [_("toujours") if not m["condition"] else _("si REGEX %s") % m["condition"],
                         _("via ") + m["via"]], 12.5, 9.5, True)
        ry += h + 12
    cv.h = int(max(ry, y) + 20)  # bas de la colonne la plus longue + marge de 20 px
    return cv


# ------------------------------------------------------------------ bandeau de recherche

def search_strip(sd):
    """Ordre des opérations de recherche pour un sourcetype final — listes complètes.

    sd : documentation d'un sourcetype final (clés fields, kv_mode, cim, sourcetype).
    Une cellule par méthode d'extraction, de gauche à droite dans l'ordre d'évaluation Splunk, puis
    une cellule CIM ; toutes les cellules ont la même hauteur. Retour : Canvas.
    """
    # (méthode, titre de cellule, ton) dans l'ordre d'évaluation à la recherche.
    order = [("INDEXED", _("Champs indexés"), "index"), ("EXTRACT", "EXTRACT", "search"), ("REPORT", "REPORT", "search"),
             ("KV_MODE", "KV_MODE", "search"), ("FIELDALIAS", "FIELDALIAS", "search"), ("EVAL", "EVAL", "search"),
             ("LOOKUP", "LOOKUP", "search")]
    rows = sd["fields"]
    cells = []  # tuples (titre, ton, sous-titre, lignes)
    for m, title, tone in order:
        rs = [r for r in rows if r["method"] == m]  # champs produits par cette méthode
        if m == "KV_MODE":
            # Cellule toujours présente : la valeur de KV_MODE est utile même sans champ associé.
            cells.append((title, tone, "", ["KV_MODE = %s" % (sd["kv_mode"] or "auto")] +
                          ([] if rs else [_("aucun champ automatique")])))
            continue
        if not rs:
            continue  # méthode inutilisée : pas de cellule
        names = []
        if m in ("REPORT", "LOOKUP"):
            # Liste les transforms/lookups utilisés (sans doublon), puis « → » les champs produits (triés).
            key = "transform" if m == "REPORT" else "lookup"
            for r in rs:
                n = r["where"].get(key)
                if n and n not in names:
                    names.append(n)
            body = ["→ " + ", ".join(sorted(set(r["field"] for r in rs)))]
            lines = names + body
        else:
            # Autres méthodes : noms des champs, sans doublon, dans l'ordre d'origine.
            for r in rs:
                if r["field"] not in names:
                    names.append(r["field"])
            lines = [", ".join(names)]
        cells.append((title, tone, _("%d champ(s)") % len(rs), lines))
    # Datasets CIM : « modèle » si le dataset est la racine, sinon « modèle.dataset » ; sans doublon.
    cim = []
    for c in sd.get("cim", []):
        for d in c["datasets"]:
            k = d["dataset"] if d["model"] == d["dataset"] else "%s.%s" % (d["model"], d["dataset"])
            if k not in cim:
                cim.append(k)
    cells.append(("CIM", "cim", _("%d dataset(s)") % len(cim), cim or [_("aucun")]))
    n = len(cells)
    cw, gap = (230 if n <= 5 else 200), 22  # cellules plus étroites au-delà de 5 pour limiter la largeur
    W = 24 + n * (cw + gap) - gap + 24  # marges de 24 px de chaque côté
    cv = Canvas(W, 200, _("Ordre d'extraction à la recherche — %s") % sd["sourcetype"])
    cv.text(24, 24, "sourcetype = %s" % sd["sourcetype"], 13, C["ink"], "bold")
    cv.text(24, 41, _("ordre d'évaluation Splunk à la recherche (gauche → droite)"), 10.5, C["muted"])
    # Hauteur commune : la plus grande hauteur de cellule, 90 px au minimum.
    hs = [cv.box_lines(cw, t, ([(s, C[tone][0])] if s else []) + l, 12.5, 9.5)[2] for t, tone, s, l in cells]
    H = max(hs + [90])
    x = 24
    for i, (title, tone, sub, lines) in enumerate(cells):
        # Le sous-titre (nombre de champs) est affiché en première ligne, dans la couleur de la cellule.
        cv.box_auto(x, 56, cw, tone, title, ([(sub, C[tone][0])] if sub else []) + lines, 12.5, 9.5, min_h=H)
        if i:
            # Flèche dans l'espace entre la cellule précédente et celle-ci (1-2 px de retrait aux extrémités).
            cv.line([(x - gap + 1, 80), (x - 2, 80)], C["line"], 1.3, True)
        x += cw + gap
    cv.h = int(56 + H + 20)  # haut des cellules + hauteur commune + marge basse
    return cv
