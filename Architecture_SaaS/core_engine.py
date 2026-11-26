"""Motore di digitalizzazione appunti: testo, formule e disegni -> Typst -> PDF.

Pipeline per ogni pagina (le pagine girano in parallelo):
  1. Mathpix (testo + formule) e Gemini (riquadri dei disegni) in parallelo
  2. ritaglio dei disegni + vettorializzazione SVG in parallelo
  3. Gemini impagina la pagina come dispensa -> JSON {numero pagina, corpo Typst}
  4. compilazione della singola pagina: correzioni deterministiche, self-healing
     solo sulla finestra dell'errore, un controllo visivo finale
Infine le pagine vengono unite in documento_finale.typ e compilate.

Moduli collegati:
  comune.py            configurazione, client Gemini con retry/backoff, logging
  correzioni_typst.py  correzioni deterministiche del codice Typst
  prompts/*.txt        testi dei prompt
"""

import base64
import json
import os
import re
import threading
import time
import uuid
import xml.etree.ElementTree as ET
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
from memoria_regole import MemoriaRegole, carica_regole
from memoria_riparazioni import MemoriaRiparazioni
from trainer_memoria import conta_log_da_processare, consolida_regole, estrai_regole
from typst_utils import INTESTAZIONE, MARCATORE_CORPO, compila, messaggio_errore

# ==========================================
# CONFIGURAZIONE
# ==========================================
MATHPIX_APP_ID = os.getenv("MATHPIX_APP_ID")
MATHPIX_APP_KEY = os.getenv("MATHPIX_APP_KEY")
MATHPIX_URL = "https://api.mathpix.com/v3/text"
MATHPIX_TIMEOUT_S = 60

USA_SELF_HEALING = True        # riparazione automatica degli errori di compilazione
USA_CONTROLLO_VISIVO = True    # 1 confronto foto/render per pagina

DPI_PDF = 200                  # rasterizzazione dei PDF in input
DPI_CONTROLLO = 150            # render usato nel controllo visivo
MAX_RENDER_CONTROLLO = 3       # fogli renderizzati inviati al controllo visivo
MARGINE_RITAGLIO_PX = 20

MAX_PAGINE_PARALLELE = 3       # occhio ai rate limit dell'account Gemini
MAX_WORKER_PAGINA = 4          # Mathpix + disegni + SVG dentro una pagina

# La ricerca dei riquadri è un compito semplice: poco ragionamento = più veloce ed economica.
THINKING_DISEGNI = "LOW"       # None = default del modello
RISOLUZIONE_DISEGNI = None     # es. "MEDIA_RESOLUTION_MEDIUM" per risparmiare token (None = default)

# Manutenzione automatica della memoria a fine documento (dopo che il PDF è pronto).
AUTO_TRAINER = True
SOGLIA_TRAINER = 10            # errori nuovi nel log che fanno partire il trainer
SOGLIA_CONSOLIDA = 25          # regole oltre le quali vengono consolidate

MAX_RIPARAZIONI_PAGINA = 5
# Raggio (in righe) della finestra inviata a Gemini a ogni ripetizione dello
# stesso errore; None = corpo intero. Oltre l'ultimo livello ci si arrende.
RAGGI_FINESTRA = (8, 25, None)

_lock_log = threading.Lock()

# ==========================================
# PROMPT (istruzioni statiche -> system_instruction, così il prefisso è cacheable)
# ==========================================
PROMPT_DISEGNI = carica_prompt("disegni")
PROMPT_SVG = carica_prompt("svg")
PROMPT_LAYOUT = carica_prompt("layout")
PROMPT_RIPARAZIONE = carica_prompt("riparazione")
PROMPT_VISIVO = carica_prompt("visivo")

# ==========================================
# SCHEMI DI OUTPUT STRUTTURATO (Gemini)
# ==========================================
class Disegno(BaseModel):
    box_2d: list[int]  # [ymin, xmin, ymax, xmax] normalizzati 0-1000


