"""Correzioni deterministiche del codice Typst generato (zero token, sempre applicate).

Due fonti:
  - correzioni scritte a mano (_SOSTITUZIONI, qui sotto)
  - correzioni apprese dal trainer (correzioni_apprese.json), ammesse solo dopo la
    verifica automatica con Typst (`verifica_correzione`)

Ogni correzione qui è una regola in meno da mettere nel prompt: trainer_memoria.py
legge `descrivi_correzioni()` per non duplicarle in regole_apprese.json.
"""

import json
import re
import tempfile
from datetime import datetime
from pathlib import Path

from PIL import Image

from typst_utils import INTESTAZIONE, compila, riga_errore

FILE_CORREZIONI_APPRESE = Path(__file__).resolve().parent / "correzioni_apprese.json"
MAX_LUNGHEZZA_PATTERN = 300  # pattern lunghi = rischio di regex lente o troppo specifiche

GRECHE = (
    "alpha beta gamma delta zeta eta theta iota kappa lambda mu nu xi pi rho sigma tau "
    "upsilon chi psi omega Gamma Delta Theta Lambda Xi Pi Sigma Upsilon Phi Psi Omega"
).split()

# LaTeX rimasto nel codice Typst -> equivalente Typst. In Typst `\nome` non è mai
# un comando valido, quindi queste sostituzioni sono sicure.
_LATEX_A_TYPST = {
    "pm": "plus.minus", "mp": "minus.plus",
    "partial": "partial", "nabla": "nabla", "infty": "infinity",
    "hbar": "planck", "star": "star",
    "cdot": "dot", "times": "times",
    "to": "arrow.r", "rightarrow": "arrow.r", "leftarrow": "arrow.l",
    "longrightarrow": "arrow.r.long", "longleftarrow": "arrow.l.long", "Rightarrow": "=>",
    "otimes": "times.o", "oplus": "plus.o", "ominus": "minus.o", "odot": "dot.o",
    "bigotimes": "times.o.big", "bigoplus": "plus.o.big", "ltimes": "times.l", "rtimes": "times.r",
    "Longrightarrow": "arrow.r.double.long", "implies": "arrow.r.double.long",
    "leftrightarrow": "<->", "Leftrightarrow": "<=>", "iff": "<==>",
    "leq": "<=", "le": "<=", "geq": ">=", "ge": ">=", "neq": "!=", "ne": "!=",
    "approx": "approx", "propto": "prop", "gtrless": "gt.lt",
    "sum": "sum", "prod": "product",
    "int": "integral", "iint": "integral.double", "oint": "integral.cont",
    "forall": "forall", "exists": "exists", "in": "in", "notin": "in.not",
    "cup": "union", "cap": "sect", "subset": "subset", "emptyset": "emptyset",
    "ldots": "dots", "dots": "dots", "cdots": "dots.c",
    "quad": "#h(1em)", "qquad": "#h(2em)",
    "langle": "⟨", "rangle": "⟩",
    "epsilon": "epsilon.alt", "varepsilon": "epsilon",
    "phi": "phi.alt", "varphi": "phi", "vartheta": "theta.alt",
    **{g: g for g in GRECHE},
}

# Nomi che Typst non conosce e che Gemini scrive per abitudine LaTeX, anche senza `\`.
_NOMI_LATEX = {
    "diff": "partial", "oint": "integral.cont", "varepsilon": "epsilon", "varphi": "phi", "vartheta": "theta.alt",
    "circ": "compose", "gtrless": "gt.lt", "leq": "lt.eq", "geq": "gt.eq", "lteq": "lt.eq", "gteq": "gt.eq",
    "neq": "eq.not",
    "longrightarrow": "arrow.r.long", "longleftarrow": "arrow.l.long", "rightarrow": "arrow.r", "leftarrow": "arrow.l",
    "Rightarrow": "arrow.r.double", "Longrightarrow": "arrow.r.double.long", "Leftrightarrow": "arrow.l.r.double",
    "otimes": "times.o", "oplus": "plus.o", "ominus": "minus.o", "odot": "dot.o", "bigotimes": "times.o.big",
    "bigoplus": "plus.o.big", "ltimes": "times.l", "rtimes": "times.r",
}

# Da Typst 0.14 il modificatore `.circle` dei simboli cerchiati si chiama `.o` (⊗ times.o, ⊕ plus.o, ⊙ dot.o);
# "direct.plus" / "direct.sum" (somma diretta) e "tensor.product" non esistono.
_RX_CERCHIATI = re.compile(r"(?<![\w.])(plus|minus|times|dot|div|slash|eq|ast)\.circle(?![\w])")
_NOMI_CERCHIATI = {"direct.plus": "plus.o", "direct.sum": "plus.o", "direct.times": "times.o",
                   "direct.product": "times.o", "tensor.product": "times.o"}

