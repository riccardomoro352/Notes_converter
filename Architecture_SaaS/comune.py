"""Configurazione e utilità condivise da core_engine.py e trainer_memoria.py."""

import logging
import os
import random
import re
import time
from pathlib import Path

import httpx
from dotenv import load_dotenv
from google import genai
from google.genai import errors as genai_errors
from google.genai import types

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
ATTESA_BASE_S = 2                  # backoff: 2s, 4s, 8s (+ jitter casuale)
CODICI_RITENTABILI = {408, 429, 500, 502, 503, 504}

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


def attesa_backoff(tentativo):
    """Attesa esponenziale con jitter, così le richieste parallele non riprovano tutte insieme."""
    return ATTESA_BASE_S * 2 ** tentativo + random.uniform(0, 1)


def estrai_blocco_codice(testo):
    """Toglie l'eventuale recinto ```lang ... ``` attorno al codice."""
    m = re.search(r"```[\w-]*\n?(.*?)```", testo, re.DOTALL)
    return (m.group(1) if m else testo).strip()


class RispostaNonValida(Exception):
    """Gemini ha risposto, ma il JSON non rispetta lo schema richiesto."""


def chiedi_gemini(contents, schema=None, system=None, thinking=None, risoluzione=None):
    """Chiamata unica a Gemini con retry e backoff sugli errori temporanei.

    - schema: modello Pydantic (o list[...]) -> restituisce l'oggetto già validato.
    - system: istruzioni statiche. Tenerle qui, identiche tra le chiamate, e mettere
      in `contents` solo le parti variabili permette la cache implicita del prefisso.
    - thinking: livello di ragionamento ("LOW", "MEDIUM", "HIGH"), None = default del modello.
    - risoluzione: types.MediaResolution per le immagini, None = default.
    """
    config = types.GenerateContentConfig(
        system_instruction=system,
        response_mime_type="application/json" if schema else None,
        response_schema=schema,
        thinking_config=types.ThinkingConfig(thinking_level=thinking) if thinking else None,
        media_resolution=risoluzione,
    )
    for tentativo in range(TENTATIVI_API):
        ultimo = tentativo == TENTATIVI_API - 1
        try:
            risposta = client.models.generate_content(model=MODELLO, contents=contents, config=config)
            if schema is None:
                return (risposta.text or "").strip()
            if risposta.parsed is None:
                raise RispostaNonValida(f"JSON non conforme allo schema: {(risposta.text or '')[:200]}")
            return risposta.parsed
        except genai_errors.APIError as e:
            if e.code not in CODICI_RITENTABILI or ultimo:
                raise
            motivo = f"errore {e.code}"
        except (httpx.TransportError, RispostaNonValida) as e:  # rete, timeout, JSON troncato
            if ultimo:
                raise
            motivo = type(e).__name__
        attesa = attesa_backoff(tentativo)
        log.warning(f"   ⏳ Gemini: {motivo}, nuovo tentativo tra {attesa:.0f}s...")
        time.sleep(attesa)
