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

// Compattezza della pagina, scelta dal programma: un fattore k che moltiplica gli spazi verticali (e riduce un po' i
// disegni). Viaggia come spaziatura dei paragrafi (0.75em * k) e non come `state`: così si legge subito, senza
// un giro di layout in più.
#let _k() = par.spacing.to-absolute() / (0.75em).to-absolute()
#let _bl(sopra, sotto, ..a) = context { let k = _k(); block(above: sopra * k, below: sotto * k, ..a) }
// Spazio libero fino a fondo foglio per un blocco: due segnaposti fuori dal flusso, uno prima del blocco (resta dove
// finisce il contenuto precedente anche se il blocco passa al foglio dopo) e uno in cima al blocco. Se il blocco è nello
// stesso foglio vale il secondo (esatto); altrimenti il primo più lo spazio sopra il blocco, che quasi sempre coincide.
// Restituisce (spazio, esatto).
#let _vani = counter("_vani")
#let _vano(id, dentro: false) = place([#metadata(id)#label((if dentro { "vanoi" } else { "vano" }) + str(id))])
#let _libero(id, sopra) = {
  let (a, b) = ("vano", "vanoi").map(n => query(label(n + str(id))).map(m => m.location().position()))
  if a.len() == 0 { return none }
  let esatto = b.len() > 0 and b.first().page == a.first().page
  let y = if esatto { b.first().y } else { a.first().y + (sopra * _k()).to-absolute() }
  let fondo = page.margin.bottom
  (page.height - (if type(fondo) == relative { fondo.length } else { fondo }) - y, esatto)
}

#let colore-titoli = rgb("1f4e79")
#show heading: set text(fill: colore-titoli)
#show heading.where(level: 1): set text(size: 15pt)
#show heading.where(level: 1): it => _bl(1.6em, 1em,
  width: 100%, sticky: true,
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
  heading: _solo, footnote: _solo, box: _forma, rect: _forma, ellipse: _forma,
  text: _testo, v: _nulla, line: _nulla, pagebreak: _nulla, colbreak: _nulla, image: _nulla,
)
#let _t(r) = eval(r.text.trim(), mode: "markup", scope: _ambito)
#let _pieno(r) = r.text.trim() != ""
// Una formula più larga dello spazio disponibile viene rimpicciolita: non può uscire né sovrapporsi.
#let _f(r) = _bl(0.9em, 0.9em, width: 100%, layout(s => {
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
    // Nei commenti lunghi le frazioni in linea si leggono a fatica: hanno la grandezza piena.
    show math.frac: f => if lunga { math.display(f) } else { f }
    _t(a.testo)
  }))
