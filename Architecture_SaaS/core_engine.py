"""Motore di digitalizzazione appunti: testo, formule e disegni -> Typst -> PDF.

Principio: si riproduce TUTTO il contenuto degli appunti, non la sua disposizione. Gemini capisce il
contenuto e lo ordina in blocchi logici (documento.py); l'impaginazione è fissa e la decide solo il
template (typst_utils.py). Gemini non scrive mai codice di layout.

Pipeline per ogni pagina (le pagine girano in parallelo):
  1. Mathpix: testo e formule, con la posizione di ogni riga (in cache su disco: la stessa pagina non si ripaga)
  2. Gemini "contenuto": blocchi logici + riquadri dei disegni, in una sola chiamata
  3. Gemini "svg": tutti i disegni della pagina in una sola chiamata, solo se ce ne sono.
     Gli SVG che non superano il confronto geometrico locale cedono il posto all'originale ripulito
  4. compilazione. Se fallisce si trovano in locale i blocchi guasti e Gemini "riparazione" li riceve tutti
     insieme; un blocco irrecuperabile viene stampato com'è, segnalato: la pagina non si perde mai
  5. Gemini "revisione": completezza e correttezza dei contenuti e dei disegni, in una sola chiamata
Quindi 2 chiamate Gemini per pagina, 3 se ci sono disegni, più al massimo MAX_GIRI_RIPARAZIONE.
Infine le pagine vengono unite in documento_finale.typ e compilate, e il costo viene riepilogato.

Moduli collegati:
  comune.py              configurazione, client Gemini con retry/backoff, logging
  documento.py           i blocchi logici e la loro traduzione in Typst
  costi.py               registro dei costi della run e storico
  correzioni_typst.py    correzioni deterministiche del codice Typst
  memoria_*.py           regole apprese e riparazioni note
  disegni.py             pulizia dei ritagli, render SVG e confronto geometrico (zero token)
  geometria.py           posizioni delle righe di Mathpix: blocchi a destra o sotto decisi dalla pagina (zero token)
  prompts/*.txt          testi dei prompt
"""

import base64
import contextlib
import hashlib
import io
import json
import os
import re
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

import pymupdf
import requests
from PIL import Image, ImageOps
from pydantic import BaseModel

from comune import (
    BASE_DIR, CARTELLA_OUTPUT, CODICI_RITENTABILI, FILE_LOG, TENTATIVI_API, ApiBloccata,
    api_bloccata, attesa_backoff, carica_prompt, carica_skill, chiedi_gemini, configura_log, log, modalita_offline,
    riapri_api, vieta_se_offline,
)
from costi import nel_contesto, nuova_run, registro
from disegni import (
    confronto_geometrico, estrai_svg, pulisci_ritaglio, renderizza_svg, su_bianco, verifica_viewbox,
)
from geometria import affiancamenti_dubbi, correggi_affiancamenti, righe_da_risposta, sistema_dentro
from documento import Blocco, normalizza_blocco, note_scollegate, parole_mancanti, rendi_blocco, rendi_blocchi, togli_doppioni
from memoria_regole import MemoriaRegole, carica_regole
from memoria_riparazioni import MemoriaRiparazioni
from trainer_memoria import conta_log_da_processare, consolida_regole, estrai_regole
from typst_utils import (
    COMPATTEZZA, INTESTAZIONE, MARCATORE_CORPO, apertura_documento, compila, fogli_appunti, messaggio_errore,
    regole_compattezza,
)

# ==========================================
# CONFIGURAZIONE
# ==========================================
MATHPIX_APP_ID = os.getenv("MATHPIX_APP_ID")
MATHPIX_APP_KEY = os.getenv("MATHPIX_APP_KEY")
MATHPIX_URL = "https://api.mathpix.com/v3/text"
MATHPIX_TIMEOUT_S = 60
ATTESA_429_MATHPIX_S = 60      # il limite di Mathpix è al minuto
MAX_PNG_MATHPIX = 3 * 1024 * 1024  # oltre, si invia un JPEG: il limite di Mathpix è ~5 MiB sulla richiesta in base64

CARTELLA_CACHE_MATHPIX = BASE_DIR / "cache_mathpix"
# Pagine lette da Mathpix prima che il programma chiedesse anche le posizioni delle righe: True = si rileggono una volta
# (una chiamata Mathpix per pagina, poi resta in cache); False = si usa solo il testo in cache, senza geometria.
RILEGGI_SENZA_GEOMETRIA = True

USA_MATHPIX = True             # False = Gemini trascrive testo e formule direttamente dalla foto
USA_SELF_HEALING = True        # riparazione automatica degli errori di compilazione
USA_CONTROLLO_VISIVO = True    # 1 revisione per pagina. Senza, i disegni restano gli originali ripuliti
# La revisione è la chiamata più cara: True = solo sulle pagine con segnali di problemi (vedi motivi_revisione),
# False = su tutte le pagine.
REVISIONE_SOLO_SE_SERVE = True
USA_SVG = True                 # False = sempre i disegni originali ripuliti (una chiamata in meno)
# Quanto deve somigliare un SVG all'originale per arrivare alla revisione, che poi decide guardando il confronto:
#   "severa"     il controllo geometrico locale scarta anche piccoli scostamenti
#   "tollerante" scarta solo i guasti grossi (pezzi mancanti, disegno fuori posto)
#   "libera"     nessun controllo locale: decide solo la revisione
FEDELTA_SVG = "tollerante"
LARGHEZZA_CONFRONTO = {"severa": 1.0, "tollerante": 3.0}

DPI_PDF = 200                  # rasterizzazione dei PDF in input
DPI_CONTROLLO = 150            # render usato nel controllo visivo
MAX_RENDER_CONTROLLO = 3       # fogli renderizzati inviati al controllo visivo
MARGINE_X_PT = 2.2 / 2.54 * 72  # margine laterale del template, in punti
MARGINE_RITAGLIO = 0.03        # attorno al riquadro di Gemini (frazione del lato lungo della pagina)