class LayoutPagina(BaseModel):
    numero_pagina_originale: str  # es. "42", vuoto se assente
    corpo_typst: str


class Revisione(BaseModel):
    approvato: bool
    corpo_typst: str  # vuoto se approvato


# ==========================================
# UTILITÀ
# ==========================================
def apri_immagine(percorso):
    """Carica l'immagine in memoria e chiude subito il file (evita lock su Windows)."""
    with Image.open(percorso) as im:
        return im.copy()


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
    grafici: list = field(default_factory=list)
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
        return self.prefisso() + self.corpo + "\n"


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
# FASE 1: DISEGNI (riquadri + SVG)
# ==========================================
def trova_disegni(img, tag):
    try:
        return chiedi_gemini(
            [img], schema=list[Disegno], system=PROMPT_DISEGNI,
            thinking=THINKING_DISEGNI, risoluzione=RISOLUZIONE_DISEGNI,
        )
    except Exception as e:
        log.warning(f"   {tag} ⚠️ Ricerca disegni fallita, proseguo senza: {e}")
        return []


def ritaglia_disegni(img, disegni, pagina):
    width, height = img.size
    ritagli = []
    for i, d in enumerate(disegni, 1):
        if len(d.box_2d) != 4:
            continue
        ymin, xmin, ymax, xmax = d.box_2d
        left = max(0, xmin / 1000 * width - MARGINE_RITAGLIO_PX)
        top = max(0, ymin / 1000 * height - MARGINE_RITAGLIO_PX)
        right = min(width, xmax / 1000 * width + MARGINE_RITAGLIO_PX)
        bottom = min(height, ymax / 1000 * height + MARGINE_RITAGLIO_PX)
        if right - left < 10 or bottom - top < 10:
            continue
        percorso = pagina.cartella / f"disegno_p{pagina.num}_{i}.png"
        img.crop((left, top, right, bottom)).save(percorso)
        ritagli.append(percorso)
    return ritagli


def estrai_svg(testo):
    """Isola il tag <svg>, forza il namespace corretto e verifica che sia XML valido."""
    m = re.search(r"<svg\b.*?</svg>", testo, re.DOTALL | re.IGNORECASE)
    if not m:
        raise ValueError("nessun tag <svg> nella risposta")
    svg = m.group(0)
    apertura = re.match(r"<svg\b[^>]*>", svg, re.IGNORECASE).group(0)
    nuova_apertura = re.sub(r'\sxmlns="[^"]*"', "", apertura)
    nuova_apertura = '<svg xmlns="http://www.w3.org/2000/svg"' + nuova_apertura[4:]
    svg = nuova_apertura + svg[len(apertura):]
    ET.fromstring(svg)  # solleva ParseError se l'XML è rotto
    return svg


def vettorializza(png):
    """Restituisce il percorso dell'SVG, o del PNG originale se la conversione fallisce."""
    try:
        svg = estrai_svg(chiedi_gemini([apri_immagine(png)], system=PROMPT_SVG))
        percorso_svg = png.with_suffix(".svg")
        percorso_svg.write_text(svg, encoding="utf-8")
        return percorso_svg
    except Exception as e:
        log.warning(f"   ⚠️ {png.name}: vettorializzazione fallita, uso il PNG ({e})")
        return png


