"""Costo di una run: ogni chiamata API viene registrata e valorizzata con il listino.

Nessuna dipendenza da API o .env. I token sono quelli dichiarati da Gemini in ogni risposta;
i dollari sono una stima da listino (niente tasse, crediti gratuiti o piano free).
"""

import contextlib
import csv
import json
import threading
from contextvars import ContextVar, copy_context
from datetime import date, datetime
from pathlib import Path

FILE_STORICO = Path(__file__).resolve().parent / "storico_costi.csv"

# Dollari per milione di token, piano a pagamento standard: (valido dal, input, input da cache, output).
# L'output comprende i token di ragionamento. Fonte: https://ai.google.dev/gemini-api/docs/pricing
# letta il 2026-11-30. Se cambi MODELLO o Google cambia i prezzi, aggiorna qui.
PREZZI_GEMINI = {
    "gemini-3.8-flash": [
        (date.min, 0.75, 0.075, 3.75),
        (date(2027, 1, 1), 1.50, 0.15, 7.50),
    ],
}

# Fonte: https://mathpix.com/pricing/api letta il 2026-11-30 (fascia 0-1M). Oltre 12 righe Mathpix
# "può" applicare la tariffa a pagina: qui la si conta sempre, per non sottostimare.
PREZZO_MATHPIX_IMMAGINE = 0.002
PREZZO_MATHPIX_PAGINA = 0.005
RIGHE_MATHPIX_IMMAGINE = 12

CAMPI = ("chiamate", "fallite", "input", "cache", "output", "ragionamento", "usd")


def costo_gemini(modello, token_input, token_cache, token_output, giorno=None):
    """Dollari di una chiamata (token_input comprende i token da cache). None se il prezzo non è noto."""
    listino = PREZZI_GEMINI.get(modello)
    if not listino:
        return None
    giorno = giorno or date.today()
    _, p_in, p_cache, p_out = [voce for voce in listino if voce[0] <= giorno][-1]
    return ((token_input - token_cache) * p_in + token_cache * p_cache + token_output * p_out) / 1e6


class RegistroCosti:
    def __init__(self):
        self._lock = threading.Lock()
        self.fasi = {}
        self.incompleto = []  # motivi per cui il totale potrebbe essere sottostimato
        self.inizio = datetime.now()

    def _somma(self, fase, **valori):
        voce = self.fasi.setdefault(fase, dict.fromkeys(CAMPI, 0))
        for campo, valore in valori.items():
            voce[campo] += valore

    def _segnala(self, motivo):
        if motivo not in self.incompleto:
            self.incompleto.append(motivo)

    def gemini(self, fase, modello, uso):
        """uso: usage_metadata della risposta."""
        with self._lock:
            if uso is None:
                self._somma(fase, chiamate=1)
                self._segnala("una risposta di Gemini non dichiarava i token")
                return
            ingresso = (uso.prompt_token_count or 0) + (uso.tool_use_prompt_token_count or 0)
            cache = uso.cached_content_token_count or 0
            ragionamento = uso.thoughts_token_count or 0
            uscita = (uso.candidates_token_count or 0) + ragionamento
            usd = costo_gemini(modello, ingresso, cache, uscita)
            if usd is None:
                self._segnala(f"prezzo di {modello} assente in costi.py")
            self._somma(fase, chiamate=1, input=ingresso, cache=cache, output=uscita,
                        ragionamento=ragionamento, usd=usd or 0)

    def fallita(self, fase, addebito_incerto):
        """Tentativo senza risposta. Con un timeout il server può aver lavorato (e addebitato) lo stesso."""
        with self._lock:
            self._somma(fase, fallite=1)
            if addebito_incerto:
                self._segnala("richieste interrotte (rete/timeout): eventuale addebito non rilevabile")

    def mathpix(self, testo):
        righe = sum(1 for r in testo.splitlines() if r.strip())
        prezzo = PREZZO_MATHPIX_IMMAGINE if righe <= RIGHE_MATHPIX_IMMAGINE else PREZZO_MATHPIX_PAGINA
        with self._lock:
            self._somma("mathpix", chiamate=1, usd=prezzo)

    def totale(self):
        with self._lock:
            return {c: sum(v[c] for v in self.fasi.values()) for c in CAMPI}

    def riepilogo(self, pagine=0):
        tot = self.totale()
        righe = ["", "💰 COSTO STIMATO DELLA RUN (da listino, USD)",
                 f"{'fase':<16}{'chiamate':>9}{'input':>10}{'di cui cache':>14}"
                 f"{'output':>9}{'di cui ragion.':>16}{'costo':>11}"]
        for fase, v in [*sorted(self.fasi.items(), key=lambda f: -f[1]["usd"]), ("TOTALE", tot)]:
            righe.append(f"{fase:<16}{v['chiamate']:>9}{v['input']:>10}{v['cache']:>14}"
                         f"{v['output']:>9}{v['ragionamento']:>16}{v['usd']:>11.5f}")
        if pagine > 1:
            righe.append(f"Media per pagina: {tot['usd'] / pagine:.5f} USD")
        if tot["fallite"]:
            righe.append(f"Tentativi falliti: {tot['fallite']}")
        righe += [f"⚠️ Totale forse sottostimato: {m}" for m in self.incompleto]
        return "\n".join(righe)

    def salva(self, nome, pagine=0, cartella=None, storico=None):
        """Dettaglio in <cartella>/costi.json e una riga nello storico di tutte le run."""
        tot = self.totale()
        if cartella:
            (Path(cartella) / "costi.json").write_text(json.dumps(
                {"run": nome, "inizio": self.inizio.isoformat(timespec="seconds"), "pagine": pagine,
                 "valuta": "USD", "totale": tot, "fasi": self.fasi, "avvisi": self.incompleto},
                indent=4, ensure_ascii=False), encoding="utf-8")
        storico = Path(storico or FILE_STORICO)
        nuovo = not storico.exists()
        with open(storico, "a", newline="", encoding="utf-8-sig" if nuovo else "utf-8") as f:
            w = csv.writer(f, delimiter=";")  # ';' = si apre direttamente in Excel italiano
            if nuovo:
                w.writerow(["data", "run", "pagine", "chiamate", "token_input", "token_output", "costo_usd", "avvisi"])
            w.writerow([self.inizio.strftime("%Y-%m-%d %H:%M:%S"), nome, pagine, tot["chiamate"], tot["input"],
                        tot["output"], f"{tot['usd']:.5f}".replace(".", ","), " | ".join(self.incompleto)])


# ==========================================
# REGISTRO DELLA RUN IN CORSO
# ==========================================
# ContextVar e non variabile globale: più documenti elaborati insieme non mescolano i costi.
_corrente = ContextVar("registro_costi", default=None)


def registro():
    """Registro della run in corso (uno a perdere se nessuna run è aperta)."""
    return _corrente.get() or RegistroCosti()


@contextlib.contextmanager
def nuova_run():
    token = _corrente.set(RegistroCosti())
    try:
        yield _corrente.get()
    finally:
        _corrente.reset(token)


def nel_contesto(funzione):
    """Versione di `funzione` che, nei thread di un pool, scrive sul registro della run attuale."""
    contesto = copy_context()
    return lambda *a, **k: contesto.copy().run(funzione, *a, **k)