// Dispone le note a livelli. Ogni nota sta tra le verticali delle note vicine non ancora disposte e contiene la propria:
// così i connettori sono segmenti dritti che non attraversano mai un'altra nota.
#let _piano(id, riga, lato, note, W) = {
  let o = _punto(id, "origine")
  let (v, soli) = ((), ())
  for a in note.filter(a => a.riga == riga and a.lato == lato) {
    let (s, d, t, b) = ("s", "d", "a", "b").map(c => _punto(id, a.n, c))
    if o == none or none in (s, d, t, b) { continue }
    let p = (a: a, x0: s.x - o.x, x1: d.x - o.x, y0: t.y - o.y, y1: b.y - o.y, x: (s.x + d.x) / 2 - o.x)
    if a.testo.text.trim() == "" { soli.push(p) } else { v.push(p) }  // segno senza scritta: niente connettore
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
  (posti: posti, soli: soli, alto: if posti.len() == 0 { 0pt } else { y - 2pt })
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
// Una riga di formula, con le note dei suoi pezzi. sx e dx sono gli spazi che la allineano alle altre righe.
#let _riga(f) = _bl(0.6em, 0.6em, width: 100%, breakable: false, { _ann.step(); layout(s => {
  let id = _ann.get().first()
  let W = s.width
  let mat(codice, fascia) = eval("$ #_sx_ " + codice + " #_dx_ $", mode: "markup",
    scope: _ambito + (annota: _annota(id, f.note), _sx_: box(width: f.sx), _dx_: box(width: f.dx, if f.note.len() > 0 { fascia(0) })))  // le fasce delle note stanno nello spazio a destra: non spostano la riga
  let note = f.note.map(a => (..a, riga: 0))
  let con-note = if note.len() > 0 { (0,) } else { () }
  let righe = (f.codice,)
  let codice = f.codice
  let m = measure(mat(codice, _ => []))
  let q = calc.min(1, W / m.width)
  // Ingombro di ogni riga sopra e sotto la sua linea di base.
  let mis = (:)
  for k in con-note {
    let t = righe.at(k).replace("&", "")
    let su = measure(mat(t, _ => box(width: 0pt, height: 900pt, baseline: 900pt))).height - 900pt
    mis.insert(str(k), (su, measure(mat(t, _ => [])).height - su))
  }
  // Calcolati qui e non dentro l'equazione, dove il testo delle note avrebbe un altro ingombro.
  let piani = (:)
  for k in con-note { piani.insert(str(k), ("sopra", "sotto").map(l => _piano(id, k, l, note, W))) }
  let fascia(k) = {
    let (su, giu) = piani.at(str(k)).map(p => p.alto)
    let (a, b) = mis.at(str(k))
    box(width: 0pt, height: a + su / q)
    box(width: 0pt, height: b + giu / q, baseline: b + giu / q, place(top + left, _meta((id, k, "base"))))
  }
  place(top + left, _meta((id, "origine")))
  let e = mat(codice, fascia)
  if q < 1 { scale(x: q * 100%, y: q * 100%, reflow: true, box(width: m.width, e)) } else { e }
  context for k in con-note {
    let (o, b) = (_punto(id, "origine"), _punto(id, k, "base"))
    if o == none or b == none { continue }
    let (a, pr) = mis.at(str(k))
    for (lato, piano) in ("sopra", "sotto").zip(piani.at(str(k))) {
      let giu = lato == "sotto"
      for p in piano.soli { _segno(p, giu) }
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

// Formula in evidenza. Una riga troppo larga va a capo sulle relazioni (=, <, →...) e, se non basta, su + e −: la
// grandezza delle formule è la stessa in tutto il documento. Si rimpicciolisce solo un pezzo che non entra nemmeno da
// solo nella riga. Ogni riga è un blocco a sé, così una derivazione lunga continua sul foglio dopo invece di lasciare
// un vuoto; l'allineamento sul segno = lo calcola il template misurando le righe.
#let _fa(f) = _bl(0.9em, 0.9em, width: 100%, layout(s => {
  let W = s.width
  // Misure con i segni veri: un cerchio o un riquadro allargano un po' il pezzo che contengono.
  let largo(t) = measure(eval("$ " + t + " $", mode: "markup", scope: _ambito + (annota: _annota(0, f.note)))).width
  let unisci(pezzi) = if pezzi.len() == 0 { "" } else { pezzi.map(p => p.t).join(" ") }
  let righe = ()
  for r in f.righe {
    let pezzi = r.map(p => (tipo: p.at(0), t: p.at(1).text.trim()))
    if pezzi.len() == 1 or largo(unisci(pezzi)) <= W { righe.push(pezzi); continue }
    // Si riempie ogni riga. Quando un pezzo non ci sta, si preferisce andare a capo sull'ultima relazione della riga
    // (=, <, →...), purché la riga resti piena almeno a metà; altrimenti si va a capo prima di quel + o −.
    let (spezzate, cur) = ((), ())
    for p in pezzi {
      if cur.len() == 0 or largo(unisci(cur + (p,))) <= W { cur.push(p); continue }
      let j = range(1, cur.len()).rev().find(i => cur.at(i).tipo == "rel")
      if j != none and largo(unisci(cur.slice(0, j))) >= 0.5 * W and largo(unisci(cur.slice(j) + (p,))) <= W {
        spezzate.push(cur.slice(0, j))
        cur = cur.slice(j) + (p,)
      } else {
        spezzate.push(cur)
        cur = (p,)
      }
    }
    spezzate.push(cur)
    // Le righe nuove si allineano al punto di allineamento della riga originale, o alla sua prima relazione.
    let allineata = pezzi.any(p => p.t.starts-with("&"))
    for (i, riga) in spezzate.enumerate() {
      if i == 0 {
        if not allineata {
          let j = riga.position(p => p.tipo == "rel")
          if j == none { riga.at(0).t = "& " + riga.at(0).t } else { riga.at(j).t = "&" + riga.at(j).t }
        }
      } else if not riga.at(0).t.starts-with("&") {
        riga.at(0).t = (if riga.at(0).tipo == "op" { "& quad " } else { "&" }) + riga.at(0).t
      }
      righe.push(riga)
    }
  }
  // Ogni riga divisa nel punto di allineamento: (a sinistra, a destra). Senza allineamento la riga è centrata.
  let allineata = righe.any(r => r.any(p => p.t.starts-with("&")))
  let parti = righe.map(r => {
    let j = r.position(p => p.t.starts-with("&"))
    if j == none { if allineata { (unisci(r), "") } else { (none, unisci(r)) } }
    else { (unisci(r.slice(0, j)), (r.at(j).t.slice(1), ..r.slice(j + 1).map(p => p.t)).join(" ")) }
  })
  // Dove inizia la parte destra di ogni riga: le parti destre partono tutte dallo stesso punto.
  let inizio = parti.map(((a, b)) => if a == none or a.trim() == "" { 0pt } else { largo(a + " " + b) - largo(b) })
  let punto = inizio.fold(0pt, calc.max)
  let larghe = parti.zip(inizio).map((((a, b), x)) => punto - x + largo(if a == none { b } else { a + " " + b }))
  let totale = larghe.fold(0pt, calc.max)
  for ((a, b), x, l) in parti.zip(inizio, larghe) {
    let codice = if a == none { b } else { a + " " + b }
    let (sx, dx) = if a == none { (0pt, 0pt) } else { (punto - x, totale - l) }
    let note = f.note.filter(n => codice.contains("annota(#" + str(n.n) + ","))
    _riga((codice: codice, note: note, sx: sx, dx: dx))
  }
}))
#let _formula(f) = if type(f) == dictionary { _fa(f) } else { _f(f) }