# (pattern, sostituzione, descrizione leggibile per il trainer)
_SOSTITUZIONI = [
    # (?![A-Za-z]) e non \b: deve convertire anche \partial_t, \omega_k, \alpha1...
    (re.compile(r"\\(" + "|".join(sorted(_LATEX_A_TYPST, key=len, reverse=True)) + r")(?![A-Za-z])"),
     lambda m: _LATEX_A_TYPST[m.group(1)],
     "comandi LaTeX rimasti (\\pm, \\hbar, \\partial, \\oint, \\star, \\quad, \\gtrless, frecce, lettere greche...) "
     "-> equivalenti Typst"),
    (re.compile(r"\bplanck\.reduce\b"), "planck", "planck.reduce -> planck"),
    (re.compile(r"(?<![\w.])hbar\b"), "planck", "hbar -> planck"),
    # Nomi LaTeX scritti senza `\`: in Typst non esistono. Il confine destro non è \b, che non scatta davanti
    # a `_`: `diff_mu` e `oint_(C)` devono essere corretti.
    (re.compile(r"(?<![\w.])(" + "|".join(_NOMI_LATEX) + r")(?![A-Za-z0-9.])"), lambda m: _NOMI_LATEX[m.group(1)],
     "nomi LaTeX senza \\ (diff, oint, varepsilon, varphi, circ, leq, geq, neq, gtrless...) -> equivalenti Typst"),
    (_RX_CERCHIATI, r"\1.o", "simboli cerchiati: times.circle, plus.circle... -> times.o, plus.o..."),
    (re.compile(r"(?<![\w.\"])(" + "|".join(map(re.escape, sorted(_NOMI_CERCHIATI, key=len, reverse=True)))
                + r")(?![\w.])"), lambda m: _NOMI_CERCHIATI[m.group(1)],
     "direct.plus, direct.sum, tensor.product -> plus.o, times.o"),
    # `mid` da solo (il \mid di LaTeX, "tale che") in Typst è una funzione e verrebbe stampato come parola: è `divides`.
    (re.compile(r"(?<![\w.])\\?mid(?![\w.(])"), "divides", "mid da solo (\\mid) -> divides"),
    (re.compile(r"\barrow\.b\.zigzag\b"), "↯", "arrow.b.zigzag -> ↯"),
    (re.compile(r'\boperatorname\(\s*([A-Za-z]+)\s*\)'), r'op("\1")', 'operatorname(X) -> op("X")'),
    (re.compile(r"\boperatorname\("), "op(", "operatorname( -> op("),
    (re.compile(r'(?<![\w."])transparent\b'), "rgb(0, 0, 0, 0%)", "transparent -> rgb(0, 0, 0, 0%)"),
    (re.compile(r"(?<![\w.\\])sim\b"), "tilde.op", "sim -> tilde.op"),
    (re.compile(r"(?<![\w.])matrix\("), "mat(", "matrix( -> mat("),
    # `\bra(` in Typst è l'escape `\b` + "ra(": serve uno spazio dopo l'a-capo `\`.
    (re.compile(r"\\(bra|ket|braket)\("), r"\\ \1(", "\\bra( / \\ket( dopo un a-capo -> \\ bra( / \\ ket("),
]

# Righe che appartengono al template gestito dal programma.
_RIGHE_INTESTAZIONE = re.compile(
    r"^[ \t]*(?:#set page\(.*\)|#set text\(\s*size:[^)]*\)|#set par\([^)]*\)"
    r"|#let (?:ket|bra|braket)\(.*|#pagebreak\(\s*\)"
    r"|// --- FINE INTESTAZIONE ---|// Definizioni per la meccanica quantistica)[ \t]*$\n?",
    re.MULTILINE,
)


