"""Configurazione e utilità condivise da core_engine.py e trainer_memoria.py."""

import logging
import os
import random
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

load_dotenv(BASE_DIR / ".env")

MODELLO = "gemini-3.8-flash"
TIMEOUT_GEMINI_MS = 300_000        # una singola richiesta (le pagine dense richiedono molto output)
TENTATIVI_API = 4
TENTATIVI_JSON = 2                 # risposte non valide: si pagano, quindi un solo nuovo tentativo
ATTESA_BASE_S = 2                  # backoff: 2s, 4s, 8s (+ jitter casuale)
CODICI_RITENTABILI = {408, 429, 500, 502, 503, 504}

# Ragionamento per fase ("MINIMAL", "LOW", "MEDIUM", "HIGH"); se assente, default del modello.
# I token di ragionamento si pagano come output: il riepilogo dei costi mostra quanto pesano.
THINKING = {"riparazione": "LOW"}  # correggere la sintassi di un blocco non richiede un ragionamento lungo

log = logging.getLogger("notes_converter")
client = genai.Client(
    api_key=os.getenv("GEMINI_API_KEY"),
    http_options=types.HttpOptions(timeout=TIMEOUT_GEMINI_MS),
)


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


def chiedi_gemini(fase, contents, system, schema):
    """Chiamata unica a Gemini: output JSON validato, retry sugli errori temporanei, costo registrato.

    - fase: nome con cui la chiamata compare nel riepilogo dei costi.
    - system: istruzioni statiche. Tenerle qui, identiche tra le chiamate, e mettere
      in `contents` solo le parti variabili permette la cache implicita del prefisso.
    - schema: modello Pydantic della risposta.
    """
    thinking = THINKING.get(fase)
    config = types.GenerateContentConfig(
        system_instruction=system,
        response_mime_type="application/json",
        response_schema=schema,
        thinking_config=types.ThinkingConfig(thinking_level=thinking) if thinking else None,
    )
    non_valide = 0
    for tentativo in range(TENTATIVI_API):
        ultimo = tentativo == TENTATIVI_API - 1
        try:
            risposta = client.models.generate_content(model=MODELLO, contents=contents, config=config)
            registro().gemini(fase, MODELLO, risposta.usage_metadata)  # anche se poi il JSON non è valido
            if risposta.parsed is None:
                raise RispostaNonValida(f"JSON non conforme allo schema: {(risposta.text or '')[:200]}")
            return risposta.parsed
        except genai_errors.APIError as e:
            registro().fallita(fase, addebito_incerto=e.code in (408, 504))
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
        log.warning(f"   ⏳ Gemini: {motivo}, nuovo tentativo tra {attesa:.0f}s...")
        time.sleep(attesa)
