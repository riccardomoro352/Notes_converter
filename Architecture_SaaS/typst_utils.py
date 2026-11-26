"""Template della dispensa, compilazione Typst e lettura dei suoi errori (nessuna dipendenza da API o .env)."""

import re
import subprocess

# Template unico della dispensa, scritto dal programma e non da Gemini:
# tipografia fissa e comandi semantici che Gemini deve usare nel corpo.
INTESTAZIONE = r"""#set page(paper: "a4", margin: (x: 2.2cm, top: 2.4cm, bottom: 2.2cm), numbering: "1")
#set text(size: 11pt, lang: "it")
#set par(justify: true, leading: 0.7em, spacing: 1.1em)
#set list(indent: 0.4em, body-indent: 0.5em, spacing: 0.9em)
#show math.equation.where(block: true): set block(above: 0.9em, below: 0.9em)

#let colore-titoli = rgb("1f4e79")
#show heading: set text(fill: colore-titoli)
#show heading.where(level: 1): it => block(
  width: 100%, above: 1.6em, below: 0.9em,
  stroke: (bottom: 0.7pt + colore-titoli), inset: (bottom: 0.35em),
)[#text(size: 15pt)[#it.body]]
#show heading.where(level: 2): set text(size: 12.5pt)
#show heading.where(level: 2): set block(above: 1.3em, below: 0.7em)

// Colori della penna (stessa tavolozza su tutte le pagine)
#let rosso(x) = text(fill: rgb("c0392b"), x)
#let blu(x) = text(fill: rgb("1f5fbf"), x)
#let verde(x) = text(fill: rgb("138d75"), x)

// Blocchi semantici
#let risultato(x) = align(center, block(stroke: 1.2pt + rgb("c0392b"), inset: 8pt, radius: 3pt, x))
#let definizione(x) = align(center, block(stroke: 1.2pt + rgb("d4ac0d"), fill: rgb("fffbe6"), inset: 8pt, radius: 3pt, x))
#let nota(x) = block(inset: (left: 0.8em), stroke: (left: 2pt + luma(190)), text(size: 9.5pt, style: "italic", fill: luma(80), x))
#let fonte(x) = text(size: 9.5pt, weight: "regular", fill: luma(110))[(#x)]
#let figura(file, larghezza: 60%) = align(center, block(above: 1em, below: 1em, image(file, width: larghezza)))

// Definizioni per la meccanica quantistica
#let ket(psi) = $|#psi ⟩$
#let bra(psi) = $⟨ #psi|$
#let braket(psi, phi) = $⟨ #psi | #phi ⟩$
"""
MARCATORE_CORPO = "// --- FINE INTESTAZIONE ---\n"


def compila(cartella, nome_typ):
    """Compila `nome_typ` dentro `cartella`. Restituisce (riuscito, output di Typst)."""
    r = subprocess.run(
        ["typst", "compile", nome_typ],
        cwd=cartella, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return r.returncode == 0, ((r.stderr or "") + (r.stdout or "")).strip()


# ==========================================
# LETTURA DEGLI ERRORI DI TYPST
# ==========================================
_RX_RIGA_CITATA = re.compile(r"^\s*\d+ │ (.*)$", re.MULTILINE)  # "16 │ codice della riga"


def messaggio_errore(output):
    """Prima riga dell'errore, es. 'error: unknown variable: matrix'."""
    for riga in output.splitlines():
        if riga.startswith("error:"):
            return riga.strip()
    return output.splitlines()[0].strip() if output else ""


def riga_errore(output):
    """Testo della riga di codice citata da Typst nel primo errore (None se assente)."""
    m = _RX_RIGA_CITATA.search(output)
    return m.group(1) if m else None


def classe_errore(messaggio):
    """Messaggio senza i nomi specifici: 'unknown variable: matrix' -> 'unknown variable: *'."""
    classe = re.sub(r"`[^`]*`", "`*`", messaggio)
    return re.sub(r":\s*[\w.\-]+\s*$", ": *", classe)
