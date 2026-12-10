"""Contenuto di una pagina come lista di blocchi logici, e sua traduzione in Typst.

Gemini capisce COSA c'è scritto e restituisce i blocchi; COME si impagina lo decide solo il
template in typst_utils.py, uguale per ogni pagina. Nessuna dipendenza da API o .env.
"""

import difflib
import re
import unicodedata
from typing import Literal

from pydantic import BaseModel, PrivateAttr

from correzioni_typst import GRECHE, normalizza_corpo

Tipo = Literal["titolo", "sottotitolo", "paragrafo", "punto", "formula", "definizione", "risultato",
               "nota", "tabella", "disegno"]


class NotaFormula(BaseModel):
    """Scritta che commenta un pezzo di una formula del blocco: il pezzo è quello dentro `annota(numero, pezzo)`."""
    numero: int
    testo: str                 # con formule in linea tra $...$
    segno: Literal["sottolineatura", "graffa", "riquadro", "cerchio", "freccia"]
    colore: Literal["nero", "rosso", "blu", "verde"]
    lato: Literal["sotto", "sopra"]


class Blocco(BaseModel):
    tipo: Tipo
    etichetta: str             # titolo: fonte; punto: numero; nota: a cosa si riferisce; definizione/risultato: nome
    testo: str                 # testo, con formule in linea tra $...$
    formule: list[str]         # formule in evidenza, una per voce, senza $
    note_formula: list[NotaFormula]
    cornice: Literal["nessuna", "giallo", "arancione", "blu", "rosso", "verde", "nero"]  # solo tipo "risultato"
    tabella: list[list[str]]   # solo tipo "tabella": righe di celle
    disegno: int               # solo tipo "disegno": numero del disegno, altrimenti 0
    accanto_a: int             # numero del disegno che negli appunti sta di fianco a questo blocco, altrimenti 0
    a_destra: bool             # negli appunti sta a destra del blocco precedente, alla stessa altezza
    # Deciso dal programma, non da Gemini (fuori dallo schema): dove sta il testo di un risultato rispetto alla cornice
    # secondo le posizioni delle righe di Mathpix ("sopra", "sotto", "lato"); "" = lo decide il template.
    _posto_testo: str = PrivateAttr(default="")

    def vuoto(self):
        return not (self.testo.strip() or any(f.strip() for f in self.formule) or self.disegno
                    or any(n.testo.strip() for n in self.note_formula)
                    or any(c.strip() for r in self.tabella for c in r))

    def contenuto(self):
        """Tutto il testo del blocco, per log, ricerche e confronti."""
        return "\n".join([self.etichetta, self.testo, *self.formule, *(n.testo for n in self.note_formula),
                          *(c for r in self.tabella for c in r)]).strip()


# ==========================================
# NORMALIZZAZIONE DEI CAMPI
# ==========================================
_RX_FORMULA = re.compile(r"(\$[^$]*\$)")


_FRECCE = {"<-->": "⟷", "<==>": "⟺", "<->": "↔", "<=>": "⇔", "-->": "⟶", "==>": "⟹", "->": "→", "=>": "⇒",
           "<--": "⟵", "<-": "←"}
_RX_FRECCE = re.compile("|".join(map(re.escape, _FRECCE)))
# In Typst `Delta_F(x)` mette anche (x) nel pedice: uno spazio prima della parentesi la riporta sulla riga.
# Vale per le lettere singole e greche, che non sono funzioni; `e^f(x)` resta com'è: lì (x) è davvero nell'esponente.
_RX_ARGOMENTO = re.compile(
    r"(_(?:[A-Za-z]|GRECA)|(?<!(?<![A-Za-z])e)\^(?:[A-Za-z]|GRECA))(?=\()".replace(
        "GRECA", "(?:" + "|".join(sorted([*GRECHE, "phi", "epsilon", "ell"], key=len, reverse=True)) + r")(?:\.alt)?"))
_RX_STRINGA = re.compile(r'("[^"]*")')