#let _corpo(testo, formule) = { if _pieno(testo) { _t(testo) }; for f in formule { _formula(f) } }
#let _riquadro(nome, colore, sfondo, et, testo, formule, ..a) = _bl(1.2em, 1.2em,
  width: 100%, inset: (x: 10pt, y: 8pt), radius: 2pt, breakable: true,
  fill: sfondo, stroke: (left: 2.5pt + colore), ..a)[
  #text(size: 9pt, weight: "bold", fill: colore)[#nome#if _pieno(et) [ · #_t(et)]] #parbreak() #_corpo(testo, formule)]

// I blocchi: l'unico modo in cui un contenuto può comparire nella pagina.
#let b-titolo(et, testo, formule) = { heading(level: 1)[#_t(testo)#if _pieno(et) [#h(1fr)#text(size: 9.5pt, weight: "regular", fill: luma(110), _t(et))]]; for f in formule { _formula(f) } }
#let b-sottotitolo(et, testo, formule) = { heading(level: 2)[#_t(testo)#if _pieno(et) [#h(1fr)#text(size: 9.5pt, weight: "regular", fill: luma(110), _t(et))]]; for f in formule { _formula(f) } }
#let b-paragrafo(et, testo, formule) = block(width: 100%)[#if _pieno(et) [*#_t(et)* ]#_corpo(testo, formule)]
#let b-formula(et, testo, formule) = b-paragrafo(et, testo, formule)
#let b-punto(et, testo, formule) = _bl(0.9em, 0.9em, width: 100%, grid(
  columns: (auto, 1fr), column-gutter: 0.6em, align: left + top, if _pieno(et) { _t(et) } else [•], _corpo(testo, formule)))
