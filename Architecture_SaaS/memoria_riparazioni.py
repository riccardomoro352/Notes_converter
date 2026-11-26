"""Memoria delle riparazioni passate (livello 3), costruita da error_log.json.

Da ogni riparazione registrata si ricavano i blocchi di righe cambiati (prima -> dopo).
Servono a due cose:
  1. cache: se ricompare lo stesso errore sulla stessa riga, si riapplica la riparazione
     nota e si ricompila, senza chiamare Gemini (zero token);
  2. esempi: quando Gemini serve, riceve 1-2 riparazioni passate dello stesso tipo
     di errore (solo le righe cambiate), che guidano la correzione meglio di una regola astratta.

Nessuna dipendenza da API o .env.
"""

import json
import threading
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

from typst_utils import classe_errore, messaggio_errore, riga_errore

FILE_LOG = Path(__file__).resolve().parent / "error_log.json"
MAX_RIGHE_BLOCCO = 6          # blocchi più grandi sono riscritture, non correzioni riutilizzabili
MAX_ESEMPI = 2
MAX_CARATTERI_ESEMPIO = 600


@dataclass
class Riparazione:
    messaggio: str   # 'error: unknown variable: matrix'
    classe: str      # 'error: unknown variable: *'
    blocchi: list    # [(righe_prima, righe_dopo), ...]
    riga: str        # riga di codice citata nell'errore ('' se assente)

    def blocco_principale(self):
        """Il blocco che contiene la riga dell'errore (altrimenti il primo)."""
        for righe_prima, righe_dopo in self.blocchi:
            if self.riga and any(r.strip() == self.riga for r in righe_prima):
                return righe_prima, righe_dopo
        return self.blocchi[0]


def _solo_spazi(righe_a, righe_b):
    return "".join(righe_a).split() == "".join(righe_b).split()


def blocchi_modificati(prima, dopo):
    """Blocchi di righe sostituite o cancellate tra due versioni (esclusi i cambi di soli spazi)."""
    a, b = prima.split("\n"), dopo.split("\n")
    blocchi = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag not in ("replace", "delete") or i2 - i1 > MAX_RIGHE_BLOCCO or j2 - j1 > MAX_RIGHE_BLOCCO:
            continue
        if not _solo_spazi(a[i1:i2], b[j1:j2]):
            blocchi.append((a[i1:i2], b[j1:j2]))
    return blocchi


def _da_voce_log(voce):
    errore, prima, dopo = voce.get("errore", ""), voce.get("rotto", ""), voce.get("riparato", "")
    if not (errore and prima and dopo):
        return None
    blocchi = blocchi_modificati(prima, dopo)
    if not blocchi:
        return None
    messaggio = messaggio_errore(errore)
    return Riparazione(messaggio, classe_errore(messaggio), blocchi, (riga_errore(errore) or "").strip())


class MemoriaRiparazioni:
    """Riparazioni note, lette una volta per documento e arricchite durante l'elaborazione."""

    def __init__(self, percorso_log=FILE_LOG):
        try:
            logs = json.loads(Path(percorso_log).read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            logs = []
        self._lock = threading.Lock()
        self.riparazioni = [r for r in map(_da_voce_log, logs) if r]

    def __len__(self):
        return len(self.riparazioni)

    def registra(self, errore, prima, dopo):
        """Aggiunge una riparazione appena fatta: le pagine successive possono già riusarla."""
        nuova = _da_voce_log({"errore": errore, "rotto": prima, "riparato": dopo})
        if nuova:
            with self._lock:
                self.riparazioni.append(nuova)

    def _elenco(self):
        with self._lock:
            return list(reversed(self.riparazioni))  # più recenti prima

    def prova_cache(self, corpo, errore):
        """Riapplica una riparazione nota per lo stesso errore sulla stessa riga.

        Restituisce (nuovo_corpo, chiave) oppure (None, None) se non c'è una riparazione applicabile.
        """
        messaggio, riga = messaggio_errore(errore), riga_errore(errore)
        if not messaggio or not riga or not riga.strip():
            return None, None
        for riparazione in self._elenco():
            if riparazione.messaggio != messaggio:
                continue
            for righe_prima, righe_dopo in riparazione.blocchi:
                if not any(r.strip() == riga.strip() for r in righe_prima):
                    continue
                blocco = "\n".join(righe_prima)
                if blocco.strip() and blocco in corpo:
                    return corpo.replace(blocco, "\n".join(righe_dopo), 1), (messaggio, blocco)
        return None, None

    def esempi_simili(self, errore):
        """Testo con 1-2 riparazioni passate dello stesso errore (o della stessa classe di errore)."""
        messaggio = messaggio_errore(errore)
        classe = classe_errore(messaggio)
        elenco = self._elenco()
        stessi = [r for r in elenco if r.messaggio == messaggio]
        simili = [r for r in elenco if r.classe == classe and r.messaggio != messaggio]
        esempi = []
        for riparazione in stessi + simili:
            righe_prima, righe_dopo = riparazione.blocco_principale()
            testo = (f"ERRORE: {riparazione.messaggio}\nPRIMA:\n" + "\n".join(righe_prima)
                     + "\nDOPO:\n" + "\n".join(righe_dopo))
            if len(testo) <= MAX_CARATTERI_ESEMPIO and testo not in esempi:
                esempi.append(testo)
            if len(esempi) == MAX_ESEMPI:
                break
        if not esempi:
            return ""
        return "RIPARAZIONI PASSATE DI ERRORI SIMILI (solo le righe cambiate):\n\n" + "\n\n".join(esempi) + "\n\n"