# Comandi LaTeX scritti da Gemini con la barra (\rosso, \beta, \frac, \tau, \nabla): nel JSON \r \b \f \t \n sono
# caratteri di controllo, e la prima lettera del nome sparisce (es. "\rosso(" arriva come ritorno-carrello + "osso(").
# \r \b \f non compaiono mai in testo vero: si ripristina sempre la lettera. Tab e a capo invece sono legittimi (una
# formula su più righe), quindi solo davanti a nomi noti.
_RX_ESCAPE_JSON = re.compile(r"\r(?=[A-Za-z])|\x08(?=[A-Za-z])|\x0c(?=[A-Za-z])"
                             r"|\t(?=(?:au|heta|imes|ilde|riangle)\b)|\n(?=(?:abla|eq|otin|eg)\b)")
_LETTERA_ESCAPE = {"\r": "r", "\x08": "b", "\x0c": "f", "\t": "t", "\n": "n"}


# Emoji al posto dei simboli scritti a mano: il fulmine della contraddizione è ↯, non ⚡ (che esce come emoji colorata).
_SIMBOLI = {"⚡": "↯", "🗲": "↯", "️": ""}
_RX_SIMBOLI = re.compile("|".join(_SIMBOLI))


def _escape_json(t):
    t = _RX_ESCAPE_JSON.sub(lambda m: _LETTERA_ESCAPE[m.group(0)], t)
    return _RX_SIMBOLI.sub(lambda m: _SIMBOLI[m.group(0)], t)


def _frecce_lunghe(t):
    """`--->` e `===>` sono una freccia sola: in Typst diventerebbero un segno meno (o =) seguito dalla freccia."""
    t = re.sub(r"-{3,}>", "-->", t)
    t = re.sub(r"={3,}>", "==>", t)
    return re.sub(r"<-{3,}", "<--", t)


# Sigle in maiuscolo dentro una formula (SO(1,3), SU(2), LIE, QED): in Typst più lettere attaccate sono un nome di
# variabile, che non esiste. Tra virgolette restano dritte, come vanno scritte. Le doppie (RR, NN, ZZ...) sono i
# simboli a doppio tratto di Typst e restano come sono.
_RX_SIGLA = re.compile(r"(?<![A-Za-z0-9.#\"])([A-Z]{2,})(?![\w.\"])")


def _testo_in_formula(codice):
    """Posizioni di testo dentro la formula: stringhe e contenuti `#blu[...]`, dove le parole sono già testo."""
    dentro, stringa, livelli = [False] * len(codice), False, []
    for i, c in enumerate(codice):
        if c == '"' and (i == 0 or codice[i - 1] != "\\"):
            stringa = not stringa
        elif not stringa and c == "[":
            m = re.search(r"#\w+$", codice[:i])
            livelli.append(bool(m) or (livelli[-1] if livelli else False))
        elif not stringa and c == "]" and livelli:
            livelli.pop()
        dentro[i] = stringa or c == '"' or bool(livelli and livelli[-1])
    return dentro


def _sigle(codice):
    dentro = _testo_in_formula(codice)

    def sigla(m):
        s = m.group(1)
        if dentro[m.start()] or (len(s) == 2 and s[0] == s[1]):
            return s
        return f'"{s}"'
    return _RX_SIGLA.sub(sigla, codice)


def _matematica(codice):
    codice = _frecce_lunghe(codice)
    pezzi = _RX_STRINGA.split(codice)  # le parole tra virgolette non si toccano
    codice = _sigle("".join(p if i % 2 else _RX_ARGOMENTO.sub(r"\1 ", p) for i, p in enumerate(pezzi)))
    codice = normalizza_corpo(codice).replace("`", "'").replace("//", r"\/\/")
    codice = re.sub(r"#(rosso|blu|verde|nero)\[\$(.*?)\$\]", r"\1(\2)", codice)
    # `#blu(Delta)` dentro una formula leggerebbe l'argomento come codice (Delta sconosciuto): senza # resta matematica.
    codice = re.sub(r"#(rosso|blu|verde|nero)\(", r"\1(", codice)
    codice = re.sub(r'#(rosso|blu|verde|nero)\["([^"]*)"\]', r'\1("\2")', codice)
    return _parentesi_matrice(codice)


