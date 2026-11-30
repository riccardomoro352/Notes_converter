"""Motore di digitalizzazione appunti: testo, formule e disegni -> Typst -> PDF.

Pipeline per ogni pagina (le pagine girano in parallelo):
  1. Mathpix: testo e formule (in cache su disco: la stessa pagina non si ripaga)
  2. Gemini "layout": riquadri dei disegni + corpo Typst, in una sola chiamata
  3. Gemini "svg": tutti i disegni della pagina in una sola chiamata, solo se ce ne sono.
     Gli SVG che non superano il confronto geometrico locale cedono il posto all'originale ripulito
  4. compilazione; Gemini "riparazione" solo se correzioni e cache locali non bastano
  5. Gemini "revisione": contenuti, impaginazione e disegni, in una sola chiamata
Quindi 2 chiamate Gemini per pagina, 3 se ci sono disegni, più le eventuali riparazioni.
Infine le pagine vengono unite in documento_finale.typ e compilate, e il costo viene riepilogato.

Moduli collegati:
  comune.py              configurazione, client Gemini con retry/backoff, logging
  costi.py               registro dei costi della run e storico
  correzioni_typst.py    correzioni deterministiche del codice Typst
  memoria_*.py           regole apprese e riparazioni note
  disegni.py             pulizia dei ritagli, render SVG e confronto geometrico (zero token)
  prompts/*.txt          testi dei prompt
"""

import base64
import hashlib
import json
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime

import pymupdf
import requests
from PIL import Image, ImageOps
from pydantic import BaseModel

from comune import (
    BASE_DIR, CARTELLA_OUTPUT, CODICI_RITENTABILI, FILE_LOG, TENTATIVI_API,
    attesa_backoff, carica_prompt, chiedi_gemini, configura_log, estrai_blocco_codice, log,
)
from correzioni_typst import normalizza_corpo
from costi import nel_contesto, nuova_run, registro
from disegni import (
    confronto_geometrico, estrai_svg, pulisci_ritaglio, renderizza_svg, su_bianco, verifica_viewbox,
)
from memoria_regole import MemoriaRegole, carica_regole
from memoria_riparazioni import MemoriaRiparazioni
from trainer_memoria import conta_log_da_processare, consolida_regole, estrai_regole
from typst_utils import INTESTAZIONE, MARCATORE_CORPO, compila, messaggio_errore, riga_errore

# ==========================================
# CONFIGURAZIONE
# ==========================================
MATHPIX_APP_ID = os.getenv("MATHPIX_APP_ID")
MATHPIX_APP_KEY = os.getenv("MATHPIX_APP_KEY")
MATHPIX_URL = "https://api.mathpix.com/v3/text"
MATHPIX_TIMEOUT_S = 60

CARTELLA_CACHE_MATHPIX = BASE_DIR / "cache_mathpix"

USA_MATHPIX = True             # False = Gemini trascrive testo e formule direttamente dalla foto
USA_SELF_HEALING = True        # riparazione automatica degli errori di compilazione
USA_CONTROLLO_VISIVO = True    # 1 revisione per pagina. Senza, i disegni restano gli originali ripuliti
USA_SVG = True                 # False = sempre i disegni originali ripuliti (una chiamata in meno)

DPI_PDF = 200                  # rasterizzazione dei PDF in input
DPI_CONTROLLO = 150            # render usato nel controllo visivo
MAX_RENDER_CONTROLLO = 3       # fogli renderizzati inviati al controllo visivo
MARGINE_RITAGLIO = 0.03        # attorno al riquadro di Gemini (frazione del lato lungo della pagina)

MAX_PAGINE_PARALLELE = 3       # occhio ai rate limit dell'account Gemini

# Manutenzione automatica della memoria a fine documento (dopo che il PDF è pronto).
AUTO_TRAINER = True
SOGLIA_TRAINER = 15            # errori nuovi nel log che fanno partire il trainer (= 1 chiamata)
SOGLIA_CONSOLIDA = 25          # regole oltre le quali, dopo il trainer, vengono consolidate

