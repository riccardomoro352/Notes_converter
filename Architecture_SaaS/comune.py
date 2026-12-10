"""Configurazione e utilità condivise da core_engine.py e trainer_memoria.py."""

import logging
import os
import random
import re
import threading
import time
from pathlib import Path

import httpx
from dotenv import load_dotenv
from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from costi import registro

# ==========================================
# CONFIGURAZIONE
# ==========================================
BASE_DIR = Path(__file__).resolve().parent
CARTELLA_PROMPT = BASE_DIR / "prompts"
FILE_LOG = BASE_DIR / "error_log.json"
CARTELLA_OUTPUT = BASE_DIR / "test_outputs"  # qui finiscono le cartelle temp_job_*


# ==========================================
# MODALITÀ OFFLINE (NOTES_OFFLINE=1)
# ==========================================
# Per gli strumenti che lavorano solo su job già fatti (revisione con Claude Code): nessun servizio a pagamento.
# Il client Gemini non viene creato, Mathpix si legge solo dalla cache su disco, .env non viene letto.
class ErroreModalitaOffline(RuntimeError):
    """Chiamata a un servizio a pagamento con la modalità offline attiva."""


def modalita_offline():
    return os.getenv("NOTES_OFFLINE", "").strip() == "1"


def vieta_se_offline(servizio):
    """Solleva ErroreModalitaOffline se la modalità offline è attiva."""
    if modalita_offline():
        raise ErroreModalitaOffline(
            f"{servizio}: chiamata bloccata, modalità offline attiva (NOTES_OFFLINE=1). "
            f"In questa modalità non si usano servizi a pagamento; Mathpix si legge solo dalla cache su disco.")


if not modalita_offline():
    load_dotenv(BASE_DIR / ".env")

MODELLO = "gemini-3.8-flash"
TIMEOUT_GEMINI_MS = 300_000        # una singola richiesta (le pagine dense richiedono molto output)
TENTATIVI_API = 4
TENTATIVI_JSON = 2                 # risposte non valide: si pagano, quindi un solo nuovo tentativo
ATTESA_BASE_S = 2                  # backoff: 2s, 4s, 8s (+ jitter casuale)
CODICI_RITENTABILI = {408, 429, 500, 502, 503, 504}
# Troppe richieste (429): si rallenta invece di arrendersi. Attese crescenti 8, 16, 32, 64 s, poi 90 s (~7 minuti in
# tutto), o quella indicata da Gemini se più lunga. Tier 1: 1.000 richieste e 2 milioni di token al minuto.
TENTATIVI_429 = 8
ATTESA_MAX_429_S = 90

# Ragionamento per fase ("MINIMAL", "LOW", "MEDIUM", "HIGH"); se assente, default del modello.
# I token di ragionamento si pagano come output: il riepilogo dei costi mostra quanto pesano.
THINKING = {"riparazione": "LOW"}  # correggere la sintassi di un blocco non richiede un ragionamento lungo

log = logging.getLogger("notes_converter")


def crea_client_gemini():
    """Il client Gemini. In modalità offline non viene mai creato."""
    vieta_se_offline("Gemini")
    return genai.Client(
        api_key=os.getenv("GEMINI_API_KEY"),
        http_options=types.HttpOptions(timeout=TIMEOUT_GEMINI_MS),
    )


class _ClientOffline:
    """Al posto del client in modalità offline: qualunque uso solleva ErroreModalitaOffline."""

    def __getattr__(self, nome):
        vieta_se_offline("Gemini")
        raise AttributeError(nome)  # modalità disattivata dopo l'import: il client vero non esiste


client = _ClientOffline() if modalita_offline() else crea_client_gemini()


def configura_log(livello=logging.INFO):
    """Log leggibili in console per gli script lanciati a mano."""
    logging.basicConfig(level=livello, format="%(message)s")
    # Niente log per ogni richiesta HTTP né messaggi informativi dell'SDK ("AFC is enabled...")
    for rumoroso in ("httpx", "google_genai"):
        logging.getLogger(rumoroso).setLevel(logging.WARNING)


# ==========================================
# UTILITÀ
# ==========================================
def carica_prompt(nome):
    return (CARTELLA_PROMPT / f"{nome}.txt").read_text(encoding="utf-8").strip()


def carica_skill():
    """Tutte le skill di lettura degli appunti, in ordine di nome (prefisso stabile = cache dei prompt)."""
    return "".join("\n\n" + f.read_text(encoding="utf-8").strip()
                   for f in sorted((CARTELLA_PROMPT / "skill").glob("*.txt")))


def attesa_backoff(tentativo):
    """Attesa esponenziale con jitter, così le richieste parallele non riprovano tutte insieme."""
    return ATTESA_BASE_S * 2 ** tentativo + random.uniform(0, 1)


class RispostaNonValida(Exception):
    """Gemini ha risposto, ma il JSON non rispetta lo schema richiesto."""


class ApiBloccata(Exception):
    """Gemini non accetta più chiamate (tetto di spesa, credito, limite giornaliero): ritentare non serve."""


