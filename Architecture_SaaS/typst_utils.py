"""Template della dispensa, compilazione Typst e lettura dei suoi errori (nessuna dipendenza da API o .env)."""

import re
import subprocess

# Layout fisso di ogni pagina. Il corpo generato contiene solo chiamate ai comandi #b-...: i testi arrivano
# come dati (blocchi raw) e vengono valutati qui dentro, dove i comandi di posizionamento sono neutralizzati.
INTESTAZIONE = r"""#set page(paper: "a4", margin: (x: 2.2cm, top: 2.4cm, bottom: 2.2cm), numbering: "1")
// Interlinea data dai bordi del testo e non da `leading`: Typst lascia che le formule in linea invadano
// il 70% del leading, quindi con un leading ampio le frazioni di due righe vicine si sovrappongono.
#set text(size: 11pt, lang: "it", top-edge: 0.92em, bottom-edge: -0.3em)
#set par(justify: true, leading: 0.1em, spacing: 0.75em)
#set smartquote(enabled: false)
#show math.equation.where(block: true): set block(above: 0.9em, below: 0.9em)
#show math.equation.where(block: true): set par(leading: 0.75em)
// Uno spessore invisibile tiene distanti le righe che contengono frazioni in linea.
#show math.equation.where(block: false): it => {
  show math.frac: f => { f; box(width: 0pt, height: 2.3em, baseline: 0.9em) }
  it
}

#let colore-titoli = rgb("1f4e79")
#show heading: set text(fill: colore-titoli)
#show heading.where(level: 1): set text(size: 15pt)
#show heading.where(level: 1): it => block(
  width: 100%, above: 1.6em, below: 1em, sticky: true,
  stroke: (bottom: 0.7pt + colore-titoli), inset: (bottom: 0.35em), it.body)
#show heading.where(level: 2): set text(size: 12.5pt)
#show heading.where(level: 2): set block(above: 1.4em, below: 0.8em)

// Cosa si può usare dentro i testi: colori, Dirac, valutato. I comandi di layout lasciano solo il contenuto.
#let _pos(a) = a.pos().filter(x => type(x) in (content, str))
#let _colore(c) = (..a) => text(fill: c, a.pos().join[, ])
#let _solo(..a) = _pos(a).join(linebreak())
#let _nulla(..a) = []
#let _testo(..a) = { let b = _pos(a).join[]; let c = a.named().at("fill", default: none); if c == none { b } else { text(fill: c, b) } }
#let _forma(..a) = { let b = _pos(a); if b.len() == 0 { sym.square.filled } else { box(stroke: 0.6pt, inset: (x: 3pt), outset: (y: 3pt), b.join[ ]) } }
#let _ambito = (
  rosso: _colore(rgb("c0392b")), blu: _colore(rgb("1f5fbf")), verde: _colore(rgb("138d75")),
  ket: psi => $|#psi ⟩$, bra: psi => $⟨ #psi|$, braket: (psi, phi) => $⟨ #psi | #phi ⟩$,
  valutato: (e, ..c) => $lr(#e mid(|))_(#c.pos().join[, ])$,
  grid: _solo, table: _solo, stack: _solo, columns: _solo, place: _solo, move: _solo, rotate: _solo,
  scale: _solo, pad: _solo, align: _solo, block: _solo, hide: _solo, figure: _solo, page: _solo,
  heading: _solo, footnote: _solo, box: _forma, rect: _forma, square: _forma, circle: _forma, ellipse: _forma,
  text: _testo, v: _nulla, line: _nulla, pagebreak: _nulla, colbreak: _nulla, image: _nulla,
)
#let _t(r) = eval(r.text.trim(), mode: "markup", scope: _ambito)
#let _pieno(r) = r.text.trim() != ""
// Una formula più larga dello spazio disponibile viene rimpicciolita: non può uscire né sovrapporsi.
#let _f(r) = block(width: 100%, above: 0.9em, below: 0.9em, layout(s => {
  let e = eval("$ " + r.text.trim() + " $", mode: "markup", scope: _ambito)
  let m = measure(e)
  if m.width > s.width { let q = s.width / m.width * 100%; scale(x: q, y: q, reflow: true, box(width: m.width, e)) } else { e }
}))
#let _corpo(testo, formule) = { if _pieno(testo) { _t(testo) }; for f in formule { _f(f) } }
#let _riquadro(nome, colore, sfondo, et, testo, formule, ..a) = block(
  width: 100%, above: 1.2em, below: 1.2em, inset: (x: 10pt, y: 8pt), radius: 2pt, breakable: false,
  fill: sfondo, stroke: (left: 2.5pt + colore), ..a)[
  #text(size: 9pt, weight: "bold", fill: colore)[#nome#if _pieno(et) [ · #_t(et)]] #parbreak() #_corpo(testo, formule)]

// I blocchi: l'unico modo in cui un contenuto può comparire nella pagina.
#let b-titolo(et, testo, formule) = { heading(level: 1)[#_t(testo)#if _pieno(et) [#h(1fr)#text(size: 9.5pt, weight: "regular", fill: luma(110), _t(et))]]; for f in formule { _f(f) } }
#let b-sottotitolo(et, testo, formule) = { heading(level: 2)[#_t(testo)#if _pieno(et) [#h(1fr)#text(size: 9.5pt, weight: "regular", fill: luma(110), _t(et))]]; for f in formule { _f(f) } }
#let b-paragrafo(et, testo, formule) = block(width: 100%)[#if _pieno(et) [*#_t(et)* ]#_corpo(testo, formule)]
#let b-formula(et, testo, formule) = b-paragrafo(et, testo, formule)
#let b-punto(et, testo, formule) = block(width: 100%, above: 0.9em, below: 0.9em, grid(
  columns: (auto, 1fr), column-gutter: 0.6em, if _pieno(et) { _t(et) } else [•], _corpo(testo, formule)))
#let b-definizione(et, testo, formule) = _riquadro("Definizione", rgb("b7950b"), rgb("fffbe6"), et, testo, formule)
#let b-risultato(et, testo, formule) = _riquadro("Risultato", rgb("c0392b"), rgb("fdf3f2"), et, testo, formule)
#let b-nota(et, testo, formule) = { set text(size: 10pt); _riquadro("Nota", luma(110), luma(246), et, testo, formule) }
#let b-tabella(n, celle, et, testo, formule) = { _corpo(testo, formule); block(width: 100%, above: 1.2em, below: 1.2em, align(center, {
  if _pieno(et) [*#_t(et)* #parbreak()]
  table(columns: n, inset: 6pt, stroke: 0.5pt + luma(160), align: center + horizon, ..celle.map(_t)) })) }
#let b-disegno(file, et, testo, formule) = block(width: 100%, above: 1.3em, below: 1.3em, breakable: false, align(center, {
  if file == none { block(inset: 8pt, stroke: (paint: red, dash: "dashed"))[Disegno non recuperato: vedi gli appunti originali] }
  else { layout(s => { let i = image(file); let m = measure(i); let q = calc.min(0.62 * s.width / m.width, 4.5cm / m.height); image(file, width: m.width * q) }) }
  if _pieno(et) or _pieno(testo) { block(above: 0.7em, text(size: 9.5pt, fill: luma(80))[#if _pieno(et) [*#_t(et)* ]#_t(testo)]) }
  for f in formule { _f(f) } }))
#let b-grezzo(r) = block(width: 100%, inset: 8pt, stroke: (paint: red, thickness: 0.6pt, dash: "dashed"))[
  #text(size: 9pt, weight: "bold", fill: red)[Da rivedere a mano: contenuto non convertito] #parbreak() #text(size: 9pt, raw(r.text.trim()))]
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