# Parentesi quadre scritte a parte attorno a una matrice: `\[ mat(...) \]` o `blu(\[) mat(...) blu(\])`. Typst
# disegnerebbe due coppie di parentesi (quelle tonde della matrice e quadre basse): sono il delimitatore della matrice.
_RX_QUADRA_APERTA = re.compile(r"(?:(?<![\w.])(?:rosso|blu|verde|nero)\(\s*\\\[\s*\)|\\\[)\s*(?=mat\()")
_RX_QUADRA_CHIUSA = re.compile(r"\s*(?:(?<![\w.])(?:rosso|blu|verde|nero)\(\s*\\\]\s*\)|\\\])")


def _parentesi_matrice(codice):
    for m in reversed(list(_RX_QUADRA_APERTA.finditer(codice))):
        aperta = m.end() + len("mat")
        chiusa = _chiusura(codice, aperta)
        fine = _RX_QUADRA_CHIUSA.match(codice, chiusa + 1) if chiusa < len(codice) else None
        argomenti = codice[aperta + 1:chiusa]
        if not fine or "delim:" in argomenti:
            continue
        codice = codice[:m.start()] + f'mat(delim: "[", {argomenti.strip()})' + codice[fine.end():]
    # `(mat(...))`: le parentesi tonde sono già quelle della matrice, altrimenti ne escono due coppie.
    for m in reversed(list(re.finditer(r"(?<![\w.])\(\s*mat\(", codice))):
        aperta = m.end() - 1
        chiusa = _chiusura(codice, aperta)
        fuori = _chiusura(codice, m.start())
        if chiusa < len(codice) and fuori < len(codice) and not codice[chiusa + 1:fuori].strip() \
                and "delim:" not in codice[aperta:chiusa]:
            codice = codice[:m.start()] + codice[m.end() - len("mat("):chiusa + 1] + codice[fuori + 1:]
    return codice


def _prosa(testo):
    testo = re.sub(r"\\?\bquad\b", " ", testo).replace("`", "'")
    # // e /* sarebbero commenti Typst: testo perso.
    testo = testo.replace("/*", "\\/\\*").replace("*/", "\\*\\/").replace("//", "\\/\\/")
    testo = re.sub(r"#(?:set|show|import|include)\b(?:[^()$\n]*\([^()]*\))?", "", testo)  # lo stile non si decide qui
    testo = _RX_FRECCE.sub(lambda m: _FRECCE[m.group(0)], _frecce_lunghe(testo))
    return re.sub(r'#(rosso|blu|verde|nero)\["([^"]*)"\]', r"#\1[\2]", testo)


# `#rosso[$*_"LIE"]$`: il $ che chiude la formula finito dopo la parentesi del colore.
_RX_DOLLARO_FUORI = re.compile(r"#(rosso|blu|verde|nero)\[\$([^$\]]*)\]\$")


def normalizza_testo(testo):
    """Prosa con formule in linea: le correzioni matematiche valgono solo dentro $...$."""
    testo = _RX_DOLLARO_FUORI.sub(r"#\1[$\2$]", _escape_json(testo))
    pezzi = _RX_FORMULA.split(re.sub(r"\s*\n\s*", " ", testo).strip())
    testo = "".join(_matematica(p) if i % 2 else _prosa(p) for i, p in enumerate(pezzi))
    # A inizio riga = - + / e "1." diventerebbero titoli o elenchi.
    return re.sub(r"^(?:([=+/-])(?=\s|=)|(\d+)\.(?=\s))",
                  lambda m: "\\" + m.group(1) if m.group(1) else m.group(2) + r"\.", testo)


def _a_capo(codice):
    """Gli a capo del testo che non stanno dentro parentesi sono righe della formula: in Typst serve ` \\ `."""
    righe, livello, inizio = [], 0, 0
    for i, c in _scorri(codice):
        if c in "([{":
            livello += 1
        elif c in ")]}":
            livello -= 1
        elif c == "\n" and livello <= 0:
            righe.append(codice[inizio:i])
            inizio = i + 1
    righe = [r.strip() for r in righe + [codice[inizio:]]]
    unite = righe[:1]
    for r in righe[1:]:
        if not r:
            continue
        unite.append(r) if unite[-1].endswith("\\") or not unite[-1] else unite.append("\\ " + r)
    return " ".join(unite)


def normalizza_formula(formula):
    return _matematica(_a_capo(_escape_json(formula).strip().removeprefix("$").removesuffix("$").strip()))


