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
  evidenza: (..e) => math.display(e.pos().join[, ]), senza: (..e) => e.pos().join[, ], annota: (n, ..e) => e.pos().join[, ], riga: _ => [],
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
// --- Annotazioni sulle formule ---
// `annota` lascia dei segnaposto invisibili attorno al pezzo di formula: dalle loro posizioni si calcolano il segno,
// il connettore e il posto della nota. Le note di una riga stanno in una fascia riservata sopra o sotto quella riga.
#let _ann = counter("_ann")
#let _tinte = (rosso: rgb("c0392b"), blu: rgb("1f5fbf"), verde: rgb("138d75"), nero: luma(70))
#let _meta(v) = [#metadata(v)#label("ann" + str(v.first()))]
#let _segna(..v) = box(width: 0pt, height: 0pt, place(top + left, _meta(v.pos())))
#let _punto(..v) = { let r = query(label("ann" + str(v.pos().first()))).filter(m => m.value == v.pos()); if r.len() == 0 { none } else { r.first().location().position() } }
#let _annota(id, note) = (n, ..e) => {
  let aria = if note.find(a => a.n == n).segno in ("cerchio", "riquadro") { h(3pt) }  // il contorno non tocca i simboli vicini
  aria; _segna(id, n, "s"); math.attach(math.limits(e.pos().join[, ]), 
  t: box(width: 0pt, height: 0.6em, baseline: 0.6em, place(bottom + left, _meta((id, n, "a")))),
  b: box(width: 0pt, height: 0.6em, place(top + left, _meta((id, n, "b"))))); _segna(id, n, "d"); aria }
// Una nota breve è una semplice scritta; una lunga (oltre metà della larghezza) sta in un riquadro grigio, che si allarga
// quanto serve. Le formule in evidenza restano sulla riga del testo, così la nota si sviluppa in orizzontale.
#let NOTA_LUNGA = 0.5
#let _etichetta(a, w, lunga: false) = box(
  width: w, inset: if lunga { (x: 9pt, y: 6pt) } else { (x: 2pt, y: 1.5pt) },
  fill: if lunga { luma(243) }, radius: if lunga { 2pt } else { 0pt }, stroke: if lunga { (left: 2pt + _tinte.at(a.colore)) },
  text(size: 9pt, fill: _tinte.at(a.colore), {
    set par(justify: false)
    set align(if lunga { left } else { center })
    _t(a.testo)
  }))