# Pagine elaborate insieme. Quasi tutto il tempo di una pagina è attesa delle risposte di Gemini, quindi se ne possono
# tenere molte in corso: Tier 1 regge 1.000 richieste e 2 milioni di token al minuto, Mathpix 200 richieste al minuto.
# Il lavoro del PC (Typst) ha un suo limite a parte (MAX_TYPST_PARALLELI in typst_utils.py). Più pagine insieme =
# meno riparazioni imparate da una pagina e riusate gratis sulle successive della stessa run.
MAX_PAGINE_PARALLELE = 20
# Cache implicita di Gemini: le istruzioni fisse (stesse per tutte le pagine) costano il 10% se un'altra chiamata le
# ha appena lette. Le chiamate partite insieme non la trovano mai: la prima chiamata di lettura e la prima di
# revisione vanno da sole, le altre pagine aspettano che finiscano (Mathpix e tutto il resto girano lo stesso).
APRIPISTA_CACHE = True
ATTESA_APRIPISTA_S = 300       # oltre, le altre pagine partono comunque
MAX_GIRI_IMPAGINAZIONE = 4     # letture dei fogli per decidere dove una pagina continua sotto la precedente
# Documenti di più pagine: copertina (titolo chiesto all'utente) e indice digitale in testa, capitolo in corso
# nell'intestazione e numeri di pagina del PDF finale. Copertina e indice scritti a mano vengono tolti.
COPERTINA_E_INDICE = True

# Manutenzione automatica della memoria a fine documento (dopo che il PDF è pronto).
AUTO_TRAINER = True
SOGLIA_TRAINER = 15            # errori nuovi nel log che fanno partire il trainer (= 1 chiamata)
SOGLIA_CONSOLIDA = 25          # regole oltre le quali, dopo il trainer, vengono consolidate

MAX_GIRI_RIPARAZIONE = 2       # chiamate di riparazione per pagina, ognuna su tutti i blocchi guasti

_lock_log = threading.Lock()

# ==========================================
# PROMPT (istruzioni statiche -> system_instruction, così il prefisso è cacheable)
# ==========================================
# Le "skill" insegnano a riconoscere le abitudini di chi scrive gli appunti: ogni file in prompts/skill/ viene
# aggiunto da solo alle istruzioni di lettura e di revisione.
PROMPT_SKILL = carica_skill()
PROMPT_CONTENUTO = carica_prompt("contenuto") + PROMPT_SKILL
PROMPT_SVG = carica_prompt("svg")
PROMPT_RIPARAZIONE = carica_prompt("riparazione")
PROMPT_REVISIONE = carica_prompt("revisione") + PROMPT_SKILL


# ==========================================
# SCHEMI DI OUTPUT STRUTTURATO (Gemini)
# ==========================================
class Disegno(BaseModel):
    numero: int        # lo stesso del campo `disegno` del blocco
    box_2d: list[int]  # [ymin, xmin, ymax, xmax] normalizzati 0-1000


class ContenutoPagina(BaseModel):
    tipo_pagina: Literal["appunti", "copertina", "indice"]  # copertina/indice a mano: pagina tolta
    numero_pagina_originale: str  # es. "42", vuoto se assente
    disegni: list[Disegno]
    blocchi: list[Blocco]


class SvgDisegno(BaseModel):
    numero: int
    svg: str


class SvgPagina(BaseModel):
    disegni: list[SvgDisegno]


class BloccoRiparato(BaseModel):
    indice: int
    blocco: Blocco


class Riparazione(BaseModel):
    blocchi: list[BloccoRiparato]


class Modifica(BaseModel):
    azione: Literal["sostituisci", "inserisci_dopo"]
    indice: int        # blocco a cui si applica; -1 con inserisci_dopo = in cima alla pagina
    blocco: Blocco


class DisegnoInfedele(BaseModel):
    numero: int
    difetto: str       # cosa manca o è sbagliato nel vettoriale, finisce nel log


class Revisione(BaseModel):
    modifiche: list[Modifica]
    disegni_infedeli: list[DisegnoInfedele]


# ==========================================
# UTILITÀ
# ==========================================
def apri_immagine(percorso):
    """Carica l'immagine in memoria e chiude subito il file (evita lock su Windows)."""
    with Image.open(percorso) as im:
        return im.copy()


class Apripista:
    """Per ogni fase, la prima chiamata a Gemini parte da sola e le altre aspettano che sia finita (anche se fallisce).

    Così dalla seconda pagina in poi il prefisso delle istruzioni è già nella cache implicita di Gemini e si paga
    a prezzo ridotto. Una per documento: tutte le pagine condividono la stessa.
    """

    def __init__(self, attesa_max=ATTESA_APRIPISTA_S):
        self.attesa_max = attesa_max
        self._lock = threading.Lock()
        self._fasi = {}  # fase -> Event, impostato quando la prima chiamata della fase è finita

    @contextlib.contextmanager
    def turno(self, fase):
        with self._lock:
            finita = self._fasi.get(fase)
            prima = finita is None
            if prima:
                finita = self._fasi[fase] = threading.Event()
        if not prima:
            finita.wait(self.attesa_max)
            yield
            return
        try:
            yield
        finally:
            finita.set()