# ==========================================
# FASE 2: MATHPIX
# ==========================================
def estrai_testo_mathpix(percorso_png, tag):
    with open(percorso_png, "rb") as f:
        encoded = base64.b64encode(f.read()).decode("utf-8")
    headers = {"app_id": MATHPIX_APP_ID, "app_key": MATHPIX_APP_KEY}
    payload = {
        "src": "data:image/png;base64," + encoded,
        "formats": ["text"],
        "math_inline_delimiters": ["$", "$"],
        "math_display_delimiters": ["\\[", "\\]"],
    }
    ultimo_errore = None
    for tentativo in range(TENTATIVI_API):
        try:
            r = requests.post(MATHPIX_URL, headers=headers, json=payload, timeout=MATHPIX_TIMEOUT_S)
        except requests.RequestException as e:
            ultimo_errore = e
        else:
            if r.status_code in CODICI_RITENTABILI:
                ultimo_errore = f"HTTP {r.status_code}"
            elif not r.ok:
                log.error(f"   {tag} ❌ Mathpix HTTP {r.status_code}: {r.text[:200]}")
                return None
            else:
                dati = r.json()
                if "error" in dati:
                    log.error(f"   {tag} ❌ Mathpix: {dati['error']}")
                    return None
                testo = dati.get("text", "")
                log.info(f"   {tag} ✅ Mathpix OK: {len(testo)} caratteri.")
                return testo
        if tentativo < TENTATIVI_API - 1:
            time.sleep(attesa_backoff(tentativo))
    log.error(f"   {tag} ❌ Mathpix non raggiungibile: {ultimo_errore}")
    return None


# ==========================================
# FASE 3: LAYOUT TYPST
# ==========================================
def genera_layout(pagina, testo_mathpix):
    file_disponibili = ", ".join(p.name for p in pagina.grafici) or "Nessuno"
    if testo_mathpix:
        sorgente_testo = f"TESTO GREZZO DA CORREGGERE (Mathpix):\n{testo_mathpix}"
    else:
        sorgente_testo = "Mathpix non disponibile: trascrivi tu testo e formule direttamente dalla foto."
    richiesta = (pagina.memoria.blocco_pertinenti(testo_mathpix)
                 + f"FILE GRAFICI DISPONIBILI: [{file_disponibili}]\n\n{sorgente_testo}")

    risultato = chiedi_gemini(
        [richiesta, apri_immagine(pagina.img)],
        schema=LayoutPagina, system=PROMPT_LAYOUT + pagina.memoria.blocco_sistema(),
    )
    pagina.numero_originale = re.sub(r"[^\w-]", "", risultato.numero_pagina_originale)[:10]
    pagina.corpo = normalizza_corpo(estrai_blocco_codice(risultato.corpo_typst))
    log.info(f"   {pagina.tag} ✅ Layout OK: {len(pagina.corpo)} caratteri"
             f"{f', pagina originale {pagina.numero_originale}' if pagina.numero_originale else ''}.")


# ==========================================
# FASE 4: COMPILAZIONE, RIPARAZIONE E CONTROLLO DELLA PAGINA
# ==========================================
def compila_pagina(pagina):
    (pagina.cartella / f"{pagina.nome}.typ").write_text(pagina.sorgente(), encoding="utf-8")
    return compila(pagina.cartella, f"{pagina.nome}.typ")


def sostituisci_svg_rotto(pagina, errore):
    """Se Typst non riesce a leggere un SVG, ripiega sul PNG senza chiamare l'AI."""
    if "svg" not in errore.lower():
        return False
    for grafico in pagina.grafici:
        png = grafico.with_suffix(".png")
        if grafico.suffix == ".svg" and grafico.name in errore and png.exists() \
                and grafico.name in pagina.corpo:
            pagina.corpo = pagina.corpo.replace(grafico.name, png.name)
            log.info(f"   {pagina.tag} 🔁 {grafico.name} illeggibile da Typst, uso {png.name}.")
            return True
    return False