# Errori che non passano aspettando qualche secondo: tetto di spesa del progetto, fatturazione, credito esaurito,
# limite di richieste al giorno (si azzera alle 9:00 italiane). Il 429 normale cita anche "billing" ("check your plan
# and billing details"): per i 429 decide il tipo di quota, non quella parola.
_RX_SPESA = re.compile(r"spend|budget|credit|prepa", re.IGNORECASE)
_RX_FATTURAZIONE = re.compile(r"spend|budget|credit|prepa|billing", re.IGNORECASE)
_RX_GIORNO = re.compile(r"per.?day|daily", re.IGNORECASE)
_RX_MINUTO = re.compile(r"per.?minute", re.IGNORECASE)
_RX_ATTESA = re.compile(r"retry.?delay\W*(\d+(?:\.\d+)?)s", re.IGNORECASE)
_blocco = {"motivo": ""}
_lock_blocco = threading.Lock()


def riapri_api():
    """Da chiamare all'inizio di ogni documento: un blocco di una run precedente non vale più."""
    with _lock_blocco:
        _blocco["motivo"] = ""


def api_bloccata():
    """Motivo per cui Gemini non accetta più chiamate in questa run ("" se le accetta)."""
    with _lock_blocco:
        return _blocco["motivo"]


def _testo_errore(e):
    return f"{getattr(e, 'status', '')} {getattr(e, 'message', '')} {getattr(e, 'details', '') or ''}"


def motivo_blocco(e):
    """Motivo leggibile se l'errore di Gemini è di quelli che non passano ritentando, altrimenti ""."""
    testo = _testo_errore(e)
    if e.code == 429:
        if _RX_MINUTO.search(testo):
            return ""  # limite al minuto: passa aspettando
        if _RX_GIORNO.search(testo):
            tipo = "limite di richieste al giorno raggiunto (si azzera alle 9:00 italiane)"
        elif _RX_SPESA.search(testo):
            tipo = "tetto di spesa o credito del progetto esaurito"
        else:
            return ""
    elif e.code in (400, 403) and _RX_FATTURAZIONE.search(testo):
        tipo = "tetto di spesa, fatturazione o credito del progetto"
    else:
        return ""
    return f"{tipo} - HTTP {e.code}: {(getattr(e, 'message', '') or '').strip()[:200]}"


def attesa_429(e, respinte):
    """Secondi da aspettare dopo il `respinte`-esimo 429: quanto chiede Gemini, se lo dice, o un'attesa crescente."""
    m = _RX_ATTESA.search(_testo_errore(e))  # es. "'retryDelay': '33s'" nei dettagli dell'errore
    suggerita = float(m.group(1)) if m else 0
    return min(ATTESA_MAX_429_S, max(suggerita, attesa_backoff(respinte + 1)))


def chiedi_gemini(fase, contents, system, schema):
    """Chiamata unica a Gemini: output JSON validato, retry sugli errori temporanei, costo registrato.

    - fase: nome con cui la chiamata compare nel riepilogo dei costi.
    - system: istruzioni statiche. Tenerle qui, identiche tra le chiamate, e mettere
      in `contents` solo le parti variabili permette la cache implicita del prefisso.
    - schema: modello Pydantic della risposta.
    """
    vieta_se_offline("Gemini")  # anche se la modalità è stata attivata dopo l'import
    thinking = THINKING.get(fase)
    config = types.GenerateContentConfig(
        system_instruction=system,
        response_mime_type="application/json",
        response_schema=schema,
        thinking_config=types.ThinkingConfig(thinking_level=thinking) if thinking else None,
    )
    non_valide = respinte = tentativo = 0  # tentativo: errori temporanei (rete, 5xx); respinte: 429 per frequenza
    while True:
        ultimo = tentativo == TENTATIVI_API - 1
        if api_bloccata():  # un'altra pagina ha già trovato il blocco: nessuna chiamata (e nessuna spesa) in più
            raise ApiBloccata(api_bloccata())
        try:
            risposta = client.models.generate_content(model=MODELLO, contents=contents, config=config)
            registro().gemini(fase, MODELLO, risposta.usage_metadata)  # anche se poi il JSON non è valido
            if risposta.parsed is None:
                raise RispostaNonValida(f"JSON non conforme allo schema: {(risposta.text or '')[:200]}")
            return risposta.parsed
        except genai_errors.APIError as e:
            registro().fallita(fase, addebito_incerto=e.code in (408, 504))
            blocco = motivo_blocco(e)
            if not blocco and e.code == 429 and respinte + 1 >= TENTATIVI_429:
                blocco = f"Gemini respinge le richieste da ~7 minuti (HTTP 429: {(getattr(e, 'message', '') or '')[:200]})"
            if blocco:
                with _lock_blocco:
                    primo = not _blocco["motivo"]
                    _blocco["motivo"] = _blocco["motivo"] or blocco
                if primo:
                    log.error(f"   ⛔ Gemini non accetta più chiamate: {blocco}")
                raise ApiBloccata(blocco) from e
            if e.code == 429:
                respinte += 1
                attesa = attesa_429(e, respinte)
                log.warning(f"   ⏳ Gemini: troppe richieste (429), nuovo tentativo tra {attesa:.0f}s...")
                time.sleep(attesa)
                continue
            if e.code not in CODICI_RITENTABILI or ultimo:
                raise
            motivo = f"errore {e.code}"
        except httpx.TransportError as e:  # rete, timeout
            registro().fallita(fase, addebito_incerto=True)
            if ultimo:
                raise
            motivo = type(e).__name__
        except RispostaNonValida:
            non_valide += 1
            if non_valide >= TENTATIVI_JSON or ultimo:
                raise
            motivo = "risposta JSON non valida"
        attesa = attesa_backoff(tentativo)
        tentativo += 1
        log.warning(f"   ⏳ Gemini: {motivo}, nuovo tentativo tra {attesa:.0f}s...")
        time.sleep(attesa)
