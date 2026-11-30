"""Contenuto di una pagina come lista di blocchi logici, e sua traduzione in Typst.

Gemini capisce COSA c'è scritto e restituisce i blocchi; COME si impagina lo decide solo il
template in typst_utils.py, uguale per ogni pagina. Nessuna dipendenza da API o .env.
"""

import difflib
import re
import unicodedata
from typing import Literal

from pydantic import BaseModel

from correzioni_typst import normalizza_corpo

Tipo = Literal["titolo", "sottotitolo", "paragrafo", "punto", "formula", "definizione", "risultato",
               "nota", "tabella", "disegno"]


class Blocco(BaseModel):
    tipo: Tipo
    etichetta: str             # titolo: fonte; punto: numero; nota: a cosa si riferisce; definizione/risultato: nome
    testo: str                 # testo, con formule in linea tra $...$
    formule: list[str]         # formule in evidenza, una per voce, senza $
    tabella: list[list[str]]   # solo tipo "tabella": righe di celle
    disegno: int               # solo tipo "disegno": numero del disegno, altrimenti 0

    def vuoto(self):
        return not (self.testo.strip() or any(f.strip() for f in self.formule) or self.disegno
                    or any(c.strip() for r in self.tabella for c in r))

    def contenuto(self):
        """Tutto il testo del blocco, per log, ricerche e confronti."""
        return "\n".join([self.etichetta, self.testo, *self.formule, *(c for r in self.tabella for c in r)]).strip()


# ==========================================
# NORMALIZZAZIONE DEI CAMPI
# ==========================================
_RX_FORMULA = re.compile(r"(\$[^$]*\$)")


def _matematica(codice):
    codice = normalizza_corpo(codice).replace("`", "'").replace("//", r"\/\/")
    codice = re.sub(r"#(rosso|blu|verde)\[\$(.*?)\$\]", r"\1(\2)", codice)
    return re.sub(r'#(rosso|blu|verde)\["([^"]*)"\]', r'\1("\2")', codice)


def _prosa(testo):
    testo = re.sub(r"\\?\bquad\b", " ", testo).replace("`", "'")
    # // e /* sarebbero commenti Typst: testo perso.
    testo = testo.replace("/*", "\\/\\*").replace("*/", "\\*\\/").replace("//", "\\/\\/")
    testo = re.sub(r"#(?:set|show|import|include)\b(?:[^()$\n]*\([^()]*\))?", "", testo)  # lo stile non si decide qui
    return re.sub(r'#(rosso|blu|verde)\["([^"]*)"\]', r"#\1[\2]", testo)


def normalizza_testo(testo):
    """Prosa con formule in linea: le correzioni matematiche valgono solo dentro $...$."""
    pezzi = _RX_FORMULA.split(re.sub(r"\s*\n\s*", " ", testo).strip())
    testo = "".join(_matematica(p) if i % 2 else _prosa(p) for i, p in enumerate(pezzi))
    # A inizio riga = - + / e "1." diventerebbero titoli o elenchi.
    return re.sub(r"^(?:([=+/-])(?=\s|=)|(\d+)\.(?=\s))",
                  lambda m: "\\" + m.group(1) if m.group(1) else m.group(2) + r"\.", testo)


def normalizza_formula(formula):
    return _matematica(formula.strip().removeprefix("$").removesuffix("$").strip())


def normalizza_blocco(b):
    return Blocco(tipo=b.tipo, etichetta=normalizza_testo(b.etichetta), testo=normalizza_testo(b.testo),
                  formule=[f for f in map(normalizza_formula, b.formule) if f],
                  tabella=[[normalizza_testo(c) for c in r] for r in b.tabella], disegno=b.disegno)


# ==========================================
# BLOCCHI -> TYPST
# ==========================================
def _campo(testo):
    """Passa il testo come dato e non come codice: un errore resta chiuso nel suo blocco."""
    return f"````` {testo} `````"


def _elenco(voci):
    return "(" + "".join(_campo(v) + ", " for v in voci) + ")"


def rendi_blocco(b, grafici, grezzo=False):
    """Codice Typst di un blocco. grezzo=True: contenuto non interpretato, quando non c'è modo di compilarlo."""
    if grezzo:
        return f"#b-grezzo({_campo(b.contenuto())})"
    et, testo, formule = _campo(b.etichetta), _campo(b.testo), _elenco(b.formule)
    if b.tipo == "tabella" and b.tabella:
        colonne = max(len(r) for r in b.tabella)
        celle = [c for r in b.tabella for c in r + [""] * (colonne - len(r))]
        return f"#b-tabella({colonne}, {_elenco(celle)}, {et}, {testo}, {formule})"
    if b.tipo == "disegno":
        file = f'"{grafici[b.disegno].name}"' if b.disegno in grafici else "none"
        return f"#b-disegno({file}, {et}, {testo}, {formule})"
    tipo = "paragrafo" if b.tipo == "tabella" else b.tipo
    return f"#b-{tipo}({et}, {testo}, {formule})"


# ==========================================
# CONTROLLO DI COMPLETEZZA (zero token)
# ==========================================
def _parole(testo):
    testo = re.sub(r"\\\[.*?\\\]|\$[^$]*\$|\\[A-Za-z]+", " ", testo, flags=re.DOTALL)
    testo = unicodedata.normalize("NFKD", testo.lower())
    return re.findall(r"[a-z]{4,}", "".join(c for c in testo if not unicodedata.combining(c)))


def parole_mancanti(testo_mathpix, blocchi):
    """Parole lette da Mathpix che non compaiono in nessun blocco, nemmeno in forma simile."""
    if not testo_mathpix:
        return []
    # Le parole dentro le formule dei blocchi contano: un commento può essere finito lì.
    presenti = set(_parole(" ".join(b.contenuto() for b in blocchi).replace("$", " ")))
    mancanti = []
    for parola in dict.fromkeys(_parole(testo_mathpix)):
        if parola not in presenti and not difflib.get_close_matches(parola, presenti, 1, 0.75):
            mancanti.append(parola)
    return mancanti