# ==========================================
# CORREZIONI APPRESE (correzioni_apprese.json)
# ==========================================
def _leggi_apprese():
    try:
        return json.loads(FILE_CORREZIONI_APPRESE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def _compila_apprese(voci):
    compilate = []
    for voce in voci:
        try:
            compilate.append((re.compile(voce["pattern"]), voce["sostituzione"], voce["descrizione"]))
        except (re.error, KeyError):
            continue  # voce corrotta: la ignoro invece di bloccare il motore
    return compilate


_APPRESE = _compila_apprese(_leggi_apprese())


def pattern_appresi():
    return {voce["pattern"] for voce in _leggi_apprese()}


def aggiungi_correzione_appresa(pattern, sostituzione, descrizione, esito_verifica):
    """Salva una correzione GIÀ verificata e la rende subito attiva in questo processo."""
    voci = _leggi_apprese()
    voci.append({
        "pattern": pattern,
        "sostituzione": sostituzione,
        "descrizione": descrizione,
        "verifica": esito_verifica,
        "aggiunta": datetime.now().isoformat(timespec="seconds"),
    })
    FILE_CORREZIONI_APPRESE.write_text(json.dumps(voci, indent=4, ensure_ascii=False), encoding="utf-8")
    _APPRESE.extend(_compila_apprese(voci[-1:]))


# ==========================================
# APPLICAZIONE
# ==========================================
def normalizza_corpo(codice):
    """Toglie le righe del template duplicate e applica tutte le correzioni deterministiche."""
    codice = _RIGHE_INTESTAZIONE.sub("", codice)
    for pattern, sostituto, _ in _SOSTITUZIONI + _APPRESE:
        try:
            codice = pattern.sub(sostituto, codice)
        except re.error:
            continue  # sostituzione appresa malformata: meglio saltarla che fermare la pagina
    return codice.strip("\n")


def descrivi_correzioni():
    """Elenco leggibile delle correzioni già automatiche (usato dal trainer)."""
    righe = [f"- {descrizione}" for _, _, descrizione in _SOSTITUZIONI + _APPRESE]
    righe.append("- righe #set page / #set text(size) / #set par / #pagebreak() e ridefinizioni di ket/bra/braket rimosse")
    return "\n".join(righe)


# ==========================================
# VERIFICA AUTOMATICA DI UNA CORREZIONE PROPOSTA
# ==========================================
_RX_FILE_IMMAGINE = re.compile(r'"([^"/\\]+\.(svg|png|jpe?g))"', re.IGNORECASE)
_SVG_SEGNAPOSTO = '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10" viewBox="0 0 10 10"/>'


def compila_sorgente(sorgente):
    """Compila un sorgente in una cartella temporanea, con immagini segnaposto al posto dei disegni."""
    with tempfile.TemporaryDirectory() as tmp:
        cartella = Path(tmp)
        for nome, estensione in set(_RX_FILE_IMMAGINE.findall(sorgente)):
            percorso = cartella / nome
            if estensione.lower() == "svg":
                percorso.write_text(_SVG_SEGNAPOSTO, encoding="utf-8")
            else:
                Image.new("RGB", (10, 10), "white").save(percorso)
        (cartella / "verifica.typ").write_text(sorgente, encoding="utf-8")
        return compila(cartella, "verifica.typ")


def _conta_errori(output):
    return len(re.findall(r"^error:", output, re.MULTILINE))


def _esito_caso(sorgente_nuovo, sorgente_originale, errore_originale):
    """'risolto', 'neutro' (l'errore originale resta) o 'peggiorato'."""
    ok, output = compila_sorgente(sorgente_nuovo)
    if ok:
        return "risolto", ""
    messaggio = errore_originale.splitlines()[0] if errore_originale else ""
    if messaggio and messaggio in output:
        peggiorato = _conta_errori(output) > _conta_errori(errore_originale)
        return ("peggiorato" if peggiorato else "neutro"), output
    # L'errore originale è sparito: il nuovo primo errore deve stare su una riga che
    # esisteva già (errore preesistente più avanti), non su una riga toccata dalla correzione.
    riga = riga_errore(output)
    righe_originali = {r.strip() for r in sorgente_originale.splitlines()}
    if riga is not None and riga.strip() in righe_originali:
        return "risolto", ""
    return "peggiorato", output


def verifica_correzione(pattern, sostituzione, casi_rotti, corpus_valido):
    """Decide se una correzione proposta è sicura. Restituisce (ammessa, motivo).

    casi_rotti: lista di (sorgente_completo, output_errore_typst) presi dal log.
    corpus_valido: testi Typst che compilano: la correzione non deve mai toccarli.
    """
    if not pattern or len(pattern) > MAX_LUNGHEZZA_PATTERN:
        return False, "pattern vuoto o troppo lungo"
    try:
        rx = re.compile(pattern)
    except re.error as e:
        return False, f"regex non valida: {e}"

    for testo in [INTESTAZIONE, *corpus_valido]:
        if rx.search(testo):
            return False, "toccherebbe codice che compila già"

    risolti = 0
    for sorgente, errore in casi_rotti:
        try:
            nuovo = rx.sub(sostituzione, sorgente)
        except re.error as e:
            return False, f"sostituzione non valida: {e}"
        if nuovo == sorgente:
            continue
        esito, output = _esito_caso(nuovo, sorgente, errore)
        if esito == "peggiorato":
            prima_riga = output.splitlines()[0] if output else "?"
            return False, f"introduce un nuovo errore ({prima_riga})"
        risolti += esito == "risolto"

    if not risolti:
        return False, "non risolve nessun errore registrato nel log"
    return True, f"risolve {risolti} caso/i del log e non tocca codice valido"