def elenca_blocchi(blocchi):
    """I blocchi numerati, in JSON, per i prompt di riparazione e revisione."""
    return "\n".join(f"[{i}] {b.model_dump_json(exclude_defaults=True)}" for i, b in blocchi)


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
    grafici: dict = field(default_factory=dict)    # N -> file da inserire per il disegno N
    ripuliti: dict = field(default_factory=dict)   # N -> disegno originale ripulito
    confronti: dict = field(default_factory=dict)  # N -> immagine originale/SVG, per la revisione
    riquadri: dict = field(default_factory=dict)   # N -> (centro x, larghezza) nella foto, in frazione della pagina
    blocchi: list = field(default_factory=list)
    grezzi: list = field(default_factory=list)     # blocchi irrecuperabili, stampati senza interpretarli
    riparati: int = 0  # blocchi mandati alla riparazione di Gemini (le riparazioni già note non contano)
    testo_mathpix: str = ""
    righe_mathpix: list = field(default_factory=list)  # geometria.Riga: posizione di ogni riga letta da Mathpix
    numero_originale: str = ""  # numero di pagina scritto sugli appunti
    compattezza: int = 0        # livello di COMPATTEZZA scelto da compatta_pagina
    multipagina: bool = False   # documento con copertina e indice: intestazione e numeri sono del documento
    scartata: bool = False      # copertina o indice scritti a mano: non finisce nel documento
    senza_revisione: bool = False  # revisione o riparazione saltate perché Gemini non accettava più chiamate
    apripista: Apripista = None  # condiviso dalle pagine del documento (vedi APRIPISTA_CACHE)

    def turno(self, fase):
        """Da usare attorno alle chiamate con istruzioni lunghe: vedi Apripista."""
        return self.apripista.turno(fase) if self.apripista else contextlib.nullcontext()

    @property
    def nome(self):
        return f"pagina_{self.num}"

    @property
    def tag(self):
        return f"[pag {self.num}]"

    def parametri(self):
        """Intestazione del foglio con il riferimento alla pagina degli appunti originali, e compattezza della pagina.

        Nei documenti di più pagine l'intestazione (capitolo in corso) e il numero sono quelli fissati da
        apertura_documento: i numeri scritti a mano non si usano.
        """
        if self.multipagina:
            testa = ""
        elif not self.numero_originale:
            testa = "#set page(header: none)\n"
        else:
            testa = (f'#set page(header: align(right, text(size: 8pt, fill: luma(130))'
                     f'[Appunti originali · p. {self.numero_originale}]))\n')
        return testa + regole_compattezza(self.compattezza)

    def prefisso(self):
        return INTESTAZIONE + self.parametri() + MARCATORE_CORPO

    def rendi(self, blocco):
        return rendi_blocco(blocco, self.grafici, grezzo=any(blocco is g for g in self.grezzi))

    def corpo(self):
        return rendi_blocchi(self.blocchi, self.riquadri, self.rendi)

    def sorgente(self, corpo=None):
        return self.prefisso() + (self.corpo() if corpo is None else corpo) + "\n"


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
def immagine_per_mathpix(dati_png):
    """(tipo MIME, byte) da inviare a Mathpix, che rifiuta le richieste oltre ~5 MiB ("Request too large").

    Una scansione a colori a DPI_PDF pesa ~4 MB in PNG, cioè ~5,3 MB in base64: sopra MAX_PNG_MATHPIX si invia un JPEG di
    alta qualità (~0,9 MB, stessa risoluzione), che per la lettura della scrittura a mano non perde nulla. La cache resta
    indicizzata sul PNG originale.
    """
    if len(dati_png) <= MAX_PNG_MATHPIX:
        return "image/png", dati_png
    with Image.open(io.BytesIO(dati_png)) as im:
        rgb = im.convert("RGB")
    for qualita in (92, 85, 75):
        buffer = io.BytesIO()
        rgb.save(buffer, "JPEG", quality=qualita, optimize=True)
        if buffer.tell() <= MAX_PNG_MATHPIX:
            break
    return "image/jpeg", buffer.getvalue()


def _geometria_mathpix(dati):
    """La parte della risposta di Mathpix con le posizioni delle righe, da salvare in cache."""
    return {k: dati.get(k) for k in ("image_width", "image_height", "auto_rotate_degrees", "line_data")}