# Un pallino davanti a una formula sola, centrata, resterebbe isolato a sinistra: il blocco diventa una formula.
# Il pallino resta se nella riga c'è anche del testo, o se è un numero ("1)", "a.").
PALLINI = ("", "•", "·", "∙", "◦", "▪", "-", "–", "—", "*")


def normalizza_blocco(b):
    note = [n.model_copy(update={"testo": normalizza_testo(n.testo)}) for n in b.note_formula]
    if b.tipo == "punto" and b.etichetta.strip() in PALLINI and not b.testo.strip() and b.formule:
        b = b.model_copy(update={"tipo": "formula", "etichetta": ""})
    return Blocco(tipo=b.tipo, etichetta=normalizza_testo(b.etichetta), testo=normalizza_testo(b.testo),
                  note_formula=[n for n in note if n.testo or n.segno != "freccia"], cornice=b.cornice,
                  formule=[f for f in map(normalizza_formula, b.formule) if f],
                  tabella=[[normalizza_testo(c) for c in r] for r in b.tabella], disegno=b.disegno,
                  accanto_a=0 if b.tipo == "disegno" else b.accanto_a,
                  a_destra=b.a_destra and b.tipo in AFFIANCABILI)


# ==========================================
# BLOCCHI -> TYPST
# ==========================================
def _campo(testo):
    """Passa il testo come dato e non come codice: un errore resta chiuso nel suo blocco."""
    return f"````` {testo} `````"


def _elenco(voci):
    return "(" + "".join(_campo(v) + ", " for v in voci) + ")"


_RX_ANNOTA = re.compile(r"(?<![\w.])#?annota\(\s*#?(\d+)\s*,")


def _scorri(codice, inizio=0):
    """(posizione, carattere) fuori da stringhe ed escape; l'a capo di Typst viene restituito come 'a capo'."""
    stringa, i = False, inizio
    while i < len(codice):
        c = codice[i]
        if c == "\\":
            if not stringa and codice[i + 1:i + 2] in ("", " ", "\n"):
                yield i, "a capo"
            i += 1
        elif c == '"':
            stringa = not stringa
        elif not stringa:
            yield i, c
        i += 1


def _chiusura(codice, inizio):
    """Posizione della parentesi che chiude quella aperta in `inizio`."""
    livello = 0
    for i, c in _scorri(codice, inizio):
        livello += (c in "([{") - (c in ")]}") if len(c) == 1 else 0
        if livello == 0 and c == ")":
            return i
    return len(codice)


def _righe(codice):
    """Le righe di una formula, divise dagli a capo che non stanno dentro parentesi."""
    righe, livello, inizio = [], 0, 0
    for i, c in _scorri(codice):
        if c == "a capo" and livello <= 0:
            righe.append(codice[inizio:i].strip())
            inizio = i + 1
        elif c in ("(", ")"):
            livello += 1 if c == "(" else -1
    righe.append(codice[inizio:].strip())
    return [r for r in righe if r]


def _separatori(codice, inizio, fine, separatore):
    """Quanti separatori di argomenti (fuori da parentesi interne) ci sono tra due posizioni."""
    livello = quanti = 0
    for i, c in _scorri(codice, inizio):
        if i >= fine:
            break
        livello += (c == "(") - (c == ")")
        quanti += c == separatore and livello == 0
    return quanti


def _lato(riga, pos, proposto):
    """Lato da cui esce il connettore senza attraversare la frazione o le altre righe di un sistema."""
    for i, c in _scorri(riga):
        if c != "(" or i >= pos or _chiusura(riga, i) < pos:
            continue
        pila = re.search(r"(?<![\w.])(cases|mat|vec)$", riga[:i])
        if pila:  # dalla prima riga si esce da sopra, dalle altre da sotto
            separatore = ";" if pila.group(1) == "mat" else ","
            return "sotto" if _separatori(riga, i + 1, pos, separatore) else "sopra"
        if re.search(r"(?<![\w.])frac$", riga[:i]):
            return "sotto" if _separatori(riga, i + 1, pos, ",") else "sopra"
        if riga[_chiusura(riga, i) + 1:].lstrip().startswith("/"):
            return "sopra"
        if re.search(r"/\s*$", riga[:i]):
            return "sotto"
    if riga[_chiusura(riga, riga.index("(", pos)) + 1:].lstrip().startswith("/"):
        return "sopra"
    return "sotto" if re.search(r"/\s*$", riga[:pos]) else proposto