#let b-definizione(et, testo, formule) = _riquadro("Definizione", rgb("b7950b"), rgb("fffbe6"), et, testo, formule)
// Risultato: cornice colorata larga quanto serve. Il nome, dello stesso colore, sta a destra se c'è posto senza
// aumentare l'altezza; altrimenti sotto.
#let _cornici = (giallo: rgb("c08a00"), arancione: rgb("d9690f"), nero: luma(60), rosso: _tinte.rosso, blu: _tinte.blu, verde: _tinte.verde)
#let _larga(f) = if type(f) == dictionary {
  (..f.righe.map(r => _larga(raw(r.map(p => p.at(1).text.trim()).join(" ")))), ..f.note.map(a => measure(_etichetta(a, auto)).width / 0.6 + 4pt)).fold(0pt, calc.max)
} else { measure(eval("$ " + f.text.trim() + " $", mode: "markup", scope: _ambito)).width }
// Nella cornice vanno solo le formule: il nome e ogni commento (testo) stanno fuori, insieme, nel colore della cornice.
// Il testo resta dentro solo se il risultato non ha formule.
#let _fuori(testo, formule) = _pieno(testo) and formule.len() > 0
#let _nome(et, testo, formule, c) = text(fill: c, size: 10pt, {
  set par(justify: false)
  let righe = ()
  if _pieno(et) { righe.push(text(weight: "bold", _t(et))) }
  if _fuori(testo, formule) { righe.push(text(size: 9.5pt, _t(testo))) }
  righe.join(linebreak())
})
#let _parola(et, testo, formule) = {
  let parole = (if _pieno(et) { et.text.split(regex("\s+")).map(p => text(weight: "bold", size: 10pt, p)) } else { () }) + (if _fuori(testo, formule) { testo.text.split(regex("\s+")).map(p => text(size: 9.5pt, p)) } else { () })
  parole.map(p => measure(p).width).fold(0pt, calc.max)
}
#let _cornice-larga(testo, formule) = {
  let pezzi = formule.map(_larga) + if _pieno(testo) and not _fuori(testo, formule) { (measure(_t(testo)).width,) } else { () }
  pezzi.fold(0pt, calc.max) + 1pt + 24pt
}
#let _ris(et, testo, formule, colore, W) = {
  let c = _cornici.at(colore)
  let (by, vuoto) = (9pt, 12pt)
  let largo = calc.min(_cornice-larga(testo, formule), W)
  let dentro = if _fuori(testo, formule) { for f in formule { _formula(f) } } else { _corpo(testo, formule) }
  let cornice = block(width: largo, inset: (x: 12pt, y: by), radius: 3pt, stroke: 1.3pt + c, align(left, dentro))
  if not (_pieno(et) or _fuori(testo, formule)) { return align(center, cornice) }
  let nome = _nome(et, testo, formule, c)
  let accanto = calc.min(measure(nome).width + 1pt, W - largo - vuoto)
  // Il nome può andare a capo, ma non dentro una parola né oltre l'altezza della cornice.
  let parola = _parola(et, testo, formule)
  let alto = measure(cornice, width: W).height
  let ci-sta = accanto >= calc.min(parola, measure(nome).width) and measure(box(width: calc.max(accanto, 1pt), nome)).height <= alto
  align(center, if ci-sta {
    grid(columns: (largo, accanto), column-gutter: vuoto, align: left + horizon, cornice, nome)
  } else { stack(spacing: 5pt, cornice, box(width: 100%, align(center, nome))) })
}
#let b-risultato(et, testo, formule, colore) = _bl(1.2em, 1.2em, width: 100%, breakable: false, layout(s => _ris(et, testo, formule, colore, s.width)))
// Risultati consecutivi stanno sulla stessa riga se ognuno ci sta senza mandare a capo le formule; altrimenti uno sotto
// l'altro. Larghezze provate in ordine: nome a destra, nome sotto su una riga, nome sotto a capo tra le parole.
#let _ris-misure(et, testo, formule) = {
  let cornice = _cornice-larga(testo, formule)
  if not (_pieno(et) or _fuori(testo, formule)) { return (cornice, cornice, cornice) }
  let nome = measure(_nome(et, testo, formule, black)).width + 1pt
  (cornice + 12pt + nome, calc.max(cornice, nome), calc.max(cornice, _parola(et, testo, formule)))
}
#let b-risultati(..r) = _bl(1.2em, 1.2em, width: 100%, layout(s => {
  let r = r.pos()
  let vuoto = 18pt
  let misure = r.map(x => _ris-misure(x.at(0), x.at(1), x.at(2)))
  let netto = s.width - vuoto * (r.len() - 1)
  let scelta = range(3).find(k => misure.map(m => m.at(k)).sum() <= netto)
  if scelta == none { for x in r { b-risultato(..x) } } else {
    let minimi = misure.map(m => m.at(scelta))
    let celle = minimi.map(m => m + (netto - minimi.sum()) / r.len())
    grid(columns: celle, column-gutter: vuoto, align: center + horizon, ..r.zip(celle).map(((x, w)) => _ris(..x, w)))
  }
}))
#let b-nota(et, testo, formule) = { set text(size: 10pt); _riquadro("Nota", luma(110), luma(246), et, testo, formule) }
#let b-tabella(n, celle, et, testo, formule) = { _corpo(testo, formule); _bl(1.2em, 1.2em, width: 100%, align(center, {
  if _pieno(et) [*#_t(et)* #parbreak()]
  table(columns: n, inset: 6pt, stroke: 0.5pt + luma(160), align: center + horizon, ..celle.map(_t)) })) }
