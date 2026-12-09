"""Elaborazione locale dei disegni: pulizia dello sfondo, render SVG e confronto geometrico.

Nessuna dipendenza da API o .env: tutto qui costa zero token.
"""

import re
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pymupdf
from PIL import Image
from scipy import ndimage

from typst_utils import compila

LATO_LAVORO_PX = 1200      # lato lungo a cui vengono portati i ritagli piccoli
INGRANDIMENTO_MAX = 4
# Confronto: frazioni del lato lungo del disegno. Le curve vogliono una tolleranza stretta,
# le etichette larga (un font non ricalca mai la grafia: a leggerle pensa il revisore).
LATO_STRUTTURA = 0.15      # un segno connesso più esteso di così è una curva/asse, sotto è un'etichetta
TOLLERANZA_STRUTTURA = 0.015
TOLLERANZA_ETICHETTE = 0.06
BUCO_MAX_STRUTTURA = 0.025
BUCO_MAX_ETICHETTE = 0.04
SPOSTAMENTO_MAX = 0.02     # uno spostamento rigido dell'intero disegno non è un difetto


# ==========================================
# PULIZIA DELLO SFONDO
# ==========================================
def _soglia_otsu(valori):
    isto, bordi = np.histogram(valori, bins=128)
    centri = (bordi[:-1] + bordi[1:]) / 2
    peso = np.cumsum(isto).astype(float)
    somma = np.cumsum(isto * centri)
    resto = peso[-1] - peso
    with np.errstate(divide="ignore", invalid="ignore"):
        varianza = peso * resto * (somma / peso - (somma[-1] - somma) / resto) ** 2
    return float(centri[np.nanargmax(varianza)])


def _nel_disegno(oggetti, validi, riquadro, dimensioni):
    """Quali segni fanno parte del disegno: quelli che il riquadro tocca e, sulla stessa riga, quelli
    accanto (un riquadro un po' stretto non deve mangiarsi la prima lettera di un'etichetta)."""
    x0, y0, x1, y1 = riquadro
    r = np.array([(s[1].start, s[0].start, s[1].stop, s[0].stop) for s in oggetti], dtype=float)
    cx, cy = (r[:, 0] + r[:, 2]) / 2, (r[:, 1] + r[:, 3]) / 2
    dentro = (cx >= x0) & (cx <= x1) & (cy >= y0) & (cy <= y1)
    # Un segno a cavallo del bordo sinistro o destro è un'etichetta; sopra e sotto è la riga di testo vicina.
    dentro |= (r[:, 0] < x1) & (r[:, 2] > x0) & (cy >= y0) & (cy <= y1)
    massimo = 0.04 * max(dimensioni)
    while True:
        nuovi = dentro.copy()
        for i in np.nonzero(~dentro & validi & (cy >= y0) & (cy <= y1))[0]:
            vicini = dentro & validi
            stessa_riga = (np.minimum(r[:, 3], r[i, 3]) - np.maximum(r[:, 1], r[i, 1])) > 0
            distanza = np.maximum(r[:, 0] - r[i, 2], r[i, 0] - r[:, 2])
            # Vicino a un segno piccolo (una lettera): accanto a un asse ci può essere testo estraneo.
            lettera = (r[:, 2] - r[:, 0] < 0.15 * max(dimensioni)) & (r[:, 3] - r[:, 1] < 0.15 * max(dimensioni))
            nuovi[i] = (vicini & stessa_riga & lettera & (distanza < massimo)).any()
        if (nuovi == dentro).all():
            return dentro
        dentro = nuovi