MAX_RIPARAZIONI_PAGINA = 5
MAX_STESSO_ERRORE = 3          # chiamate spese sullo stesso errore prima di arrendersi

_lock_log = threading.Lock()

# ==========================================
# PROMPT (istruzioni statiche -> system_instruction, così il prefisso è cacheable)
# ==========================================
PROMPT_LAYOUT = carica_prompt("layout")
PROMPT_SVG = carica_prompt("svg")
PROMPT_RIPARAZIONE = carica_prompt("riparazione")
PROMPT_VISIVO = carica_prompt("visivo")


# ==========================================
# SCHEMI DI OUTPUT STRUTTURATO (Gemini)
# ==========================================
class Disegno(BaseModel):
    numero: int        # N del segnaposto "disegno_N" usato nel corpo
    box_2d: list[int]  # [ymin, xmin, ymax, xmax] normalizzati 0-1000


class LayoutPagina(BaseModel):
    numero_pagina_originale: str  # es. "42", vuoto se assente
    disegni: list[Disegno]
    corpo_typst: str


class SvgDisegno(BaseModel):
    numero: int
    svg: str


class SvgPagina(BaseModel):
    disegni: list[SvgDisegno]


class Modifica(BaseModel):
    trova: str        # testo esatto, presente una sola volta nel corpo
    sostituisci: str


class Riparazione(BaseModel):
    modifiche: list[Modifica]


class Revisione(BaseModel):
    modifiche: list[Modifica]
    disegni_infedeli: list[int]


# ==========================================
# UTILITÀ
# ==========================================
def apri_immagine(percorso):
    """Carica l'immagine in memoria e chiude subito il file (evita lock su Windows)."""
    with Image.open(percorso) as im:
        return im.copy()


_RX_SEGNAPOSTO = re.compile(r'"disegno_(\d+)(?:\.\w+)?"')


def segnaposto(corpo):
    """Numeri dei disegni citati nel corpo, in ordine e con le ripetizioni."""
    return [int(n) for n in _RX_SEGNAPOSTO.findall(corpo)]


def applica_modifica(corpo, modifica):
    """Applica una modifica; None se è ambigua, non trovata, o se perde o duplica un disegno."""
    if not modifica.trova.strip() or corpo.count(modifica.trova) != 1:
        return None
    nuovo = corpo.replace(modifica.trova, modifica.sostituisci)
    return nuovo if sorted(segnaposto(nuovo)) == sorted(segnaposto(corpo)) else None


def zona_modificata(prima, dopo, contesto=2):
    """Le righe cambiate tra due versioni, con un po' di contesto: (prima, dopo)."""
    a, b = prima.split("\n"), dopo.split("\n")
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    j = 0
    while j < min(len(a), len(b)) - i and a[-1 - j] == b[-1 - j]:
        j += 1
    i, j = max(0, i - contesto), max(0, j - contesto)
    return "\n".join(a[i:len(a) - j]), "\n".join(b[i:len(b) - j])