def estrai_testo_mathpix(percorso_png, tag):
    """(testo, geometria): il testo letto da Mathpix e le posizioni delle sue righe (None se non disponibili)."""
    dati_png = percorso_png.read_bytes()
    in_cache = CARTELLA_CACHE_MATHPIX / f"{hashlib.sha256(dati_png).hexdigest()}.txt"
    geometria_in_cache = in_cache.with_suffix(".righe.json")
    if in_cache.exists():
        testo = in_cache.read_text(encoding="utf-8")
        if geometria_in_cache.exists():
            log.info(f"   {tag} ♻️ Mathpix: pagina già letta, uso la cache.")
            return testo, json.loads(geometria_in_cache.read_text(encoding="utf-8"))
        if not RILEGGI_SENZA_GEOMETRIA or modalita_offline():
            log.info(f"   {tag} ♻️ Mathpix: pagina già letta, uso la cache (senza posizioni delle righe).")
            return testo, None
        log.info(f"   {tag} 📐 Mathpix: pagina in cache senza le posizioni delle righe, la rileggo una volta.")
    else:
        testo = None
    vieta_se_offline(f"Mathpix ({percorso_png.name} non è nella cache)")

    headers = {"app_id": MATHPIX_APP_ID, "app_key": MATHPIX_APP_KEY}
    formato, dati = immagine_per_mathpix(dati_png)
    payload = {
        "src": f"data:{formato};base64," + base64.b64encode(dati).decode("ascii"),
        "formats": ["text"],
        "include_line_data": True,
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
                    return testo, None
                nuovo = dati.get("text", "")
                registro().mathpix(nuovo)
                geometria = _geometria_mathpix(dati)
                log.info(f"   {tag} ✅ Mathpix OK: {len(nuovo)} caratteri, {len(dati.get('line_data') or [])} righe.")
                CARTELLA_CACHE_MATHPIX.mkdir(exist_ok=True)
                if nuovo and testo is None:
                    in_cache.write_text(nuovo, encoding="utf-8")
                if nuovo:
                    geometria_in_cache.write_text(json.dumps(geometria, ensure_ascii=False), encoding="utf-8")
                # Una pagina già in cache tiene il suo testo: cambia solo la geometria, non ciò che legge Gemini.
                return (testo if testo is not None else nuovo), geometria
            registro().fallita("mathpix", addebito_incerto=False)
            if r.status_code not in CODICI_RITENTABILI:
                log.error(f"   {tag} ❌ Mathpix HTTP {r.status_code}: {r.text[:200]}")
                return testo, None
            ultimo_errore = f"HTTP {r.status_code}"
            if r.status_code == 429:  # "http_max_requests": 200 richieste al minuto per chiave
                if tentativo < TENTATIVI_API - 1:
                    log.warning(f"   {tag} ⏳ Mathpix: troppe richieste (429), riprovo tra un minuto...")
                    time.sleep(ATTESA_429_MATHPIX_S + attesa_backoff(0))
                continue
        if tentativo < TENTATIVI_API - 1:
            time.sleep(attesa_backoff(tentativo))
    log.error(f"   {tag} ❌ Mathpix non raggiungibile: {ultimo_errore}")
    return testo, None


def affianca_da_geometria(pagina, fase):
    """Impaginazione decisa dalle posizioni delle righe di Mathpix dove sono nette (vedi geometria.py): blocchi a
    destra o sotto, testo dei risultati sopra o sotto la cornice, formule scritte in colonna."""
    pagina.blocchi, correzioni = correggi_affiancamenti(pagina.blocchi, pagina.righe_mathpix)
    pagina.blocchi, interne = sistema_dentro(pagina.blocchi, pagina.righe_mathpix)
    dettagli = [f"{i} {'a destra' if lato == 'destra' else 'sotto'}" for i, lato in correzioni]
    dettagli += [f"{i} {cosa}" for i, cosa in interne]
    if dettagli:
        log.info(f"   {pagina.tag} 📐 Posizioni dalla pagina ({fase}): blocchi {', '.join(dettagli)}.")


# ==========================================
# FASE 2: COMPRENSIONE DEL CONTENUTO
# ==========================================
def estrai_contenuto(pagina, img):
    if pagina.testo_mathpix:
        richiesta = f"TESTO GREZZO (Mathpix):\n{pagina.testo_mathpix}"
    else:
        richiesta = "Testo Mathpix non disponibile: leggi tu testo e formule direttamente dalla foto."

    with pagina.turno("contenuto"):
        risultato = chiedi_gemini(
            "contenuto", [pagina.memoria.blocco_pertinenti(pagina.testo_mathpix) + richiesta, img],
            PROMPT_CONTENUTO + pagina.memoria.blocco_sistema(), ContenutoPagina,
        )
    if pagina.multipagina and risultato.tipo_pagina != "appunti":
        pagina.scartata = True
        log.info(f"   {pagina.tag} ⏭️ Pagina di {risultato.tipo_pagina} scritta a mano: tolta "
                 f"(il documento ne genera una digitale).")
        return []
    pagina.numero_originale = re.sub(r"[^\w-]", "", risultato.numero_pagina_originale)[:10]
    pagina.blocchi = togli_doppioni([b for b in map(normalizza_blocco, risultato.blocchi) if not b.vuoto()])
    if not pagina.blocchi:
        raise ValueError("nessun contenuto riconosciuto nella pagina")
    log.info(f"   {pagina.tag} ✅ Contenuto OK: {len(pagina.blocchi)} blocchi, {len(risultato.disegni)} disegni"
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
        pagina.riquadri[d.numero] = ((x0 + x1) / 2 / width, (x1 - x0) / width)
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


def collega_disegni(pagina):
    """Ogni disegno ritagliato deve avere il suo blocco, una volta sola: si sistema in locale, senza AI."""
    visti = set()
    for b in list(pagina.blocchi):
        if b.tipo != "disegno":
            b.disegno = 0
        elif b.disegno in visti:  # ripetuto: resta solo l'eventuale didascalia
            b.tipo, b.disegno = "paragrafo", 0
        else:
            visti.add(b.disegno)
            if b.disegno not in pagina.grafici:
                log.warning(f"   {pagina.tag} ⚠️ disegno {b.disegno}: riquadro mancante o non valido, "
                            f"nel PDF c'è un avviso al suo posto.")
    pagina.blocchi = [b for b in pagina.blocchi if not b.vuoto() or b.tipo == "disegno"]
    for n in sorted(set(pagina.grafici) - visti):
        pagina.blocchi.append(Blocco(tipo="disegno", etichetta="", testo="", formule=[], note_formula=[], cornice="nessuna", accanto_a=0, a_destra=False,
                                     tabella=[], disegno=n))
        log.warning(f"   {pagina.tag} ⚠️ disegno {n} non collocato nel discorso: aggiunto in fondo alla pagina.")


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
        base = pagina.cartella / f"disegno_p{pagina.num}_{n}"
        render = None
        try:
            svg = estrai_svg(proposte.get(n, ""))
            base.with_name(base.name + "_proposta.svg").write_text(svg, encoding="utf-8")  # per giudicarlo a mano
            verifica_viewbox(svg, *rif.size)
            render = renderizza_svg(svg, rif.size)
            if FEDELTA_SVG == "libera":
                fedele, difetti = True, []
            else:
                fedele, difetti = confronto_geometrico(rif, render, LARGHEZZA_CONFRONTO[FEDELTA_SVG])
        except Exception as e:
            fedele, difetti = False, [str(e)]
        if render is not None:
            confronto = Image.new("RGB", (rif.width, rif.height * 2 + 20), "gray")
            confronto.paste(rif, (0, 0))
            confronto.paste(render, (0, rif.height + 20))
            confronto.save(base.with_name(base.name + "_confronto.png"))  # sopra l'originale, sotto l'SVG
        if not fedele:
            log.info(f"   {pagina.tag} 🖼️ disegno {n}: SVG scartato dal controllo geometrico ({'; '.join(difetti)}), "
                     f"uso l'originale ripulito.")
            continue
        percorso = base.with_suffix(".svg")
        percorso.write_text(svg, encoding="utf-8")
        pagina.grafici[n] = percorso
        pagina.confronti[n] = confronto
        log.info(f"   {pagina.tag} ✏️ disegno {n}: SVG passato al controllo geometrico ({FEDELTA_SVG}), in attesa di revisione.")


def usa_ripulito(pagina, n):
    pagina.grafici[n] = pagina.ripuliti[n]
    pagina.confronti.pop(n, None)


# ==========================================
# FASE 4: COMPILAZIONE, RIPARAZIONE E CONTROLLO DELLA PAGINA
# ==========================================
def compila_pagina(pagina):
    (pagina.cartella / f"{pagina.nome}.typ").write_text(pagina.sorgente(), encoding="utf-8")
    return compila(pagina.cartella, f"{pagina.nome}.typ")


def fogli_pagina(pagina):
    with pymupdf.open(pagina.cartella / f"{pagina.nome}.pdf") as pdf:
        return pdf.page_count


def compatta_pagina(pagina):
    """Una pagina di appunti dovrebbe restare un foglio: si stringono gli spazi verticali (e i disegni) solo quanto basta.

    Si prova un livello di COMPATTEZZA alla volta e si tiene il primo che dà il minor numero di fogli. Il testo e le
    formule non cambiano dimensione; se nessun livello fa risparmiare un foglio, la pagina resta com'era.
    """
    fogli = []
    for livello in range(len(COMPATTEZZA)):
        pagina.compattezza = livello
        ok, output = compila_pagina(pagina)
        if not ok or (livello and "converge" in output):  # un livello che non si stabilizza non si usa
            fogli.append(float("inf"))
            continue
        fogli.append(fogli_pagina(pagina))
        if fogli[-1] == 1:
            break
    pagina.compattezza = fogli.index(min(fogli))
    if pagina.compattezza != len(fogli) - 1:
        compila_pagina(pagina)  # il PDF della pagina corrisponde al livello scelto
    if pagina.compattezza:
        log.info(f"   {pagina.tag} 📐 Compattezza {pagina.compattezza}: {fogli[0]} → {fogli[pagina.compattezza]} fogli.")


def errore_blocco(pagina, blocco):
    """Compila un blocco da solo: '' se funziona, altrimenti l'errore di Typst."""
    nome = f"prova_{pagina.num}.typ"
    (pagina.cartella / nome).write_text(pagina.sorgente(pagina.rendi(blocco)), encoding="utf-8")
    ok, output = compila(pagina.cartella, nome)
    return "" if ok else output


def sostituibile(vecchio, nuovo):
    """Una modifica non può spostare disegni né far sparire contenuto."""
    if (vecchio.tipo == "disegno" or nuovo.tipo == "disegno") and (vecchio.tipo, vecchio.disegno) != (nuovo.tipo, nuovo.disegno):
        return False
    collegate = lambda b: len(b.note_formula) - len(note_scollegate(b))
    if collegate(nuovo) < collegate(vecchio):  # una nota unita al suo pezzo di formula non si scollega
        return False
    return len(nuovo.contenuto()) >= 0.6 * len(vecchio.contenuto())


def eredita(nuovo, vecchio):
    """Un blocco riscritto resta accanto al disegno a cui era legato."""
    if vecchio.accanto_a and not nuovo.accanto_a and nuovo.tipo != "disegno":
        nuovo.accanto_a = vecchio.accanto_a
    return nuovo


def ripara_in_locale(pagina, i, errore):
    """Rimedi gratuiti per un blocco guasto. True se ora compila."""
    b = pagina.blocchi[i]
    file = pagina.grafici.get(b.disegno)
    if b.tipo == "disegno" and file and file.suffix == ".svg":
        usa_ripulito(pagina, b.disegno)
        if not errore_blocco(pagina, b):
            log.info(f"   {pagina.tag} 🔁 {file.name} illeggibile da Typst, uso il disegno ripulito.")
            return True
    prova = lambda campo: pagina.riparazioni.prova_cache(campo, errore) or campo
    nuovo = b.model_copy(update={"testo": prova(b.testo), "etichetta": prova(b.etichetta),
                                 "formule": [prova(f) for f in b.formule],
                                 "note_formula": [n.model_copy(update={"testo": prova(n.testo)}) for n in b.note_formula],
                                 "tabella": [[prova(c) for c in r] for r in b.tabella]})
    if nuovo != b and not errore_blocco(pagina, nuovo):
        pagina.blocchi[i] = nuovo
        log.info(f"   {pagina.tag} ♻️ Errore già visto, riapplico la riparazione nota (0 token).")
        return True
    return False


def ripara_blocchi(pagina, guasti):
    """Una chiamata per tutti i blocchi guasti {indice: errore}. Restituisce quelli ancora guasti."""
    casi = [(i, pagina.blocchi[i]) for i in guasti]
    errori = "\n".join(guasti.values())
    contenuti = "\n".join(b.contenuto() for _, b in casi)
    richiesta = (pagina.memoria.blocco_pertinenti(errori, contenuti)
                 + "".join(dict.fromkeys(pagina.riparazioni.esempi_simili(e) for e in guasti.values()))
                 + "\n\n".join(f"{elenca_blocchi([caso])}\nERRORE: {riassunto_errore(guasti[caso[0]])}" for caso in casi))
    risposta = chiedi_gemini("riparazione", [richiesta],
                             PROMPT_RIPARAZIONE + pagina.memoria.blocco_sistema(), Riparazione)
    restano = dict(guasti)
    for r in risposta.blocchi:
        if r.indice not in restano:
            continue
        vecchio = pagina.blocchi[r.indice]
        nuovo = eredita(normalizza_blocco(r.blocco), vecchio)
        if not sostituibile(vecchio, nuovo):
            continue
        errore = errore_blocco(pagina, nuovo)
        if not errore:
            salva_log_errore(guasti[r.indice], vecchio.contenuto(), nuovo.contenuto(),
                             pagina.sorgente(pagina.rendi(vecchio)))
            pagina.riparazioni.registra(guasti[r.indice], vecchio.contenuto(), nuovo.contenuto())
            pagina.blocchi[r.indice] = nuovo
            del restano[r.indice]
        else:
            pagina.blocchi[r.indice], restano[r.indice] = nuovo, errore  # il giro dopo riparte da qui
    return restano


def riassunto_errore(output):
    """Messaggio e suggerimenti di Typst, senza le righe del template che non aiutano a capire."""
    righe = [r.strip() for r in output.splitlines()]
    return " ".join(r for r in righe if r.startswith("error:") or "hint:" in r)


def rendi_compilabile(pagina):
    """Porta la pagina a compilare, sempre: nel caso peggiore un blocco viene stampato senza interpretarlo."""
    if compila_pagina(pagina)[0]:
        return True
    guasti = {}
    for i, b in enumerate(pagina.blocchi):
        errore = errore_blocco(pagina, b)
        if errore and not ripara_in_locale(pagina, i, errore):
            guasti[i] = errore
    originali = {i: pagina.blocchi[i] for i in guasti}
    pagina.riparati += len(guasti)
    for giro in range(MAX_GIRI_RIPARAZIONE if USA_SELF_HEALING else 0):
        if not guasti:
            break
        log.info(f"   {pagina.tag} 🛠️ {len(guasti)} blocchi da riparare (giro {giro + 1}/{MAX_GIRI_RIPARAZIONE}): "
                 + "; ".join(sorted({messaggio_errore(e) for e in guasti.values()})))
        try:
            guasti = ripara_blocchi(pagina, guasti)
        except Exception as e:
            pagina.senza_revisione |= isinstance(e, ApiBloccata)
            log.error(f"   {pagina.tag} ❌ Riparazione fallita: {e}")
            break
    for i in guasti:
        pagina.blocchi[i] = originali[i]
        pagina.grezzi.append(originali[i])
        log.warning(f"   {pagina.tag} ⚠️ Blocco {i} non convertito: nel PDF è segnalato 'da rivedere a mano'.")
    ok, output = compila_pagina(pagina)
    if not ok:
        log.error(f"\n   {pagina.tag} ❌ La pagina non compila:\n{'-' * 50}\n{output}\n{'-' * 50}")
    return ok


def fuori_margine(pdf):
    """Testi che escono dai margini laterali (non dovrebbe succedere: il layout è fisso)."""
    trovati = []
    with pymupdf.open(pdf) as doc:
        for foglio in doc:
            for x0, _, x1, _, parola, *_ in foglio.get_text("words"):
                if x0 < MARGINE_X_PT - 4 or x1 > foglio.rect.width - MARGINE_X_PT + 4:
                    trovati.append(parola)
    return trovati


def motivi_revisione(pagina):
    """Segnali che la pagina può avere errori che solo la revisione (foto + render) vede. Lista vuota = pagina pulita.

    Tutto locale, nessuna chiamata: senza segnali la revisione si salta e si risparmia la chiamata più cara.
    """
    motivi = []
    if not pagina.testo_mathpix:
        motivi.append("testo letto senza Mathpix")
    mancanti = parole_mancanti(pagina.testo_mathpix, pagina.blocchi)
    if mancanti:
        motivi.append(f"{len(mancanti)} parole di Mathpix assenti")
    if pagina.riparati:
        motivi.append(f"{pagina.riparati} blocchi riparati")
    if pagina.grafici:
        motivi.append(f"{len(pagina.grafici)} disegni")
    # Gli affiancamenti confermati dalle posizioni delle righe di Mathpix sono già sistemati (affianca_da_geometria).
    dubbi = affiancamenti_dubbi(pagina.blocchi, pagina.righe_mathpix)
    if dubbi:
        motivi.append(f"{len(dubbi)} blocchi affiancati non confermati dalla pagina")
    if any(note_scollegate(b) for b in pagina.blocchi):
        motivi.append("note di formula non collegate")
    try:
        if fuori_margine(pagina.cartella / f"{pagina.nome}.pdf"):
            motivi.append("testi fuori dai margini")
    except Exception:  # PDF illeggibile: meglio rivedere
        motivi.append("PDF della pagina non leggibile")
    return motivi


def rivedi_pagina(pagina, img):
    """Una chiamata che controlla completezza, correttezza e SVG. Tutto il resto è locale."""
    svg = sorted(pagina.confronti)
    mancanti = parole_mancanti(pagina.testo_mathpix, pagina.blocchi)
    try:
        pdf = pagina.cartella / f"{pagina.nome}.pdf"
        render = []
        with pymupdf.open(pdf) as doc:
            for foglio in list(doc)[:MAX_RENDER_CONTROLLO]:
                pix = foglio.get_pixmap(dpi=DPI_CONTROLLO)
                render.append(Image.frombytes("RGB", (pix.width, pix.height), pix.samples))
        fuori = fuori_margine(pdf)
        blocchi = elenca_blocchi(enumerate(pagina.blocchi))
        scollegate = [f"nota {n} del blocco [{i}]" for i, b in enumerate(pagina.blocchi) for n in note_scollegate(b)]
        contenuti = [pagina.memoria.blocco_pertinenti(blocchi) + f"BLOCCHI ATTUALI:\n{blocchi}\n\n"
                     f"NOTE DI FORMULA NON COLLEGATE: {', '.join(scollegate) or 'nessuna'}\n"
                     f"PAROLE FORSE MANCANTI: {', '.join(mancanti) or 'nessuna'}\n"
                     f"TESTI FUORI DAI MARGINI: {' '.join(fuori) or 'nessuno'}",
                     "FOTO ORIGINALE:", img, "RENDER DEL PDF:", *render]
        for n in svg:
            contenuti += [f"CONFRONTO disegno {n}:", pagina.confronti[n]]
        with pagina.turno("revisione"):
            revisione = chiedi_gemini("revisione", contenuti,
                                      PROMPT_REVISIONE + pagina.memoria.blocco_sistema(), Revisione)
    except Exception as e:
        pagina.senza_revisione |= isinstance(e, ApiBloccata)
        log.warning(f"   {pagina.tag} ⚠️ Revisione fallita, tengo la versione attuale: {e}")
        revisione = Revisione(modifiche=[], disegni_infedeli=[  # SVG mai visti da nessuno: via
            DisegnoInfedele(numero=n, difetto="revisione non riuscita") for n in svg])

    infedeli = {d.numero: d.difetto for d in revisione.disegni_infedeli}
    for n in svg:
        if n in infedeli:
            usa_ripulito(pagina, n)
            log.info(f"   {pagina.tag} 🖼️ disegno {n}: SVG non approvato ({infedeli[n]}), uso l'originale ripulito.")
        else:
            log.info(f"   {pagina.tag} ✅ disegno {n}: SVG approvato.")
    applica_revisione(pagina, revisione.modifiche)
    restano = parole_mancanti(pagina.testo_mathpix, pagina.blocchi)
    if restano:
        log.warning(f"   {pagina.tag} 🔎 Parole lette da Mathpix e assenti dal PDF (possono essere errori di lettura): "
                    + ", ".join(restano))


def applica_revisione(pagina, modifiche):
    """Applica ogni modifica che compila e non fa perdere contenuto; le altre si scartano."""
    prima, applicate = list(pagina.blocchi), 0
    # Dall'ultimo blocco al primo, così gli indici restano validi; a parità di indice gli inserimenti
    # (in ordine inverso, per ritrovarli in quello giusto) precedono la sostituzione.
    for m in sorted(reversed(modifiche), key=lambda m: (-m.indice, m.azione == "sostituisci")):
        nuovo = normalizza_blocco(m.blocco)
        if m.azione == "inserisci_dopo":
            valida = -1 <= m.indice < len(prima) and nuovo.tipo != "disegno" and not nuovo.vuoto()
        else:
            valida = 0 <= m.indice < len(prima) and sostituibile(prima[m.indice], nuovo)
        if not valida or errore_blocco(pagina, nuovo):
            continue
        if m.azione == "inserisci_dopo":
            pagina.blocchi.insert(m.indice + 1, nuovo)
        else:
            pagina.blocchi[m.indice] = eredita(nuovo, prima[m.indice])
        applicate += 1
    pagina.blocchi = togli_doppioni(pagina.blocchi)
    if not compila_pagina(pagina)[0]:
        pagina.blocchi = prima
        applicate = 0
        compila_pagina(pagina)
    log.info(f"   {pagina.tag} ✅ Revisione conclusa: {applicate}/{len(modifiche)} modifiche applicate.")


def elabora_pagina(pagina):
    if api_bloccata():
        return False  # Gemini non accetta più chiamate: inutile leggere la pagina
    log.info(f"➡️  {pagina.tag} Avvio...")
    try:
        img = apri_immagine(pagina.img)
        testo, geometria = estrai_testo_mathpix(pagina.img, pagina.tag) if USA_MATHPIX else (None, None)
        pagina.testo_mathpix = testo or ""
        pagina.righe_mathpix = righe_da_risposta(geometria)
        if geometria:
            (pagina.cartella / f"{pagina.nome}_righe.json").write_text(
                json.dumps(geometria, ensure_ascii=False), encoding="utf-8")
        disegni = estrai_contenuto(pagina, img)
        if pagina.scartata:
            return True
        affianca_da_geometria(pagina, "lettura")
        grezzi = ritaglia_disegni(img, disegni, pagina)
        collega_disegni(pagina)
        vettorializza(pagina, grezzi)
        if not rendi_compilabile(pagina):
            return False
        if USA_CONTROLLO_VISIVO:
            motivi = motivi_revisione(pagina)
            if motivi or not REVISIONE_SOLO_SE_SERVE:
                if REVISIONE_SOLO_SE_SERVE:
                    log.info(f"   {pagina.tag} 🔍 Revisione necessaria: {', '.join(motivi)}.")
                rivedi_pagina(pagina, img)
                affianca_da_geometria(pagina, "revisione")
            else:
                log.info(f"   {pagina.tag} ⏭️ Revisione saltata: nessun segnale di problemi.")
        compatta_pagina(pagina)
        (pagina.cartella / f"{pagina.nome}.json").write_text(
            json.dumps([b.model_dump() for b in pagina.blocchi], indent=1, ensure_ascii=False), encoding="utf-8")
        return True
    except Exception as e:
        if isinstance(e, ApiBloccata):
            log.warning(f"   {pagina.tag} ⛔ Pagina saltata: Gemini non accetta più chiamate.")
        else:
            log.exception(f"   {pagina.tag} ❌ Errore non gestito, pagina saltata: {e}")
        return False
    finally:
        for prova in pagina.cartella.glob(f"prova_{pagina.num}.*"):
            prova.unlink(missing_ok=True)


# ==========================================
# DOCUMENTO COMPLETO
# ==========================================
def componi_documento(pagine, apertura="", a_capo=None):
    """Ogni pagina di appunti inizia su un foglio nuovo (e può occuparne più di uno).

    `apertura`: copertina e indice dei documenti di più pagine (vedi apertura_documento).
    `a_capo`: {numero pagina: False} per le pagine dopo cui si continua sullo stesso foglio (vedi impagina_documento).
    """
    a_capo = a_capo or {}
    parti = [INTESTAZIONE, MARCATORE_CORPO, apertura]
    for i, pagina in enumerate(pagine):
        if i:
            prima = pagine[i - 1].num
            parti.append(f"\n#segue-appunti({prima}, {'true' if a_capo.get(prima, True) else 'false'})\n")
        parti.append(f"\n// ==========================\n// --- PAGINA {pagina.num} ---\n"
                     f"// ==========================\n{pagina.parametri()}#inizio-appunti({pagina.num})\n"
                     f"{pagina.corpo()}\n")
    return "".join(parti)


def impagina_documento(pagine, apertura, cartella, file_typst):
    """Scrive il documento finale decidendo dopo quali pagine andare a foglio nuovo.

    Una pagina che sta in un foglio solo è seguita da un foglio nuovo; dopo una pagina che sfora sul foglio successivo
    si continua subito sotto, senza lasciare vuota la fine del foglio. I fogli si leggono dal documento stesso e si
    ricalcolano finché le scelte non cambiano più: una pagina che parte a metà foglio può a sua volta sforare.
    Ogni giro è un passaggio di impaginazione di Typst (nessuna chiamata API).
    """
    a_capo = {}
    for _ in range(MAX_GIRI_IMPAGINAZIONE):
        file_typst.write_text(componi_documento(pagine, apertura, a_capo), encoding="utf-8")
        fogli = fogli_appunti(cartella, file_typst.name)
        if fogli is None:
            log.warning("⚠️ Fogli delle pagine non leggibili: ogni pagina inizia su un foglio nuovo.")
            a_capo = {}
            break
        nuovo = {}
        for p in pagine[:-1]:
            inizio, fine = fogli.get(p.num, (None, None))
            if inizio is not None and fine is not None and fine > inizio:
                nuovo[p.num] = False
        if nuovo == a_capo:
            return
        a_capo = nuovo
    file_typst.write_text(componi_documento(pagine, apertura, a_capo), encoding="utf-8")


def anno_accademico_corrente():
    oggi = datetime.now()
    inizio = oggi.year if oggi.month >= 9 else oggi.year - 1
    return f"{inizio}–{inizio + 1}"


def chiedi_copertina():
    """Titolo, autore e anno della copertina, chiesti all'utente: non vengono mai inventati.

    Senza un terminale (es. chiamata da un server) non si può chiedere: il documento avrà solo l'indice.
    """
    if sys.stdin is None or not sys.stdin.isatty():
        log.warning("⚠️ Documento di più pagine senza dati della copertina (nessun terminale): solo l'indice. "
                    "Passa copertina={...} a processa_documento per averla.")
        return None
    print("\n📘 Documento di più pagine: dati della copertina (Invio = lascia vuoto / accetta la proposta).")
    titolo = ""
    while not titolo:
        titolo = input("   Titolo (obbligatorio): ").strip()
    autore = input("   Autore (compare come 'Appunti di ...'): ").strip()
    proposta = anno_accademico_corrente()
    anno = input(f"   Anno accademico [{proposta}]: ").strip() or proposta
    sottotitolo = input("   Sottotitolo (facoltativo, es. il docente): ").strip()
    return {"titolo": titolo, "autore": autore, "anno": anno, "sottotitolo": sottotitolo}


def processa_documento(file_input, copertina=None):
    """Elabora il documento e riepiloga quanto è costato, anche se la run fallisce o viene interrotta.

    Con più pagine il PDF finale ha copertina e indice. `copertina` = {"titolo", "autore", "anno", "sottotitolo"};
    se manca viene chiesta all'utente prima di iniziare (le chiamate API partono solo dopo).
    """
    job_id = uuid.uuid4().hex[:8]
    cartella = CARTELLA_OUTPUT / f"temp_job_{job_id}"
    cartella.mkdir(parents=True, exist_ok=True)
    log.info(f"🚀 Avvio elaborazione isolata [{job_id}] per: {file_input}")

    immagini = rasterizza_input(file_input, cartella)
    multipagina = COPERTINA_E_INDICE and len(immagini) > 1
    if multipagina and copertina is None:
        copertina = chiedi_copertina()
    with nuova_run() as costi:
        try:
            pdf = _converti(immagini, cartella, job_id, multipagina, copertina or {})
            if pdf and not api_bloccata():
                manutenzione_memoria()
            return pdf
        finally:
            log.info(costi.riepilogo(len(immagini)))
            try:
                costi.salva(f"{job_id} {os.path.basename(str(file_input))}", len(immagini), cartella)
            except OSError as e:  # es. storico aperto in Excel: non deve far perdere il PDF
                log.warning(f"⚠️ Costi non salvati su file: {e}")


def _converti(immagini, cartella, job_id, multipagina=False, copertina=None):
    riapri_api()
    # Regole lette una volta: le generali formano un prompt di sistema identico per tutte le pagine.
    memoria = MemoriaRegole(carica_regole())
    riparazioni = MemoriaRiparazioni()
    log.info(f"🧠 Memoria: {len(memoria.generali)} regole generali, {len(memoria.specifiche)} specifiche, "
             f"{len(riparazioni)} riparazioni note.")
    apripista = Apripista() if APRIPISTA_CACHE and len(immagini) > 1 else None
    pagine = [Pagina(num=i, img=p, cartella=cartella, memoria=memoria, riparazioni=riparazioni,
                     multipagina=multipagina, apripista=apripista)
              for i, p in enumerate(immagini, 1)]

    with ThreadPoolExecutor(max_workers=MAX_PAGINE_PARALLELE) as pool:
        esiti = list(pool.map(nel_contesto(elabora_pagina), pagine))

    tolte = [p.num for p, ok in zip(pagine, esiti) if ok and p.scartata]
    if tolte:
        log.info(f"⏭️ Copertina/indice scritti a mano tolti: pagine {tolte}")
    pagine_ok = [p for p, ok in zip(pagine, esiti) if ok and not p.scartata]
    saltate = [p.num for p, ok in zip(pagine, esiti) if not ok]
    if saltate:
        log.warning(f"⚠️ Pagine non convertite: {saltate}")
    if api_bloccata():
        incomplete = [p.num for p, ok in zip(pagine, esiti) if ok and p.senza_revisione]
        log.error(f"\n⛔ Run interrotta da Gemini: {api_bloccata()}\n"
                  f"   Pagine convertite: {len(pagine_ok)}/{len(pagine)}"
                  + (f"; senza revisione o riparazione completa: {incomplete}" if incomplete else "") + ".\n"
                  f"   Risolto il blocco, rilancia lo stesso PDF: le letture di Mathpix sono in cache e non si ripagano.")
    if not pagine_ok:
        log.error("❌ ERRORE CRITICO: nessuna pagina convertita, niente da compilare.")
        return None

    file_typst = cartella / "documento_finale.typ"
    apertura = ""
    if multipagina:
        c = copertina or {}
        apertura = apertura_documento(c.get("titolo", ""), c.get("autore", ""), c.get("anno", ""), c.get("sottotitolo", ""))
    impagina_documento(pagine_ok, apertura, cartella, file_typst)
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
    file_test = BASE_DIR / "test_inputs" / "Test multipagina" / "Appunti_TEORICA_1_p09-11.pdf"
    if file_test.exists():
        processa_documento(file_test)
    else:
        log.error(f"❌ File '{file_test}' non trovato.")