// Dispone le note a livelli. Ogni nota sta tra le verticali delle note vicine non ancora disposte e contiene la propria:
// così i connettori sono segmenti dritti che non attraversano mai un'altra nota.
#let _piano(id, riga, lato, note, W) = {
  let o = _punto(id, "origine")
  let v = ()
  for a in note.filter(a => a.riga == riga and a.lato == lato) {
    let (s, d, t, b) = ("s", "d", "a", "b").map(c => _punto(id, a.n, c))
    if o == none or none in (s, d, t, b) { continue }
    v.push((a: a, x0: s.x - o.x, x1: d.x - o.x, y0: t.y - o.y, y1: b.y - o.y, x: (s.x + d.x) / 2 - o.x))
  }
  v = v.sorted(key: p => p.x)
  // Verticali vicine: si distanziano, restando finché si può sotto il proprio pezzo.
  for i in range(1, v.len()) {
    let p = v.at(i - 1).x
    if v.at(i).x < p + 10pt { v.at(i).x = calc.max(p + 3pt, calc.min(p + 10pt, calc.max(v.at(i).x, v.at(i).x1 - 1pt))) }
  }
  let (posti, y) = ((), 11pt)
  while v.len() > 0 {
    let vv = v
    let spazio(i, occupati) = {
      let sx = if i > 0 { let p = vv.at(i - 1).x; p + calc.min(5pt, (vv.at(i).x - p) / 2) } else { 0pt }
      let dx = if i + 1 < vv.len() { let p = vv.at(i + 1).x; p - calc.min(5pt, (p - vv.at(i).x) / 2) } else { W }
      for q in occupati { if q.x1 <= vv.at(i).x { sx = calc.max(sx, q.x1 + 8pt) } else { dx = calc.min(dx, q.x0 - 8pt) } }
      (sx, calc.max(dx, sx + 1pt)) }
    let lunga = v.map(p => measure(_etichetta(p.a, auto)).width > NOTA_LUNGA * W)
    let w = v.zip(lunga).map(((p, l)) => calc.min(measure(_etichetta(p.a, auto, lunga: l)).width + 1pt, W))
    let manca(i) = { let (sx, dx) = spazio(i, ()); (w.at(i) - (dx - sx)) / 1pt }
    let (messi, occ, alto) = ((), (), 0pt)
    for i in range(v.len()).sorted(key: manca) {
      let (sx, dx) = spazio(i, occ)
      let p = v.at(i)
      if messi.len() > 0 and (dx - sx < w.at(i) or p.x < sx or p.x > dx) { continue }
      let larg = calc.min(w.at(i), dx - sx)
      let x = calc.max(sx, calc.min(p.x - larg / 2, dx - larg))
      let h = measure(_etichetta(p.a, larg, lunga: lunga.at(i))).height
      messi.push(i)
      occ.push((x0: x, x1: x + larg))
      alto = calc.max(alto, h)
      posti.push((..p, lx: x, w: larg, y: y, h: h, lunga: lunga.at(i)))
    }
    v = range(v.len()).filter(i => i not in messi).map(i => vv.at(i))
    y += alto + 5pt
  }
  (posti: posti, alto: if posti.len() == 0 { 0pt } else { y - 2pt })
}
#let _segno(p, giu) = {
  let c = 0.7pt + _tinte.at(p.a.colore)
  let (x0, x1) = (p.x0 - 1pt, p.x1 + 1pt)
  let y = if giu { p.y1 } else { p.y0 }
  let k = if giu { 1 } else { -1 }
  let g(..a) = place(top + left, line(stroke: c, ..a))
  if p.a.segno == "sottolineatura" { g(start: (x0, y), end: (x1, y)) }
  if p.a.segno == "graffa" { g(start: (x0, y), end: (x1, y)); for x in (x0, x1) { g(start: (x, y), end: (x, y - k * 4pt)) } }
  if p.a.segno in ("riquadro", "cerchio") {
    let tondo = p.a.segno == "cerchio"
    let m = if tondo { 3pt } else { 1pt }
    let h = p.y1 - p.y0
    place(top + left, dx: x0 - m, dy: p.y0, rect(width: x1 - x0 + 2 * m, height: h, stroke: c, radius: if tondo { h / 2 } else { 1pt })) }
}
#let _fa(f) = block(width: 100%, above: 0.9em, below: 0.9em, breakable: false, { _ann.step(); layout(s => {
  let id = _ann.get().first()
  let W = s.width
  let mat(codice, fascia) = eval("$ " + codice + " $", mode: "markup", scope: _ambito + (annota: _annota(id, f.note), riga: fascia))
  let codice = f.codice.text.trim()
  let m = measure(mat(codice, k => []))
  let q = calc.min(1, W / m.width)
  // Ingombro di ogni riga sopra e sotto la sua linea di base.
  let mis = (:)
  for (k, r) in f.righe {
    let t = r.text.trim()
    let su = measure(mat(t + " riga(#0)", _ => box(width: 0pt, height: 900pt, baseline: 900pt))).height - 900pt
    mis.insert(str(k), (su, measure(mat(t, _ => [])).height - su))
  }
  // Calcolati qui e non dentro l'equazione, dove il testo delle note avrebbe un altro ingombro.
  let piani = (:)
  for (k, _) in f.righe { piani.insert(str(k), ("sopra", "sotto").map(l => _piano(id, k, l, f.note, W))) }
  let fascia(k) = {
    let (su, giu) = piani.at(str(k)).map(p => p.alto)
    let (a, b) = mis.at(str(k))
    box(width: 0pt, height: a + su / q)
    box(width: 0pt, height: b + giu / q, baseline: b + giu / q, place(top + left, _meta((id, k, "base"))))
  }
  place(top + left, _meta((id, "origine")))
  let e = mat(codice, fascia)
  if q < 1 { scale(x: q * 100%, y: q * 100%, reflow: true, box(width: m.width, e)) } else { e }
  context for (k, _) in f.righe {
    let (o, b) = (_punto(id, "origine"), _punto(id, k, "base"))
    if o == none or b == none { continue }
    let (a, pr) = mis.at(str(k))
    for (lato, piano) in ("sopra", "sotto").zip(piani.at(str(k))) {
      let giu = lato == "sotto"
      let bordo = b.y - o.y + q * (if giu { pr } else { -a })
      for p in piano.posti {
        _segno(p, giu)
        let c = _tinte.at(p.a.colore)
        let da = if giu { p.y1 } else { p.y0 }
        let al = bordo + (if giu { p.y - 1pt } else { 1pt - p.y })
        place(top + left, line(start: (p.x, da), end: (p.x, al), stroke: 0.7pt + c))
        // Da un commento lungo la freccia va verso la formula, da un pezzo segnato va verso la sua scritta.
        if p.lunga and p.a.segno == "freccia" { let z = if giu { 4pt } else { -4pt }; place(top + left, polygon(fill: c, (p.x, da), (p.x - 2pt, da + z), (p.x + 2pt, da + z))) }
        else if p.a.segno != "graffa" { let z = if giu { -4pt } else { 4pt }; place(top + left, polygon(fill: c, (p.x, al), (p.x - 2pt, al + z), (p.x + 2pt, al + z))) }
        place(top + left, dx: p.lx, dy: if giu { bordo + p.y } else { bordo - p.y - p.h }, _etichetta(p.a, p.w, lunga: p.lunga))
      }
    }
  }
}) })
#let _formula(f) = if type(f) == dictionary { _fa(f) } else { _f(f) }