def pulisci_ritaglio(img, riquadro=None):
    """Toglie carta e quadretti: restituisce un RGBA con i soli tratti di penna.

    riquadro: (left, top, right, bottom) del disegno dentro `img`, senza margine. I segni
    che stanno tutti fuori (testo delle righe vicine) vengono cancellati.
    """
    img = img.convert("RGB")
    scala = float(np.clip(LATO_LAVORO_PX / max(img.size), 1, INGRANDIMENTO_MAX))
    img = img.resize((round(img.width * scala), round(img.height * scala)), Image.LANCZOS)
    rgb = np.asarray(img).astype(float)

    # La carta è il colore chiaro dominante nei dintorni: dividendo spariscono ombre e tinta.
    # Percentile su copia ridotta: stesso risultato, molto più veloce.
    passo = max(1, max(img.size) // 150)
    ridotta = rgb[::passo, ::passo]
    carta = np.stack([ndimage.percentile_filter(ridotta[..., c], 80, size=31) for c in range(3)], axis=-1)
    carta = np.stack([np.asarray(Image.fromarray(carta[..., c]).resize(img.size, Image.BILINEAR))
                      for c in range(3)], axis=-1)
    norm = np.clip(rgb / np.maximum(carta, 1), 0, 1)

    # Luminanza: quadretti ed evidenziatore sono chiari, la penna (anche colorata) è scura.
    scuro = 1 - norm @ np.array([0.299, 0.587, 0.114])
    soglia = float(np.clip(_soglia_otsu(scuro[scuro > 0.03]) if (scuro > 0.03).any() else 0.3, 0.16, 0.40))

    # Isteresi: un tratto debole resta solo se collegato a un tratto deciso.
    etichette, n = ndimage.label(scuro > soglia * 0.8, structure=np.ones((3, 3)))
    if n == 0:
        raise ValueError("nessun tratto riconoscibile nel ritaglio")
    massimi = ndimage.maximum(scuro, etichette, range(1, n + 1))
    aree = ndimage.sum_labels(np.ones_like(scuro), etichette, range(1, n + 1))
    tieni = (massimi > soglia * 1.25) & (aree > 4 * scala)
    # Un tratto più leggero attaccato (pochi pixel) a uno deciso è un pezzo dello stesso segno scritto con meno
    # pressione, es. l'asta di un "+": senza, "+m" diventerebbe "-m". Resta escluso ciò che è chiaro come i quadretti.
    forti = np.concatenate([[False], tieni])[etichette]
    toccati = np.unique(etichette[ndimage.binary_dilation(forti, iterations=max(2, round(2 * scala)))])
    attaccati = np.zeros(n, dtype=bool)
    attaccati[toccati[toccati > 0] - 1] = True
    tieni |= attaccati & (massimi > soglia) & (aree > 2 * scala)
    if riquadro:
        tieni &= _nel_disegno(ndimage.find_objects(etichette), tieni, [v * scala for v in riquadro], img.size)
    maschera = np.concatenate([[False], tieni])[etichette]
    if not maschera.any():
        raise ValueError("nessun tratto riconoscibile nel ritaglio")

    alfa = np.clip((scuro - soglia * 0.7) / (soglia * 0.6), 0, 1)
    alfa *= ndimage.binary_dilation(maschera, iterations=max(1, round(scala / 2)))
    # Colore della penna senza il bianco della carta mescolato sui bordi.
    a = np.maximum(alfa, 0.15)[..., None]
    colore = np.clip((norm - (1 - a)) / a, 0, 1)
    out = Image.fromarray(np.dstack([colore * 255, alfa * 255]).astype(np.uint8), "RGBA")

    ys, xs = np.nonzero(maschera)
    m = round(6 * scala)
    return out.crop((max(0, xs.min() - m), max(0, ys.min() - m),
                     min(out.width, xs.max() + m), min(out.height, ys.max() + m)))


def su_bianco(img):
    """Appiattisce un RGBA su sfondo bianco (per Gemini e per i confronti)."""
    sfondo = Image.new("RGB", img.size, "white")
    sfondo.paste(img, mask=img.getchannel("A"))
    return sfondo


# ==========================================
# SVG
# ==========================================
def estrai_svg(testo):
    """Isola il tag <svg>, forza il namespace corretto e verifica che sia XML valido."""
    m = re.search(r"<svg\b.*?</svg>", testo, re.DOTALL | re.IGNORECASE)
    if not m:
        raise ValueError("nessun tag <svg> nella risposta")
    svg = m.group(0)
    apertura = re.match(r"<svg\b[^>]*>", svg, re.IGNORECASE).group(0)
    # width/height tolti: comandano il viewBox e la larghezza scelta in Typst.
    nuova = re.sub(r'\s(?:xmlns|width|height)="[^"]*"', "", apertura)
    svg = '<svg xmlns="http://www.w3.org/2000/svg"' + nuova[4:] + svg[len(apertura):]
    ET.fromstring(svg)  # solleva ParseError se l'XML è rotto
    return svg


def verifica_viewbox(svg, larghezza, altezza):
    """Il viewBox deve essere quello richiesto, altrimenti i due disegni non sono sovrapponibili."""
    m = re.search(r'<svg\b[^>]*\sviewBox="([^"]+)"', svg)
    valori = [float(v) for v in re.split(r"[\s,]+", m.group(1).strip())] if m else []
    attesi = [0, 0, larghezza, altezza]
    if len(valori) != 4 or any(abs(v - a) > 2 for v, a in zip(valori, attesi)):
        raise ValueError(f"viewBox {valori} invece di {attesi}")


def renderizza_svg(svg, dimensioni):
    """Disegna l'SVG con Typst (lo stesso motore del PDF finale) su sfondo bianco."""
    larghezza, altezza = dimensioni
    with tempfile.TemporaryDirectory() as tmp:
        cartella = Path(tmp)
        (cartella / "d.svg").write_text(svg, encoding="utf-8")
        (cartella / "d.typ").write_text(
            f"#set page(width: {larghezza}pt, height: {altezza}pt, margin: 0pt)\n"
            f'#image("d.svg", width: 100%, height: 100%, fit: "contain")\n', encoding="utf-8")
        ok, output = compila(cartella, "d.typ")
        if not ok:
            raise ValueError(f"SVG illeggibile: {output[:200]}")
        with pymupdf.open(cartella / "d.pdf") as doc:
            pix = doc[0].get_pixmap()
            return Image.frombytes("RGB", (pix.width, pix.height), pix.samples).resize(dimensioni)


# ==========================================
# CONFRONTO GEOMETRICO
# ==========================================
def _famiglie(img):
    """Maschere dei tratti per famiglia di colore: un tratto rosso deve trovare un tratto rosso."""
    rgb = np.asarray(img.convert("RGB")).astype(int)
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    inchiostro = rgb.min(axis=-1) < 170
    colorato = inchiostro & (rgb.max(axis=-1) - rgb.min(axis=-1) > 60)
    rosso = colorato & (r > g) & (r > b)
    return {"rosso": rosso, "blu/verde": colorato & ~rosso, "tutti": inchiostro}


def _struttura(inchiostro, lato):
    """Maschera dei segni grandi (assi, curve) distinti dalle etichette."""
    etichette, _ = ndimage.label(inchiostro, structure=np.ones((3, 3)))
    grandi = [False] + [max(s.stop - s.start for s in o) > LATO_STRUTTURA * lato
                        for o in ndimage.find_objects(etichette)]
    return np.array(grandi)[etichette]


def _buco(da, verso, raggio):
    """Estensione del più grande tratto di `da` che non ha corrispondenza in `verso`."""
    lontani = da & (ndimage.distance_transform_edt(~verso) > raggio) if verso.any() else da
    etichette, _ = ndimage.label(lontani, structure=np.ones((3, 3)))
    return max((max(s.stop - s.start for s in o) for o in ndimage.find_objects(etichette)), default=0)


def _allinea(originale, render):
    """Trasla il render dove combacia meglio con l'originale (entro SPOSTAMENTO_MAX)."""
    massimo = round(SPOSTAMENTO_MAX * max(originale.size))
    passo = max(1, massimo // 6)
    distanza = ndimage.distance_transform_edt(~_famiglie(originale)["tutti"])
    ys, xs = np.nonzero(_famiglie(render)["tutti"])
    if not len(ys):
        return render
    ys, xs = ys[::5], xs[::5]
    h, w = distanza.shape
    spostamenti = range(-massimo, massimo + 1, passo)
    _, dx, dy = min((distanza[np.clip(ys + dy, 0, h - 1), np.clip(xs + dx, 0, w - 1)].mean(), dx, dy)
                    for dx in spostamenti for dy in spostamenti)
    allineato = Image.new("RGB", render.size, "white")
    allineato.paste(render, (dx, dy))
    return allineato


def confronto_geometrico(originale, render, larghezza=1.0):
    """Confronta i tratti sovrapponendo i disegni. Restituisce (accettabile, elenco dei difetti).

    larghezza moltiplica tolleranze e buchi ammessi: 1 = severo, valori più alti scartano solo i guasti grossi.
    """
    render = _allinea(originale, render)
    lato = max(originale.size)
    minimo = 0.0005 * originale.width * originale.height  # sotto: solo rumore di colore sui bordi
    fam_o, fam_r = _famiglie(originale), _famiglie(render)
    strut_o, strut_r = _struttura(fam_o["tutti"], lato), _struttura(fam_r["tutti"], lato)
    difetti = []
    for nome in fam_o:
        for da, verso, strut, testo in ((fam_o[nome], fam_r[nome], strut_o, "nell'SVG manca"),
                                        (fam_r[nome], fam_o[nome], strut_r, "l'SVG ha in più")):
            for parte, cosa, tolleranza, massimo in (
                    (da & strut, "una parte di curva o asse", TOLLERANZA_STRUTTURA, BUCO_MAX_STRUTTURA),
                    (da & ~strut, "un'etichetta o un segno", TOLLERANZA_ETICHETTE, BUCO_MAX_ETICHETTE)):
                if parte.sum() < minimo:
                    continue
                buco = _buco(parte, verso, tolleranza * larghezza * lato)
                if buco > massimo * larghezza * lato:
                    difetti.append(f"{testo} {cosa} (colore: {nome}, estensione {buco / lato:.1%})")
    return not difetti, difetti