def ripara_pagina(pagina, errore, livello):
    """Manda a Gemini solo la finestra di righe attorno all'errore e la reinserisce."""
    sorgente_rotto = pagina.sorgente()
    righe = pagina.corpo.split("\n")
    raggio = RAGGI_FINESTRA[livello]
    m = re.search(rf"{re.escape(pagina.nome)}\.typ:(\d+):\d+", errore)
    indice = int(m.group(1)) - 1 - pagina.prefisso().count("\n") if m else -1

    if raggio is None or not 0 <= indice < len(righe):
        inizio, fine = 0, len(righe)
        descrizione = "Codice: il corpo completo della pagina."
    else:
        inizio, fine = max(0, indice - raggio), min(len(righe), indice + raggio + 1)
        descrizione = (f"Codice: un FRAMMENTO del corpo della pagina. La riga {m.group(1)} indicata "
                       f"nell'errore è la riga {indice - inizio + 1} del frammento.")

    frammento = "\n".join(righe[inizio:fine])
    richiesta = (pagina.memoria.blocco_pertinenti(errore, frammento)
                 + pagina.riparazioni.esempi_simili(errore)
                 + f"ERRORE:\n{errore}\n\n{descrizione}\n\nCODICE:\n{frammento}")
    corretto = normalizza_corpo(estrai_blocco_codice(
        chiedi_gemini([richiesta], system=PROMPT_RIPARAZIONE + pagina.memoria.blocco_sistema())
    ))
    if frammento.strip() and not corretto.strip():
        raise ValueError("risposta vuota")

    righe[inizio:fine] = corretto.split("\n")
    pagina.corpo = "\n".join(righe)
    salva_log_errore(errore, frammento, corretto, sorgente_rotto)
    pagina.riparazioni.registra(errore, frammento, corretto)  # riusabile subito dalle altre pagine
    log.info(f"   {pagina.tag} ✅ Riparate le righe {inizio + 1}-{fine} (livello {livello + 1}).")


def controllo_visivo(pagina):
    """Restituisce il nuovo corpo se Gemini propone correzioni, None se approva."""
    render = []
    with pymupdf.open(pagina.cartella / f"{pagina.nome}.pdf") as doc:
        for i, foglio in enumerate(doc):
            if i == MAX_RENDER_CONTROLLO:
                break
            percorso = pagina.cartella / f"{pagina.nome}_render_{i + 1}.png"
            foglio.get_pixmap(dpi=DPI_CONTROLLO).save(percorso)
            render.append(apri_immagine(percorso))

    revisione = chiedi_gemini(
        [pagina.memoria.blocco_pertinenti(pagina.corpo) + f"CORPO ATTUALE:\n{pagina.corpo}",
         apri_immagine(pagina.img), *render],
        schema=Revisione, system=PROMPT_VISIVO + pagina.memoria.blocco_sistema(),
    )
    if revisione.approvato or not revisione.corpo_typst.strip():
        return None
    return normalizza_corpo(estrai_blocco_codice(revisione.corpo_typst))