_RELAZIONI = sorted(["<==>", "==>", "-->", "<=>", "=>", "->", "<-", ":=", "!=", "<=", ">=", "==", "=", "<", ">"], key=len, reverse=True)
_RX_RELAZIONE_NOME = re.compile(r"(?:approx|equiv|prop|tilde\.op|eq\.def|arrow\.r(?:\.double)?(?:\.long)?|arrow\.l(?:\.long)?)(?![\w.])")
_DOPO_OPERATORE = tuple("=<>&(,[{^_+-/:") + ("approx", "equiv", "plus.minus", "minus.plus")


def _relazione(riga, i):
    """Lunghezza della relazione che comincia in `i` (0 se non ce n'è una)."""
    if re.search(r"[\w.]$", riga[:i]) and riga[i].isalpha():
        return 0
    m = _RX_RELAZIONE_NOME.match(riga, i) if riga[i].isalpha() else None
    return len(m.group(0)) if m else next((len(r) for r in _RELAZIONI if riga.startswith(r, i)), 0)


def _pezzi(riga):
    """Una riga divisa dove può andare a capo: prima di una relazione ("rel") o di un + e − ("op") non dentro parentesi."""
    tagli, livello, salta = [], 0, -1
    for i, c in _scorri(riga):
        if i < salta:
            continue
        if c in "([{":
            livello += 1
        elif c in ")]}":
            livello -= 1
        if livello or len(c) > 1:
            continue
        prima = riga[:i].rstrip()
        if c == "&":
            m = re.match(r"&\s*(?:quad\s*)*", riga[i:])
            dopo = i + m.end()
            tagli.append((i, "rel"))
            salta = dopo + (_relazione(riga, dopo) if dopo < len(riga) else 0)
        elif n := _relazione(riga, i):
            tagli.append((i, "rel"))
            salta = i + n
        elif (c in "+-" or riga.startswith(("plus.minus", "minus.plus"), i)) and prima \
                and not prima.endswith(_DOPO_OPERATORE) and not re.search(r"(?<![\w.])(?:approx|equiv|prop)$", prima):
            tagli.append((i, "op"))
    if livello:
        return [("inizio", riga)]  # parentesi sbilanciate: meglio non toccarla
    tagli = [(0, "inizio")] + [(i, k) for i, k in tagli if i > 0]
    fini = [i for i, _ in tagli[1:]] + [len(riga)]
    return [(k, riga[i:f].strip()) for (i, k), f in zip(tagli, fini) if riga[i:f].strip()]


def _formula(codice, note, usate):
    """Le righe della formula divise nei pezzi dove si può andare a capo, con le note dei pezzi marcati da annota(n, ...)."""
    righe, voci = _righe(codice), []
    for k, riga in enumerate(righe):
        pezzi, fine = [], 0
        for m in _RX_ANNOTA.finditer(riga):
            n = int(m.group(1))
            pezzi.append(riga[fine:m.start()])
            if n not in note or n in usate:  # marcatore senza nota: resta solo il contenuto
                pezzi.append("senza(")
            else:
                usate.add(n)
                pezzi.append(f"annota(#{n},")
                nota = note[n]
                voci.append(f'(n: {n}, lato: "{_lato(riga, m.start(), nota.lato)}", segno: "{nota.segno}", '
                            f'colore: "{nota.colore}", testo: {_campo(_in_riga(nota.testo))}), ')
            fine = m.end()
        righe[k] = "".join(pezzi) + riga[fine:]
    elenco = "".join("(" + "".join(f'("{tipo}", {_campo(p)}), ' for tipo, p in _pezzi(r)) + "), " for r in righe)
    return f"(righe: ({elenco}), note: ({''.join(voci)}))"


def _in_riga(testo):
    """Le formule in evidenza `$ ... $` di una nota restano sulla riga del testo, a grandezza piena."""
    def in_linea(m):
        formula = m.group(0)[1:-1]
        if not (formula[:1].isspace() and formula[-1:].isspace()) or "&" in formula or "\\ " in formula:
            return m.group(0)
        return f"$evidenza({formula.strip()})$"
    return re.sub(r"\$[^$]+\$", in_linea, testo)