#let _corpo(testo, formule) = { if _pieno(testo) { _t(testo) }; for f in formule { _formula(f) } }
#let _riquadro(nome, colore, sfondo, et, testo, formule, ..a) = block(
  width: 100%, above: 1.2em, below: 1.2em, inset: (x: 10pt, y: 8pt), radius: 2pt, breakable: false,
  fill: sfondo, stroke: (left: 2.5pt + colore), ..a)[
  #text(size: 9pt, weight: "bold", fill: colore)[#nome#if _pieno(et) [ · #_t(et)]] #parbreak() #_corpo(testo, formule)]

// I blocchi: l'unico modo in cui un contenuto può comparire nella pagina.
#let b-titolo(et, testo, formule) = { heading(level: 1)[#_t(testo)#if _pieno(et) [#h(1fr)#text(size: 9.5pt, weight: "regular", fill: luma(110), _t(et))]]; for f in formule { _formula(f) } }
#let b-sottotitolo(et, testo, formule) = { heading(level: 2)[#_t(testo)#if _pieno(et) [#h(1fr)#text(size: 9.5pt, weight: "regular", fill: luma(110), _t(et))]]; for f in formule { _formula(f) } }
#let b-paragrafo(et, testo, formule) = block(width: 100%)[#if _pieno(et) [*#_t(et)* ]#_corpo(testo, formule)]
#let b-formula(et, testo, formule) = b-paragrafo(et, testo, formule)
#let b-punto(et, testo, formule) = block(width: 100%, above: 0.9em, below: 0.9em, grid(
  columns: (auto, 1fr), column-gutter: 0.6em, align: left + top, if _pieno(et) { _t(et) } else [•], _corpo(testo, formule)))