def finalizza_pagina(pagina):
    """Compila la pagina finché non è valida ed è stata revisionata."""
    versione_valida = None  # corpo dell'ultima compilazione riuscita
    controllo_fatto = not USA_CONTROLLO_VISIVO
    riparazioni = 0
    errore_precedente, ripetizioni = "", 0
    cache_tentate = set()  # riparazioni note già provate su questa pagina (evita cicli)

    while True:
        ok, output = compila_pagina(pagina)

        if not ok:
            # Confronto solo il messaggio: i numeri di riga cambiano dopo ogni riparazione.
            messaggio = messaggio_errore(output)
            ripetizioni = ripetizioni + 1 if messaggio == errore_precedente else 0
            errore_precedente = messaggio
            if sostituisci_svg_rotto(pagina, output):
                continue
            nuovo_corpo, chiave = pagina.riparazioni.prova_cache(pagina.corpo, output)
            if nuovo_corpo is not None and chiave not in cache_tentate:
                cache_tentate.add(chiave)
                pagina.corpo = nuovo_corpo
                log.info(f"   {pagina.tag} ♻️ Errore già visto, riapplico la riparazione nota (0 token): {messaggio}")
                continue
            if USA_SELF_HEALING and riparazioni < MAX_RIPARAZIONI_PAGINA \
                    and ripetizioni < len(RAGGI_FINESTRA):
                riparazioni += 1
                log.info(f"   {pagina.tag} 🛠️ Errore di compilazione, self-healing "
                         f"{riparazioni}/{MAX_RIPARAZIONI_PAGINA}...")
                try:
                    ripara_pagina(pagina, output, ripetizioni)
                    continue
                except Exception as e:
                    log.error(f"   {pagina.tag} ❌ Self-healing fallito: {e}")
            if versione_valida is not None:
                log.warning(f"   {pagina.tag} ↩️ La revisione visiva non compila, ripristino la versione precedente.")
                pagina.corpo = versione_valida
                return True
            motivo = "self-healing disattivato" if not USA_SELF_HEALING else "tentativi esauriti"
            log.error(f"\n   {pagina.tag} ❌ Compilazione fallita ({motivo}). Errore per la risoluzione manuale:\n"
                      f"{'-' * 50}\n{output}\n{'-' * 50}")
            return False

        versione_valida = pagina.corpo
        if controllo_fatto:
            return True

        controllo_fatto = True
        log.info(f"   {pagina.tag} 👁️ Controllo visivo...")
        try:
            nuovo_corpo = controllo_visivo(pagina)
        except Exception as e:
            log.warning(f"   {pagina.tag} ⚠️ Controllo visivo fallito, tengo la versione attuale: {e}")
            return True
        if nuovo_corpo is None:
            log.info(f"   {pagina.tag} ✅ Approvata visivamente.")
            return True
        log.info(f"   {pagina.tag} 🛠️ Applico le correzioni visive e ricompilo...")
        pagina.corpo = nuovo_corpo
        errore_precedente, ripetizioni = "", 0


def elabora_pagina(pagina):
    log.info(f"➡️  {pagina.tag} Avvio...")
    img = apri_immagine(pagina.img)
    try:
        with ThreadPoolExecutor(max_workers=MAX_WORKER_PAGINA) as pool:
            futuro_testo = pool.submit(estrai_testo_mathpix, pagina.img, pagina.tag)
            disegni = trova_disegni(img, pagina.tag)
            ritagli = ritaglia_disegni(img, disegni, pagina)
            pagina.grafici = list(pool.map(vettorializza, ritagli))
            testo = futuro_testo.result()
        genera_layout(pagina, testo)
        return finalizza_pagina(pagina)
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
                     f"// ==========================\n{pagina.parametri()}{pagina.corpo}\n")
    return "".join(parti)


def processa_documento(file_input):
    job_id = uuid.uuid4().hex[:8]
    cartella = CARTELLA_OUTPUT / f"temp_job_{job_id}"
    cartella.mkdir(parents=True, exist_ok=True)
    log.info(f"🚀 Avvio elaborazione isolata [{job_id}] per: {file_input}")

    # Regole lette una volta: le generali formano un prompt di sistema identico per tutte le pagine.
    memoria = MemoriaRegole(carica_regole())
    riparazioni = MemoriaRiparazioni()
    log.info(f"🧠 Memoria: {len(memoria.generali)} regole generali, {len(memoria.specifiche)} specifiche, "
             f"{len(riparazioni)} riparazioni note.")
    pagine = [Pagina(num=i, img=p, cartella=cartella, memoria=memoria, riparazioni=riparazioni)
              for i, p in enumerate(rasterizza_input(file_input, cartella), 1)]

    with ThreadPoolExecutor(max_workers=MAX_PAGINE_PARALLELE) as pool:
        esiti = list(pool.map(elabora_pagina, pagine))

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
    manutenzione_memoria()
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
        if da_processare >= SOGLIA_TRAINER:
            log.info(f"\n🧠 {da_processare} errori nuovi nel log: avvio il trainer automatico...")
            estrai_regole()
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
    file_test = BASE_DIR / "test_inputs" / "prova8.png"
    if file_test.exists():
        processa_documento(file_test)
    else:
        log.error(f"❌ File '{file_test}' non trovato.")