def note_scollegate(b):
    """Numeri delle note del blocco che nessuna formula richiama."""
    richiamate = {int(n) for f in b.formule for n in _RX_ANNOTA.findall(f)}
    return [n.numero for n in b.note_formula if n.numero not in richiamate]


def _nota_sciolta(n):
    testo = n.testo if n.colore == "nero" else f"#{n.colore}[{n.testo}]"
    return f"#b-nota({_campo('')}, {_campo(testo)}, ())"


def togli_doppioni(blocchi):
    """Via i blocchi il cui testo è già altrove: note collegate a una formula, nomi accanto al proprio risultato."""
    nudo = lambda t: re.sub(r"#(?:rosso|blu|verde|nero)\b|[\W_]", "", t).lower()
    collegate = {nudo(n.testo) for b in blocchi for n in b.note_formula if n.numero not in note_scollegate(b)}
    restano = []
    for i, b in enumerate(blocchi):
        nomi = {nudo(v.etichetta) for v in blocchi[max(0, i - 1):i + 2] if v is not b and v.tipo == "risultato"}
        solo_testo = not (b.formule or b.note_formula or b.disegno or b.tabella)
        tutto = nudo(b.testo + "".join(b.formule))
        if tutto and ((b.tipo == "nota" and not b.note_formula and tutto in collegate)
                or (solo_testo and b.tipo in ("titolo", "sottotitolo", "paragrafo", "nota") and not b.etichetta and nudo(b.testo) in nomi)):
            continue
        # Lo stesso contenuto scritto due volte di seguito (es. una volta con la freccia davanti e una senza): resta
        # una volta sola, nella versione più completa, al posto della prima.
        intero = nudo(b.etichetta + b.testo + "".join(b.formule))
        uguale = next((j for j in range(len(restano) - 1, max(-1, len(restano) - 3), -1)
                       if b.tipo != "disegno" and len(intero) >= MIN_DOPPIONE
                       and nudo(restano[j].etichetta + restano[j].testo + "".join(restano[j].formule)) == intero), None)
        if uguale is not None:
            prima = restano[uguale]
            if len(b.contenuto()) > len(prima.contenuto()):
                restano[uguale] = b.model_copy(update={"a_destra": prima.a_destra, "accanto_a": prima.accanto_a})
            continue
        # Formule ripetute in un blocco a sé subito dopo il testo che le introduce: restano una volta sola. Si tiene il
        # blocco con le sole formule, che può avere a destra il suo commento; il testo prima resta senza.
        prima = restano[-1] if restano else None
        if prima and b.formule and not (b.testo.strip() or b.etichetta.strip() or b.note_formula) \
                and len(nudo("".join(b.formule))) >= MIN_DOPPIONE \
                and {nudo(f) for f in b.formule} <= {nudo(f) for f in prima.formule}:
            if prima.testo.strip() and not prima.note_formula:
                restano[-1] = prima.model_copy(update={"formule": [f for f in prima.formule
                                                                    if nudo(f) not in {nudo(g) for g in b.formule}]})
            else:
                continue
        restano.append(b)
    return restano


MIN_DOPPIONE = 20  # lettere sotto le quali due blocchi uguali possono essere voluti (es. "= 0" ripetuto)


def rendi_blocco(b, grafici, grezzo=False):
    """Codice Typst di un blocco. grezzo=True: contenuto non interpretato, quando non c'è modo di compilarlo."""
    if grezzo:
        return f"#b-grezzo({_campo(b.contenuto())})"
    note, usate = {n.numero: n for n in reversed(b.note_formula)}, set()
    formule = "(" + "".join(_formula(f, note, usate) + ", " for f in b.formule) + ")"
    # Note senza un pezzo di formula a cui agganciarsi: si perde il collegamento, mai il testo.
    sciolte = [_nota_sciolta(n) for n in b.note_formula if n.testo and (n.numero not in usate or note[n.numero] is not n)]
    testo = _RX_ANNOTA.sub("senza(", b.testo)
    return "\n\n".join([_comando(b, _campo(b.etichetta), _campo(testo), formule, grafici), *sciolte])