#let b-definizione(et, testo, formule) = _riquadro("Definizione", rgb("b7950b"), rgb("fffbe6"), et, testo, formule)
// Risultato: cornice colorata larga quanto serve. Il nome, dello stesso colore, sta a destra se c'è posto senza
// aumentare l'altezza; altrimenti sotto.
#let _cornici = (giallo: rgb("c08a00"), arancione: rgb("d9690f"), nero: luma(60), rosso: _tinte.rosso, blu: _tinte.blu, verde: _tinte.verde)
#let _larga(f) = if type(f) == dictionary {
  (_larga(f.codice), ..f.note.map(a => measure(_etichetta(a, auto)).width / 0.6 + 4pt)).fold(0pt, calc.max)
} else { measure(eval("$ " + f.text.trim() + " $", mode: "markup", scope: _ambito)).width }
#let b-risultato(et, testo, formule, colore) = block(width: 100%, above: 1.2em, below: 1.2em, breakable: false, layout(s => {
  let c = _cornici.at(colore)
  let (bx, by, vuoto) = (12pt, 9pt, 12pt)
  let pezzi = formule.map(_larga) + if _pieno(testo) { (measure(_t(testo)).width,) } else { () }
  let largo = calc.min(pezzi.fold(0pt, calc.max) + 1pt + 2 * bx, s.width)
  let cornice = block(width: largo, inset: (x: bx, y: by), radius: 3pt, stroke: 1.3pt + c, align(left, _corpo(testo, formule)))
  if not _pieno(et) { return align(center, cornice) }
  let nome = text(fill: c, weight: "bold", size: 10pt, { set par(justify: false); _t(et) })
  let accanto = calc.min(measure(nome).width + 1pt, s.width - largo - vuoto)
  // Il nome può andare a capo, ma non dentro una parola né oltre l'altezza della cornice.
  let parola = et.text.split(regex("\s+")).map(p => measure(text(weight: "bold", size: 10pt, p)).width).fold(0pt, calc.max)
  let alto = measure(cornice, width: s.width).height
  let ci-sta = accanto >= calc.min(parola, measure(nome).width) and measure(box(width: calc.max(accanto, 1pt), nome)).height <= alto
  align(center, if ci-sta {
    grid(columns: (largo, accanto), column-gutter: vuoto, align: left + horizon, cornice, nome)
  } else { stack(spacing: 5pt, cornice, box(width: 100%, align(center, nome))) })
}))
#let b-nota(et, testo, formule) = { set text(size: 10pt); _riquadro("Nota", luma(110), luma(246), et, testo, formule) }
#let b-tabella(n, celle, et, testo, formule) = { _corpo(testo, formule); block(width: 100%, above: 1.2em, below: 1.2em, align(center, {
  if _pieno(et) [*#_t(et)* #parbreak()]
  table(columns: n, inset: 6pt, stroke: 0.5pt + luma(160), align: center + horizon, ..celle.map(_t)) })) }
#let _in-colonna = state("_in-colonna", false)
#let b-disegno(file, et, testo, formule) = block(width: 100%, above: 1.3em, below: 1.3em, breakable: false, align(center, {
  if file == none { block(inset: 8pt, stroke: (paint: red, dash: "dashed"))[Disegno non recuperato: vedi gli appunti originali] }
  else { layout(s => { let i = image(file); let m = measure(i); let q = if _in-colonna.get() { calc.min(s.width / m.width, 6cm / m.height) } else { calc.min(0.62 * s.width / m.width, 4.5cm / m.height) }; image(file, width: m.width * q) }) }
  if _pieno(et) or _pieno(testo) { block(above: 0.7em, text(size: 9.5pt, fill: luma(80))[#if _pieno(et) [*#_t(et)* ]#_t(testo)]) }
  for f in formule { _formula(f) } }))
// Disegno a lato del testo a cui è collegato, dalla stessa parte che ha negli appunti.
#let b-affianca(lato, quota, disegno, testo) = block(width: 100%, above: 1.2em, below: 1.2em, layout(s => {
  let (spazio, w) = (14pt, quota * s.width)
  let d = { _in-colonna.update(true); disegno; _in-colonna.update(false) }
  let resto = s.width - w - spazio
  let alto = measure(block(width: resto, testo)).height
  // Se il testo è corto il gruppo non si spezza tra due fogli; se è lungo il disegno resta in alto.
  let corto = alto < 13cm
  let celle = if lato == "sinistra" { ((w, d), (resto, testo)) } else { ((resto, testo), (w, d)) }
  block(breakable: not corto, grid(columns: celle.map(c => c.first()), column-gutter: spazio,
    align: left + (if corto { horizon } else { top }), ..celle.map(c => c.last())))
}))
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