# ==========================================
# MEMORIA: LOG ERRORI (le regole sono in memoria_regole.py)
# ==========================================
def salva_log_errore(errore_typst, codice_rotto, codice_riparato, sorgente_completo):
    nuovo_log = {
        "timestamp": datetime.now().isoformat(),
        "errore": errore_typst.strip(),
        "rotto": codice_rotto,          # finestra inviata a Gemini (va nel prompt del trainer)
        "riparato": codice_riparato,
        "sorgente": sorgente_completo,  # pagina intera: serve a verificare le correzioni apprese
        "processato": False,  # usato da trainer_memoria.py
    }
    with _lock_log:  # le pagine girano in parallelo
        try:
            logs = json.loads(FILE_LOG.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            logs = []
        logs.append(nuovo_log)
        FILE_LOG.write_text(json.dumps(logs, indent=4, ensure_ascii=False), encoding="utf-8")


# ==========================================
# STATO DI UNA PAGINA
# ==========================================
@dataclass
class Pagina:
    num: int
    img: object        # Path del PNG della pagina
    cartella: object   # Path della cartella del job
    memoria: MemoriaRegole            # regole apprese (lette una volta per documento)
    riparazioni: MemoriaRiparazioni   # riparazioni passate: cache ed esempi
    grafici: dict = field(default_factory=dict)    # N -> file da inserire al posto di "disegno_N"
    ripuliti: dict = field(default_factory=dict)   # N -> disegno originale ripulito
    confronti: dict = field(default_factory=dict)  # N -> immagine originale/SVG, per la revisione
    corpo: str = ""
    numero_originale: str = ""  # numero di pagina scritto sugli appunti

    @property
    def nome(self):
        return f"pagina_{self.num}"

    @property
    def tag(self):
        return f"[pag {self.num}]"

    def parametri(self):
        """Intestazione del foglio con il riferimento alla pagina degli appunti originali."""
        if not self.numero_originale:
            return "#set page(header: none)\n"
        return (f'#set page(header: align(right, text(size: 8pt, fill: luma(130))'
                f'[Appunti originali · p. {self.numero_originale}]))\n')

    def prefisso(self):
        return INTESTAZIONE + self.parametri() + MARCATORE_CORPO

    def sorgente(self):
        return self.prefisso() + self.corpo_risolto() + "\n"

    def corpo_risolto(self):
        """Il corpo con i file veri al posto dei segnaposto "disegno_N"."""
        return _RX_SEGNAPOSTO.sub(lambda m: f'"{self.grafici[int(m.group(1))].name}"'
                                  if int(m.group(1)) in self.grafici else m.group(0), self.corpo)


# ==========================================
# FASE 0: RASTERIZZAZIONE INPUT
# ==========================================
def rasterizza_input(file_input, cartella):
    """Converte l'input (PDF o immagine) in un PNG per pagina."""
    pagine = []
    if str(file_input).lower().endswith(".pdf"):
        with pymupdf.open(str(file_input)) as doc:
            for i, pagina in enumerate(doc, 1):
                percorso = cartella / f"pagina_{i}.png"
                pagina.get_pixmap(dpi=DPI_PDF).save(percorso)
                pagine.append(percorso)
    else:
        # Riscrive sempre in PNG reale (anche se l'input è JPEG) e raddrizza le foto dal telefono.
        percorso = cartella / "pagina_1.png"
        with Image.open(file_input) as im:
            im = ImageOps.exif_transpose(im).convert("RGBA")
            sfondo = Image.new("RGB", im.size, "white")  # la trasparenza diventa bianca, non nera
            sfondo.paste(im, mask=im.getchannel("A"))
            sfondo.save(percorso)
        pagine.append(percorso)
    return pagine


# ==========================================
# FASE 1: MATHPIX
# ==========================================
def estrai_testo_mathpix(percorso_png, tag):
    dati_png = percorso_png.read_bytes()
    in_cache = CARTELLA_CACHE_MATHPIX / f"{hashlib.sha256(dati_png).hexdigest()}.txt"
    if in_cache.exists():
        log.info(f"   {tag} ♻️ Mathpix: pagina già letta, uso la cache.")
        return in_cache.read_text(encoding="utf-8")

    headers = {"app_id": MATHPIX_APP_ID, "app_key": MATHPIX_APP_KEY}
    payload = {
        "src": "data:image/png;base64," + base64.b64encode(dati_png).decode("ascii"),
        "formats": ["text"],
        "math_inline_delimiters": ["$", "$"],
        "math_display_delimiters": ["\\[", "\\]"],
    }
    ultimo_errore = None
    for tentativo in range(TENTATIVI_API):
        try:
            r = requests.post(MATHPIX_URL, headers=headers, json=payload, timeout=MATHPIX_TIMEOUT_S)
        except requests.RequestException as e:
            registro().fallita("mathpix", addebito_incerto=True)
            ultimo_errore = e
        else:
            if r.ok:
                dati = r.json()
                if "error" in dati:
                    registro().fallita("mathpix", addebito_incerto=False)
                    log.error(f"   {tag} ❌ Mathpix: {dati['error']}")
                    return None
                testo = dati.get("text", "")
                registro().mathpix(testo)
                log.info(f"   {tag} ✅ Mathpix OK: {len(testo)} caratteri.")
                if testo:
                    CARTELLA_CACHE_MATHPIX.mkdir(exist_ok=True)
                    in_cache.write_text(testo, encoding="utf-8")
                return testo
            registro().fallita("mathpix", addebito_incerto=False)
            if r.status_code not in CODICI_RITENTABILI:
                log.error(f"   {tag} ❌ Mathpix HTTP {r.status_code}: {r.text[:200]}")
                return None
            ultimo_errore = f"HTTP {r.status_code}"
        if tentativo < TENTATIVI_API - 1:
            time.sleep(attesa_backoff(tentativo))
    log.error(f"   {tag} ❌ Mathpix non raggiungibile: {ultimo_errore}")
    return None


# ==========================================
# FASE 2: LAYOUT TYPST + RIQUADRI DEI DISEGNI
# ==========================================
def genera_layout(pagina, img, testo_mathpix):
    if testo_mathpix:
        richiesta = f"TESTO GREZZO DA CORREGGERE (Mathpix):\n{testo_mathpix}"
    else:
        richiesta = "Testo Mathpix non disponibile: trascrivi tu testo e formule direttamente dalla foto."

    risultato = chiedi_gemini(
        "layout", [pagina.memoria.blocco_pertinenti(testo_mathpix) + richiesta, img],
        PROMPT_LAYOUT + pagina.memoria.blocco_sistema(), LayoutPagina,
    )
    pagina.numero_originale = re.sub(r"[^\w-]", "", risultato.numero_pagina_originale)[:10]
    pagina.corpo = normalizza_corpo(estrai_blocco_codice(risultato.corpo_typst))
    log.info(f"   {pagina.tag} ✅ Layout OK: {len(pagina.corpo)} caratteri, {len(risultato.disegni)} disegni"
             f"{f', pagina originale {pagina.numero_originale}' if pagina.numero_originale else ''}.")
    return risultato.disegni


# ==========================================
# FASE 3: DISEGNI (ritaglio ripulito, SVG se fedele)
# ==========================================
def ritaglia_disegni(img, disegni, pagina):
    """Ritaglia e ripulisce ogni disegno. Restituisce {numero: ritaglio grezzo} di quelli ripuliti."""
    width, height = img.size
    margine = round(MARGINE_RITAGLIO * max(img.size))
    grezzi = {}
    for d in disegni:
        if len(d.box_2d) != 4 or d.numero in pagina.grafici:
            continue
        ymin, xmin, ymax, xmax = d.box_2d
        x0, y0 = max(0, xmin / 1000 * width), max(0, ymin / 1000 * height)
        x1, y1 = min(width, xmax / 1000 * width), min(height, ymax / 1000 * height)
        if x1 - x0 < 10 or y1 - y0 < 10:
            continue
        left, top = int(max(0, x0 - margine)), int(max(0, y0 - margine))
        ritaglio = img.crop((left, top, int(min(width, x1 + margine)), int(min(height, y1 + margine))))
        percorso = pagina.cartella / f"disegno_p{pagina.num}_{d.numero}.png"
        ritaglio.save(percorso)
        pagina.grafici[d.numero] = percorso
        try:
            ripulito = pulisci_ritaglio(ritaglio, (x0 - left, y0 - top, x1 - left, y1 - top))
        except Exception as e:
            log.warning(f"   {pagina.tag} ⚠️ {percorso.name}: pulizia dello sfondo fallita, uso il ritaglio ({e})")
            pagina.ripuliti[d.numero] = percorso
            continue
        percorso_ripulito = percorso.with_name(f"{percorso.stem}_ripulito.png")
        ripulito.save(percorso_ripulito)
        pagina.grafici[d.numero] = pagina.ripuliti[d.numero] = percorso_ripulito
        grezzi[d.numero] = ritaglio
    return grezzi


def allinea_segnaposto(pagina):
    """Ogni segnaposto deve avere un file e ogni disegno un segnaposto: si sistema in locale, senza AI."""
    citati = segnaposto(pagina.corpo)
    for n in set(citati) - set(pagina.grafici):
        vuoto = pagina.cartella / "vuoto.png"
        Image.new("RGBA", (10, 1), (0, 0, 0, 0)).save(vuoto)
        pagina.grafici[n] = pagina.ripuliti[n] = vuoto
        log.warning(f"   {pagina.tag} ⚠️ disegno_{n}: riquadro mancante o non valido, il disegno NON è nel PDF.")
    for n in sorted(set(pagina.grafici) - set(citati)):
        pagina.corpo += f'\n\n#figura("disegno_{n}")'
        log.warning(f"   {pagina.tag} ⚠️ disegno_{n} non collocato nel testo: aggiunto in fondo alla pagina.")


def vettorializza(pagina, grezzi):
    """Una chiamata per tutti i disegni. Resta l'SVG solo se supera il confronto con l'originale;
    in ogni altro caso resta il disegno ripulito, già impostato in pagina.grafici."""
    # Senza revisione nessuno controllerebbe etichette, poli e frecce: inutile pagare gli SVG.
    if not (USA_SVG and USA_CONTROLLO_VISIVO and grezzi):
        return
    riferimenti = {n: su_bianco(apri_immagine(pagina.ripuliti[n])) for n in grezzi}
    contenuti = []
    for n, rif in riferimenti.items():
        contenuti += [f'DISEGNO {n} - viewBox richiesto: "0 0 {rif.width} {rif.height}"', rif, grezzi[n]]
    try:
        risposta = chiedi_gemini("svg", contenuti, PROMPT_SVG, SvgPagina)
    except Exception as e:
        log.warning(f"   {pagina.tag} ⚠️ SVG non generati, uso i disegni originali ripuliti ({e})")
        return
    proposte = {d.numero: d.svg for d in risposta.disegni}
    for n, rif in riferimenti.items():
        try:
            svg = estrai_svg(proposte.get(n, ""))
            verifica_viewbox(svg, *rif.size)
            render = renderizza_svg(svg, rif.size)
            fedele, difetti = confronto_geometrico(rif, render)
        except Exception as e:
            fedele, difetti = False, [str(e)]
        if not fedele:
            log.info(f"   {pagina.tag} 🖼️ disegno_{n}: SVG non fedele ({difetti[0]}), uso l'originale ripulito.")
            continue
        percorso = pagina.cartella / f"disegno_p{pagina.num}_{n}.svg"
        percorso.write_text(svg, encoding="utf-8")
        pagina.grafici[n] = percorso
        confronto = Image.new("RGB", (rif.width, rif.height * 2 + 20), "gray")
        confronto.paste(rif, (0, 0))
        confronto.paste(render, (0, rif.height + 20))
        pagina.confronti[n] = confronto
        log.info(f"   {pagina.tag} ✏️ disegno_{n}: SVG geometricamente fedele, in attesa di revisione.")


def usa_ripulito(pagina, n):
    pagina.grafici[n] = pagina.ripuliti[n]
    pagina.confronti.pop(n, None)


# ==========================================
# FASE 4: COMPILAZIONE, RIPARAZIONE E CONTROLLO DELLA PAGINA
# ==========================================
def compila_pagina(pagina):
    (pagina.cartella / f"{pagina.nome}.typ").write_text(pagina.sorgente(), encoding="utf-8")
    return compila(pagina.cartella, f"{pagina.nome}.typ")


def sostituisci_svg_rotto(pagina, errore):
    """Se Typst non riesce a leggere un SVG, ripiega sul disegno ripulito senza chiamare l'AI."""
    for n, file in pagina.grafici.items():
        if file.suffix == ".svg" and file.name in errore and "svg" in messaggio_errore(errore).lower():
            usa_ripulito(pagina, n)
            log.info(f"   {pagina.tag} 🔁 {file.name} illeggibile da Typst, uso il disegno ripulito.")
            return True
    return False


def ripara_pagina(pagina, errore):
    """Chiede a Gemini le sole modifiche da fare: questo errore e gli altri che riconosce nel corpo."""
    sorgente_rotto, prima = pagina.sorgente(), pagina.corpo
    richiesta = (pagina.memoria.blocco_pertinenti(errore, prima)
                 + pagina.riparazioni.esempi_simili(errore)
                 + f"ERRORE:\n{errore}\n\nCORPO:\n{prima}")
    risposta = chiedi_gemini("riparazione", [richiesta],
                             PROMPT_RIPARAZIONE + pagina.memoria.blocco_sistema(), Riparazione)
    corpo = prima
    for modifica in risposta.modifiche:
        corpo = applica_modifica(corpo, modifica) or corpo
    corpo = normalizza_corpo(corpo)
    if corpo == prima:
        log.warning(f"   {pagina.tag} ⚠️ Nessuna delle modifiche proposte è applicabile.")
        return
    pagina.corpo = corpo
    rotto, riparato = zona_modificata(prima, corpo)
    salva_log_errore(errore, rotto, riparato, sorgente_rotto)
    pagina.riparazioni.registra(errore, rotto, riparato)  # riusabile subito dalle altre pagine


def rendi_compilabile(pagina):
    """Compila la pagina riparandola finché serve: prima i rimedi gratuiti, poi Gemini."""
    riparazioni, tentativi_per_errore = 0, {}
    cache_tentate = set()  # riparazioni note già provate su questa pagina (evita cicli)

    while True:
        ok, output = compila_pagina(pagina)
        if ok:
            return True
        if sostituisci_svg_rotto(pagina, output):
            continue
        nuovo_corpo, chiave = pagina.riparazioni.prova_cache(pagina.corpo, output)
        if nuovo_corpo is not None and chiave not in cache_tentate:
            cache_tentate.add(chiave)
            pagina.corpo = nuovo_corpo
            log.info(f"   {pagina.tag} ♻️ Errore già visto, riapplico la riparazione nota (0 token): {chiave[0]}")
            continue

        errore = (messaggio_errore(output), riga_errore(output))
        tentativi_per_errore[errore] = tentativi_per_errore.get(errore, 0) + 1
        if USA_SELF_HEALING and riparazioni < MAX_RIPARAZIONI_PAGINA \
                and tentativi_per_errore[errore] <= MAX_STESSO_ERRORE:
            riparazioni += 1
            log.info(f"   {pagina.tag} 🛠️ {errore[0]} -> riparazione {riparazioni}/{MAX_RIPARAZIONI_PAGINA}...")
            try:
                ripara_pagina(pagina, output)
                continue
            except Exception as e:
                log.error(f"   {pagina.tag} ❌ Riparazione fallita: {e}")
        motivo = "self-healing disattivato" if not USA_SELF_HEALING else "tentativi esauriti"
        log.error(f"\n   {pagina.tag} ❌ Compilazione fallita ({motivo}). Errore per la risoluzione manuale:\n"
                  f"{'-' * 50}\n{output}\n{'-' * 50}")
        return False


def rivedi_pagina(pagina, img):
    """Una chiamata che controlla contenuti, impaginazione e SVG. Tutto il resto è locale."""
    svg = sorted(pagina.confronti)
    try:
        render = []
        with pymupdf.open(pagina.cartella / f"{pagina.nome}.pdf") as doc:
            for foglio in list(doc)[:MAX_RENDER_CONTROLLO]:
                pix = foglio.get_pixmap(dpi=DPI_CONTROLLO)
                render.append(Image.frombytes("RGB", (pix.width, pix.height), pix.samples))
        contenuti = [pagina.memoria.blocco_pertinenti(pagina.corpo) + f"CORPO ATTUALE:\n{pagina.corpo}",
                     "FOTO ORIGINALE:", img, "RENDER DEL PDF:", *render]
        for n in svg:
            contenuti += [f"CONFRONTO disegno_{n}:", pagina.confronti[n]]
        revisione = chiedi_gemini("revisione", contenuti,
                                  PROMPT_VISIVO + pagina.memoria.blocco_sistema(), Revisione)
    except Exception as e:
        log.warning(f"   {pagina.tag} ⚠️ Revisione fallita, tengo la versione attuale: {e}")
        revisione = Revisione(modifiche=[], disegni_infedeli=svg)  # SVG mai visti da nessuno: via

    for n in svg:
        if n in revisione.disegni_infedeli:
            usa_ripulito(pagina, n)
            log.info(f"   {pagina.tag} 🖼️ disegno_{n}: SVG non approvato, uso l'originale ripulito.")
        else:
            log.info(f"   {pagina.tag} ✅ disegno_{n}: SVG approvato.")
    applica_revisione(pagina, revisione.modifiche)


def applica_revisione(pagina, modifiche):
    """Applica le modifiche tutte insieme; se non compilano, una per una tenendo solo quelle valide."""
    originale, tutte = pagina.corpo, pagina.corpo
    for modifica in modifiche:
        tutte = applica_modifica(tutte, modifica) or tutte
    pagina.corpo = normalizza_corpo(tutte)
    if pagina.corpo != originale and compila_pagina(pagina)[0]:
        log.info(f"   {pagina.tag} 🛠️ Revisione applicata.")
        return
    cambiato, tenute = pagina.corpo != originale, 0
    pagina.corpo = originale
    if cambiato:
        for modifica in modifiche:
            valido = pagina.corpo
            nuovo = applica_modifica(valido, modifica)
            if nuovo is None:
                continue
            pagina.corpo = normalizza_corpo(nuovo)
            if compila_pagina(pagina)[0]:
                tenute += 1
            else:
                pagina.corpo = valido
    compila_pagina(pagina)  # il PDF della pagina torna allineato al corpo (e ai disegni) scelti
    log.info(f"   {pagina.tag} ✅ Revisione conclusa: {tenute}/{len(modifiche)} modifiche applicate.")


def elabora_pagina(pagina):
    log.info(f"➡️  {pagina.tag} Avvio...")
    try:
        img = apri_immagine(pagina.img)
        testo = estrai_testo_mathpix(pagina.img, pagina.tag) if USA_MATHPIX else None
        disegni = genera_layout(pagina, img, testo)
        grezzi = ritaglia_disegni(img, disegni, pagina)
        allinea_segnaposto(pagina)
        vettorializza(pagina, grezzi)
        if not rendi_compilabile(pagina):
            return False
        if USA_CONTROLLO_VISIVO:
            rivedi_pagina(pagina, img)
        return True
    except Exception as e:
        log.exception(f"   {pagina.tag} ❌ Errore non gestito, pagina saltata: {e}")
        return False


# ==========================================
# DOCUMENTO COMPLETO
# ==========================================
def componi_documento(pagine):
    """Ogni pagina di appunti inizia su un foglio nuovo (e può occuparne più di uno)."""
    parti = [INTESTAZIONE, MARCATORE_CORPO]
    for i, pagina in enumerate(pagine):
        if i:
            parti.append("\n#pagebreak(weak: true)\n")
        parti.append(f"\n// ==========================\n// --- PAGINA {pagina.num} ---\n"
                     f"// ==========================\n{pagina.parametri()}{pagina.corpo_risolto()}\n")
    return "".join(parti)


def processa_documento(file_input):
    """Elabora il documento e riepiloga quanto è costato, anche se la run fallisce o viene interrotta."""
    job_id = uuid.uuid4().hex[:8]
    cartella = CARTELLA_OUTPUT / f"temp_job_{job_id}"
    cartella.mkdir(parents=True, exist_ok=True)
    log.info(f"🚀 Avvio elaborazione isolata [{job_id}] per: {file_input}")

    immagini = rasterizza_input(file_input, cartella)
    with nuova_run() as costi:
        try:
            pdf = _converti(immagini, cartella, job_id)
            if pdf:
                manutenzione_memoria()
            return pdf
        finally:
            log.info(costi.riepilogo(len(immagini)))
            try:
                costi.salva(f"{job_id} {os.path.basename(str(file_input))}", len(immagini), cartella)
            except OSError as e:  # es. storico aperto in Excel: non deve far perdere il PDF
                log.warning(f"⚠️ Costi non salvati su file: {e}")


def _converti(immagini, cartella, job_id):
    # Regole lette una volta: le generali formano un prompt di sistema identico per tutte le pagine.
    memoria = MemoriaRegole(carica_regole())
    riparazioni = MemoriaRiparazioni()
    log.info(f"🧠 Memoria: {len(memoria.generali)} regole generali, {len(memoria.specifiche)} specifiche, "
             f"{len(riparazioni)} riparazioni note.")
    pagine = [Pagina(num=i, img=p, cartella=cartella, memoria=memoria, riparazioni=riparazioni)
              for i, p in enumerate(immagini, 1)]

    with ThreadPoolExecutor(max_workers=MAX_PAGINE_PARALLELE) as pool:
        esiti = list(pool.map(nel_contesto(elabora_pagina), pagine))

    pagine_ok = [p for p, ok in zip(pagine, esiti) if ok]
    saltate = [p.num for p, ok in zip(pagine, esiti) if not ok]
    if saltate:
        log.warning(f"⚠️ Pagine non convertite: {saltate}")
    if not pagine_ok:
        log.error("❌ ERRORE CRITICO: nessuna pagina convertita, niente da compilare.")
        return None

    file_typst = cartella / "documento_finale.typ"
    file_typst.write_text(componi_documento(pagine_ok), encoding="utf-8")
    log.info(f"\n⚙️ Compilazione documento finale ({len(pagine_ok)} pagine)...")
    ok, output = compila(cartella, file_typst.name)
    if not ok:
        log.error(f"❌ Il documento unito non compila (le singole pagine sì):\n{'-' * 50}\n{output}\n{'-' * 50}")
        return None

    pdf_finale = cartella / "documento_finale.pdf"
    log.info(f"🎉 Job [{job_id}] completato! PDF pronto in: {pdf_finale}")
    return str(pdf_finale)


# ==========================================
# MANUTENZIONE AUTOMATICA DELLA MEMORIA
# ==========================================
_lock_manutenzione = threading.Lock()


def manutenzione_memoria():
    """Trainer e consolidamento automatici quando le soglie sono superate.

    Gira a PDF già pronto e non blocca mai il risultato: in caso di errore resta tutto
    com'era e il lavoro verrà ripreso al documento successivo.
    """
    if not AUTO_TRAINER or not _lock_manutenzione.acquire(blocking=False):
        return
    try:
        da_processare = conta_log_da_processare()
        if da_processare < SOGLIA_TRAINER:
            return
        log.info(f"\n🧠 {da_processare} errori nuovi nel log: avvio il trainer automatico...")
        estrai_regole()
        # Solo dopo il trainer: altrimenti, restando sopra soglia, si ripagherebbe a ogni documento.
        if len(carica_regole()) > SOGLIA_CONSOLIDA:
            log.info(f"\n🧹 Più di {SOGLIA_CONSOLIDA} regole: avvio il consolidamento automatico...")
            consolida_regole()
    except Exception as e:
        log.warning(f"⚠️ Manutenzione della memoria non riuscita, riprovo al prossimo documento: {e}")
    finally:
        _lock_manutenzione.release()


# ==========================================
# ESECUZIONE TEST LOCALE
# ==========================================
if __name__ == "__main__":
    configura_log()
    file_test = BASE_DIR / "test_inputs" / "prova7.png"
    if file_test.exists():
        processa_documento(file_test)
    else:
        log.error(f"❌ File '{file_test}' non trovato.")