MAX_LARGHEZZA_AFFIANCO = 0.6  # un disegno più largo (in frazione della pagina) non può avere testo di fianco
MAX_RISULTATI_AFFIANCATI = 3  # risultati consecutivi che possono stare sulla stessa riga
# Blocchi che possono stare a destra di un altro (a_destra): il template li mette sulla stessa riga se ci stanno.
AFFIANCABILI = ("paragrafo", "punto", "formula", "risultato", "nota", "definizione")
MAX_FILA = 4


def _argomenti(codice, comando):
    """Argomenti di una chiamata `#comando(...)` scritta da rendi_blocco ('' se il codice è altro, es. un blocco grezzo
    o seguito da note sciolte)."""
    testa = f"#{comando}("
    if not (codice.startswith(testa) and codice.endswith(")")) or "\n\n#" in codice:
        return ""
    return codice[len(testa):-1]


def _separa_per_fila(blocchi):
    """Un testo seguito da formule, con un blocco a destra: negli appunti quel blocco sta accanto all'ultima formula
    (la nota di lato a un sistema, il riquadro dopo la graffa), non accanto al testo che le introduce. Il testo e le
    formule prima restano a tutta pagina; l'ultima formula, con le sue note, va in fila con il blocco di destra."""
    nuovi = []
    for i, b in enumerate(blocchi):
        dopo = blocchi[i + 1] if i + 1 < len(blocchi) else None
        if not (dopo and dopo.a_destra and dopo.tipo in AFFIANCABILI and b.tipo in ("paragrafo", "punto")
                and b.testo.strip() and b.formule and not b.accanto_a):
            nuovi.append(b)
            continue
        ultima = b.formule[-1]
        sue = {int(m.group(1)) for m in _RX_ANNOTA.finditer(ultima)}
        nuovi.append(b.model_copy(update={"formule": b.formule[:-1],
                                          "note_formula": [n for n in b.note_formula if n.numero not in sue]}))
        nuovi.append(b.model_copy(update={"tipo": "formula", "etichetta": "", "testo": "", "formule": [ultima],
                                          "note_formula": [n for n in b.note_formula if n.numero in sue],
                                          "a_destra": False}))
    return nuovi


def rendi_blocchi(blocchi, riquadri, rendi):
    """Codice di tutti i blocchi. I disegni laterali vengono messi di fianco ai blocchi che li richiamano.

    riquadri: {numero: (centro x, larghezza)} in frazione della pagina; rendi: blocco -> codice Typst.
    """
    blocchi = _separa_per_fila(blocchi)
    disegni = {b.disegno: b for b in blocchi if b.tipo == "disegno"}
    ammessi ={n for n in disegni if n in riquadri and riquadri[n][1] <= MAX_LARGHEZZA_AFFIANCO}
    legame = [b.accanto_a if b.accanto_a in ammessi else 0 for b in blocchi]
    affiancati = set(legame) - {0}
    resto = [(b, n) for b, n in zip(blocchi, legame) if not (b.tipo == "disegno" and b.disegno in affiancati)]
    parti, fatti, i = [], set(), 0
    while i < len(resto):
        b, n = resto[i]
        if not n or n in fatti:
            # Blocchi scritti uno a destra dell'altro: sulla stessa riga, se ci stanno.
            fila = [b] if b.tipo in AFFIANCABILI else []
            while fila and i + len(fila) < len(resto) and len(fila) < MAX_FILA:
                x, m = resto[i + len(fila)]
                if not (x.a_destra and x.tipo in AFFIANCABILI and (not m or m in fatti)):
                    break
                fila.append(x)
            argomenti = [(x.tipo, _argomenti(rendi(x), "b-" + x.tipo)) for x in fila]
            if len(fila) > 1 and all(a for _, a in argomenti):
                parti.append("#b-fila(" + ", ".join(f'("{t}", ({a},))' for t, a in argomenti) + ")")
                i += len(fila)
                continue
            # Risultati consecutivi: il template li mette sulla stessa riga se ci stanno.
            fila = []
            while i + len(fila) < len(resto) and len(fila) < MAX_RISULTATI_AFFIANCATI:
                x, m = resto[i + len(fila)]
                argomenti = _argomenti(rendi(x), "b-risultato") if x.tipo == "risultato" and (not m or m in fatti) else ""
                if not argomenti:
                    break
                fila.append(argomenti)
            if len(fila) > 1:
                parti.append("#b-risultati(" + ", ".join(f"({a})" for a in fila) + ")")
                i += len(fila)
                continue
            parti.append(rendi(b))
            i += 1
            continue
        # Il gruppo arriva all'ultimo blocco legato, compresi quelli in mezzo senza legame, ma senza scavalcare
        # altri disegni o blocchi di altri gruppi.
        fine = j = i
        while j < len(resto) and resto[j][1] in (0, n) and resto[j][0].tipo != "disegno":
            fine = j if resto[j][1] == n else fine
            j += 1
        centro, larghezza = riquadri[n]
        testo = "\n\n".join(rendi(x) for x, _ in resto[i:fine + 1])
        disegno = rendi(disegni[n])
        argomenti = _argomenti(disegno, "b-disegno")  # passati come dati: il template sceglie la misura del disegno
        disegno = f"({argomenti})" if argomenti else f"[\n{disegno}\n]"
        parti.append(f'#b-affianca("{"sinistra" if centro < 0.5 else "destra"}", {min(0.45, max(0.2, larghezza * 1.1)):.3f}, '
                     f"{disegno}, [\n{testo}\n])")
        fatti.add(n)
        i = fine + 1
    return "\n\n".join(parti)