// Un disegno che non ci sta nello spazio rimasto nel foglio si rimpicciolisce fino a RESTRINGI della sua misura
// (mai sotto 2 cm) invece di passare al foglio dopo lasciando un vuoto.
#let RESTRINGI = 0.6
// Restituisce (contenuto, altezza): l'altezza è calcolata e non misurata, così il layout converge in fretta.
#let _disegno(file, et, testo, formule, larghezza, colonna: false, spazio: none) = {
  let sotto = {
    if _pieno(et) or _pieno(testo) { block(above: 0.7em, text(size: 9.5pt, fill: luma(80))[#if _pieno(et) [*#_t(et)* ]#_t(testo)]) }
    for f in formule { _formula(f) }
  }
  // Il blocco vuoto davanti fa contare anche lo spazio tra il disegno e quello che lo segue.
  let hs = if _pieno(et) or _pieno(testo) or formule.len() > 0 { measure(block(width: larghezza, { block(below: 0pt); sotto })).height } else { 0pt }
  if file == none {
    let d = align(center, { block(inset: 8pt, stroke: (paint: red, dash: "dashed"))[Disegno non recuperato: vedi gli appunti originali]; sotto })
    return (d, measure(block(width: larghezza, d)).height)
  }
  let m = measure(image(file))
  let q = calc.min((if colonna { 1 } else { 0.62 }) * larghezza / m.width, (if colonna { 6cm } else { 4.5cm }) * (0.5 + 0.5 * _k()) / m.height)
  if spazio != none {
    // Con lo spazio esatto la soglia è un po' più bassa: se la stima bastava, basta anche lo spazio vero.
    let (libero, esatto) = spazio
    let t = libero - hs - 4pt
    if m.height * q > t and t >= calc.max(RESTRINGI * m.height * q, 2cm) - (if esatto { 3pt } else { 0pt }) { q = t / m.height }
  }
  (align(center, { block(below: 0pt, image(file, width: m.width * q)); sotto }), m.height * q + hs)
}
#let b-disegno(file, et, testo, formule) = { _vani.step(); context {
  let id = _vani.get().first()
  let spazio = _libero(id, 1.3em)
  _vano(id)
  _bl(1.3em, 1.3em, width: 100%, breakable: false, { _vano(id, dentro: true); layout(s => _disegno(file, et, testo, formule, s.width, spazio: spazio).first()) })
} }
// Disegno a lato del testo a cui è collegato, dalla stessa parte che ha negli appunti.
// `disegno`: gli argomenti di b-disegno, oppure un contenuto già pronto.
#let b-affianca(lato, quota, disegno, testo) = { _vani.step(); context {
  let id = _vani.get().first()
  let spazio-libero = _libero(id, 1.2em)
  let libero = if spazio-libero == none { none } else { spazio-libero.first() }
  _vano(id)
  _bl(1.2em, 1.2em, width: 100%, { _vano(id, dentro: true); layout(s => {
    let (spazio, w) = (14pt, quota * s.width)
    let (d, hd) = if type(disegno) == array { _disegno(..disegno, w, colonna: true, spazio: spazio-libero) } else { (disegno, measure(block(width: w, disegno)).height) }
    let resto = s.width - w - spazio
    let alto = measure(block(width: resto, testo)).height
    // Il gruppo resta intero solo se il testo non è molto più alto del disegno: altrimenti il testo continua sul foglio
    // dopo e il disegno resta in alto. Lo stesso se il gruppo intero non ci sta ma il disegno sì: niente vuoti a fine foglio.
    let corto = alto <= hd + 1.5cm and (libero == none or calc.max(alto, hd) <= libero or hd > libero)
    let celle = if lato == "sinistra" { ((w, d), (resto, testo)) } else { ((resto, testo), (w, d)) }
    block(breakable: not corto, grid(columns: celle.map(c => c.first()), column-gutter: spazio,
      align: left + (if corto { horizon } else { top }), ..celle.map(c => c.last())))
  }) })
} }
#let b-grezzo(r) = block(width: 100%, inset: 8pt, stroke: (paint: red, thickness: 0.6pt, dash: "dashed"))[
  #text(size: 9pt, weight: "bold", fill: red)[Da rivedere a mano: contenuto non convertito] #parbreak() #text(size: 9pt, raw(r.text.trim()))]
"""
MARCATORE_CORPO = "// --- FINE INTESTAZIONE ---\n"

# Livelli di compattezza di una pagina: fattore degli spazi verticali (l'altezza massima dei disegni scende della metà
# di quanto scendono gli spazi). Il testo e le formule non cambiano mai dimensione. Si usa il primo livello con cui la
# pagina degli appunti occupa il minor numero di fogli.
COMPATTEZZA = (1.0, 0.8, 0.6)


def regole_compattezza(livello):
    """Righe Typst che fissano la compattezza per il resto del documento (fino alla pagina dopo)."""
    k = COMPATTEZZA[livello]
    return (f"#set par(spacing: {0.75 * k:.4f}em)\n"
            f"#show math.equation.where(block: true): set block(above: {0.9 * k:.3f}em, below: {0.9 * k:.3f}em)\n"
            f"#show heading.where(level: 2): set block(above: {1.4 * k:.3f}em, below: {0.8 * k:.3f}em)\n")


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
