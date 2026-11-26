"""Regole testuali apprese (regole_apprese.json) e selezione di quelle pertinenti.

Ogni regola ha:
  - testo:          la frase da mettere nel prompt
  - parole_chiave:  token letterali (funzioni Typst, comandi LaTeX, pezzi di messaggi d'errore)
                    che, se presenti nel testo in gioco, rendono la regola pertinente
  - generale:       True = vale per quasi ogni pagina, va sempre nelle istruzioni di sistema
  - creata:         data di creazione; se dopo questa data il suo errore si ripresenta spesso,
                    il trainer la promuove a generale (vedi trainer_memoria.py)

Le regole generali stanno nel prefisso fisso (cacheable); quelle specifiche vengono
aggiunte al messaggio variabile solo quando servono, così il prompt non cresce con la memoria.
"""

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

FILE_REGOLE = Path(__file__).resolve().parent / "regole_apprese.json"
MAX_REGOLE_PERTINENTI = 8  # tetto alle regole specifiche aggiunte a una singola chiamata


@dataclass
class Regola:
    testo: str
    parole_chiave: list = field(default_factory=list)
    generale: bool = False
    creata: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))

    def pertinenza(self, testo):
        """Numero di parole chiave presenti nel testo (0 = non pertinente)."""
        return sum(1 for k in self.parole_chiave if k and k in testo)


def carica_regole(percorso=FILE_REGOLE):
    try:
        dati = json.loads(percorso.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return []
    regole = []
    for voce in dati:
        if isinstance(voce, str):  # formato vecchio: senza parole chiave, quindi sempre inclusa
            regole.append(Regola(voce, [], True))
        elif isinstance(voce, dict) and voce.get("testo"):
            regola = Regola(voce["testo"], list(voce.get("parole_chiave", [])), bool(voce.get("generale")))
            regola.creata = voce.get("creata") or regola.creata
            regole.append(regola)
    return regole


def salva_regole(regole, percorso=FILE_REGOLE):
    percorso.write_text(json.dumps([asdict(r) for r in regole], indent=4, ensure_ascii=False), encoding="utf-8")


def _elenco(regole):
    return "\n".join(f"- {r.testo}" for r in regole)


class MemoriaRegole:
    """Le regole di un documento, lette una volta e condivise da tutte le pagine."""

    def __init__(self, regole):
        self.generali = [r for r in regole if r.generale]
        self.specifiche = [r for r in regole if not r.generale]

    def blocco_sistema(self):
        """Regole generali: identiche per ogni chiamata del documento -> vanno nella system instruction."""
        elenco = _elenco(self.generali) or "- Nessuna regola generale."
        return f"\n\nREGOLE APPRESE DAGLI ERRORI PASSATI (MASSIMA PRIORITÀ):\n{elenco}"

    def blocco_pertinenti(self, *testi):
        """Regole specifiche le cui parole chiave compaiono nei testi dati (stringa vuota se nessuna)."""
        testo = "\n".join(t for t in testi if t)
        candidate = [(r.pertinenza(testo), i, r) for i, r in enumerate(self.specifiche)]
        scelte = [r for p, _, r in sorted(candidate, key=lambda c: (-c[0], c[1])) if p > 0]
        scelte = scelte[:MAX_REGOLE_PERTINENTI]
        if not scelte:
            return ""
        return f"REGOLE APPRESE PERTINENTI A QUESTO CASO (MASSIMA PRIORITÀ):\n{_elenco(scelte)}\n\n"