def _comando(b, et, testo, formule, grafici):
    if b.tipo == "tabella" and b.tabella:
        colonne = max(len(r) for r in b.tabella)
        celle = [c for r in b.tabella for c in r + [""] * (colonne - len(r))]
        return f"#b-tabella({colonne}, {_elenco(celle)}, {et}, {testo}, {formule})"
    if b.tipo == "disegno":
        file = f'"{grafici[b.disegno].name}"' if b.disegno in grafici else "none"
        return f"#b-disegno({file}, {et}, {testo}, {formule})"
    if b.tipo == "risultato":
        colore = "nero" if b.cornice == "nessuna" else b.cornice
        return f'#b-risultato({et}, {testo}, {formule}, "{colore}{"/" + b._posto_testo if b._posto_testo else ""}")'
    if b.tipo == "titolo":
        return f'#b-titolo({et}, {testo}, {formule}, breve: "{titolo_breve(b.testo)}")'
    tipo = "paragrafo" if b.tipo == "tabella" else b.tipo
    return f"#b-{tipo}({et}, {testo}, {formule})"


MAX_TITOLO_BREVE = 40
# Parole corte che non sono sigle (in un titolo tutto maiuscolo vanno in minuscolo).
_PAROLINE = set("A AD AL ALL CON DA DAI DAL DEI DEL DI E ED GLI I IL IN LA LE LO NEI NEL PER SU SUI SUL TRA UN UNO "
                "AND AS AT BY FOR OF ON OR THE TO".split())


def titolo_breve(titolo):
    """Titolo di un capitolo per l'intestazione: senza formule né comandi, in minuscolo con l'iniziale maiuscola
    (le sigle restano maiuscole), al massimo MAX_TITOLO_BREVE caratteri. Es. "RELATIVISTIC MQ" -> "Relativistic MQ"."""
    t = re.sub(r"#\w+\[([^\]]*)\]", r"\1", titolo)               # #rosso[x] -> x
    t = re.sub(r"\$([^$]*)\$", r"\1", t)
    t = " ".join(re.sub(r'[\\"#\[\]{}`]', "", t).split())
    if t.isupper():
        def parola(i, p):
            lettere = re.sub(r"[^A-Za-zÀ-ÿ]", "", p)
            if p.startswith("(") or (lettere and len(lettere) <= 3 and lettere not in _PAROLINE):
                return p                                         # sigle: E.M., MQ, QED, (CCR)
            return p.capitalize() if i == 0 else p.lower()
        t = " ".join(parola(i, p) for i, p in enumerate(t.split()))
    return t if len(t) <= MAX_TITOLO_BREVE else t[:MAX_TITOLO_BREVE - 1].rstrip() + "…"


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
