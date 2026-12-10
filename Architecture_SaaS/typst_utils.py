"""Template della dispensa, compilazione Typst e lettura dei suoi errori (nessuna dipendenza da API o .env)."""

import json
import os
import re
import subprocess
import threading
from pathlib import Path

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
// La fonte di un titolo (es. "(Peskin chap. 4)") viaggia come `supplement`: si vede a destra del titolo ma non
// finisce nei segnalibri del PDF, che riportano solo il titolo.
#let _fonte(it) = if type(it.supplement) == content { [#h(1fr)#text(size: 9.5pt, weight: "regular", fill: luma(110), it.supplement)] }
// Capitoli numerati 1, 2, 3 e sottocapitoli 1.1, 1.2: il numero sta davanti al titolo e, se il titolo va a capo, la
// seconda riga resta allineata al testo. Solo i capitoli hanno la riga sotto. Lo spazio prima cresce col livello.
#set heading(numbering: "1.1")
#let _titolo-numerato(it) = {
  let n = if it.numbering != none { context numbering(it.numbering, ..counter(heading).at(it.location())) }
  if n == none { [#it.body#_fonte(it)] } else { grid(columns: (auto, 1fr), column-gutter: 0.8em, n, [#it.body#_fonte(it)]) }
}
#show heading.where(level: 1): it => _bl(2.4em, 1em,
  width: 100%, sticky: true,
  stroke: (bottom: 0.7pt + colore-titoli), inset: (bottom: 0.35em), _titolo-numerato(it))
#show heading.where(level: 2): set text(size: 12.5pt)
#show heading.where(level: 2): it => _bl(1.7em, 0.8em, width: 100%, sticky: true, _titolo-numerato(it))

// Cosa si può usare dentro i testi: colori, Dirac, valutato. I comandi di layout lasciano solo il contenuto.
#let _pos(a) = a.pos().filter(x => type(x) in (content, str))
#let _colore(c) = (..a) => text(fill: c, a.pos().join[, ])
#let _solo(..a) = _pos(a).join(linebreak())
#let _nulla(..a) = []
#let _testo(..a) = { let b = _pos(a).join[]; let c = a.named().at("fill", default: none); if c == none { b } else { text(fill: c, b) } }
#let _forma(..a) = { let b = _pos(a); if b.len() == 0 { sym.square.filled } else { box(stroke: 0.6pt, inset: (x: 3pt), outset: (y: 3pt), b.join[ ]) } }
#let _ambito = (
  rosso: _colore(rgb("c0392b")), blu: _colore(rgb("1f5fbf")), verde: _colore(rgb("138d75")), nero: _colore(black),
  ket: psi => $|#psi ⟩$, bra: psi => $⟨ #psi|$, braket: (psi, phi) => $⟨ #psi | #phi ⟩$,
  valutato: (e, ..c) => $lr(#e mid(|))_(#c.pos().join[, ])$,
  // Barra di Feynman (∂̸, p̸) e graffa a destra di un sistema.
  slash: x => math.cancel(x, length: 90%, stroke: 0.6pt, angle: 20deg),
  // `delim: "}"` scritto per abitudine: la graffa a destra è già rcases (con delim la girerebbe di nuovo).
  rcases: (..r) => { let n = r.named(); let _ = n.remove("delim", default: none); math.cases(reverse: true, ..n, ..r.pos()) },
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
#let _rx-relazione = regex("^(=|<|>|:=|!=|≤|≥|≈|≡|∝|→|⟶|⇒|⟹|⇔|⟺|-->|->|==>|=>|approx|equiv|prop|tilde\\.op|eq\\.def|arrow\\.)")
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
  // Più righe senza `&`: negli appunti cominciano una sotto l'altra, quindi partono dallo stesso punto. Una riga che
  // comincia con una relazione ("= ...") continua quella sopra e si allinea alla sua prima relazione.
  let continua(r) = r.first().t.match(_rx-relazione) != none
  let parti = if not allineata and righe.len() > 1 {
    let segue = righe.slice(1).any(continua)
    righe.map(r => {
      let k = r.enumerate().position(((i, p)) => i > 0 and p.tipo == "rel")
      if continua(r) or not segue { ("", unisci(r)) }
      else if k == none { (unisci(r), "") } else { (unisci(r.slice(0, k)), unisci(r.slice(k))) }
    })
  } else { righe.map(r => {
    let j = r.position(p => p.t.starts-with("&"))
    let k = r.enumerate().position(((i, p)) => i > 0 and p.tipo == "rel")
    if j == none and allineata and k != none { (unisci(r.slice(0, k)), unisci(r.slice(k))) }
    else if j == none { if allineata { (unisci(r), "") } else { (none, unisci(r)) } }
    else { (unisci(r.slice(0, j)), (r.at(j).t.slice(1), ..r.slice(j + 1).map(p => p.t)).join(" ")) }
  }) }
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
  fill: sfondo, stroke: (left: 2.5pt + colore), ..a, {
  // Senza nome (le note) l'intestazione compare solo se c'è l'etichetta.
  let testa = (if nome != none { (nome,) } else { () }) + (if _pieno(et) { (_t(et),) } else { () })
  if testa.len() > 0 { text(size: 9pt, weight: "bold", fill: colore, testa.join[ · ]); parbreak() }
  _corpo(testo, formule) })

// I blocchi: l'unico modo in cui un contenuto può comparire nella pagina.
// Segnalibro del PDF senza nulla di visibile.
#let _segnalibro(t, livello: 1) = place(hide(heading(level: livello, numbering: none, outlined: false, bookmarked: true, supplement: none, t)))
// Ogni titolo lascia una voce per l'indice e l'intestazione: livello, titolo, fonte, titolo breve.
#let _voce(livello, testo, nota: none, breve: "") = [#metadata((livello: livello, titolo: testo, nota: nota, breve: breve))<voce>]
#let b-titolo(et, testo, formule, breve: "") = { _voce(1, testo, nota: et, breve: breve); heading(level: 1, supplement: if _pieno(et) { _t(et) } else { none }, _t(testo)); for f in formule { _formula(f) } }
#let b-sottotitolo(et, testo, formule) = { _voce(2, testo, nota: et); heading(level: 2, supplement: if _pieno(et) { _t(et) } else { none }, _t(testo)); for f in formule { _formula(f) } }
#let b-paragrafo(et, testo, formule) = block(width: 100%)[#if _pieno(et) [*#_t(et)* ]#_corpo(testo, formule)]
#let b-formula(et, testo, formule) = b-paragrafo(et, testo, formule)
// Il pallino (o il numero) sta sulla prima riga del testo, alla stessa altezza delle lettere anche se la riga contiene
// formule alte. Senza testo resta in alto, accanto alla formula.
#let b-punto(et, testo, formule) = _bl(0.9em, 0.9em, width: 100%, {
  let segno = if _pieno(et) { _t(et) } else [•]
  if _pieno(testo) { context {
    let w = measure(segno).width + 0.6em
    pad(left: w, [#box(width: 0pt, move(dx: -w, box(width: w, segno)))#_corpo(testo, formule)])
  } } else { grid(columns: (auto, 1fr), column-gutter: 0.6em, align: left + top, segno, _corpo(testo, formule)) }
})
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
// Una frase che finisce con un articolo, una preposizione o ":" introduce il nome ("⇒ Scegliamo il" + "LORENTZ
// GAUGE"): si legge prima del nome, come negli appunti. Altrimenti il commento segue il nome ("(plane waves)").
#let _paroline = ("il", "lo", "la", "l'", "i", "gli", "le", "un", "uno", "una", "di", "del", "dello", "della", "dei",
  "degli", "delle", "da", "dal", "in", "nel", "per", "con", "su", "the", "a", "an", "of", "to", "for", "is", "e")
// Vale anche senza nome: una frase che finisce con ":" sopra la cornice ("costruendo due nuovi generatori:") resta sopra.
// Il colore attorno alla frase (#blu[...:]) non conta.
// Il programma può sapere dalla pagina dove sta la frase rispetto alla cornice (posizioni delle righe di Mathpix): arriva
// dopo il colore, "blu/sopra", "blu/sotto" o "blu/lato". Senza ("blu") decide la regola qui sotto.
#let _tinta(colore) = colore.split("/").first()
#let _posto(colore) = colore.split("/").at(1, default: "auto")
#let _introduce(et, testo, formule, posto: "auto") = _fuori(testo, formule) and {
  if posto == "sopra" { true } else if posto in ("sotto", "lato") { false } else {
    let t = testo.text.trim().trim(regex("[\\]\\s]+"), at: end)
    t.ends-with(":") or (_pieno(et) and lower(t.split(regex("\\s+")).last()) in _paroline)
  }
}
#let _nome(et, testo, formule, c, posto: "auto") = text(fill: c, size: 10pt, {
  set par(justify: false)
  if _introduce(et, testo, formule, posto: posto) { [#text(size: 9.5pt, _t(testo)) #text(weight: "bold", _t(et))] } else {
    let righe = ()
    if _pieno(et) { righe.push(text(weight: "bold", _t(et))) }
    if _fuori(testo, formule) { righe.push(text(size: 9.5pt, _t(testo))) }
    righe.join(linebreak())
  }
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
  let posto = _posto(colore)
  let c = _cornici.at(_tinta(colore))
  let (by, vuoto) = (9pt, 12pt)
  let largo = calc.min(_cornice-larga(testo, formule), W)
  let dentro = if _fuori(testo, formule) { for f in formule { _formula(f) } } else { _corpo(testo, formule) }
  let cornice = block(width: largo, inset: (x: 12pt, y: by), radius: 3pt, stroke: 1.3pt + c, align(left, dentro))
  if not (_pieno(et) or _fuori(testo, formule)) { return align(center, cornice) }
  let nome = _nome(et, testo, formule, c, posto: posto)
  // Una frase che introduce il risultato ("⇒ Scegliamo il LORENTZ GAUGE") sta sopra la cornice, come negli appunti.
  if _introduce(et, testo, formule, posto: posto) { return align(center, stack(spacing: 5pt, box(width: W, align(center, nome)), cornice)) }
  let accanto = calc.min(measure(nome).width + 1pt, W - largo - vuoto)
  // Il nome può andare a capo, ma non dentro una parola né oltre l'altezza della cornice.
  let parola = _parola(et, testo, formule)
  let alto = measure(cornice, width: W).height
  let ci-sta = posto != "sotto" and accanto >= calc.min(parola, measure(nome).width) and measure(box(width: calc.max(accanto, 1pt), nome)).height <= alto
  align(center, if ci-sta {
    grid(columns: (largo, accanto), column-gutter: vuoto, align: left + horizon, cornice, nome)
  } else { stack(spacing: 5pt, cornice, box(width: 100%, align(center, nome))) })
}
#let b-risultato(et, testo, formule, colore) = _bl(1.2em, 1.2em, width: 100%, breakable: false, layout(s => _ris(et, testo, formule, colore, s.width)))
// Risultati consecutivi stanno sulla stessa riga se ognuno ci sta senza mandare a capo le formule; altrimenti uno sotto
// l'altro. Larghezze provate in ordine: nome a destra, nome sotto su una riga, nome sotto a capo tra le parole.
#let _ris-misure(et, testo, formule, colore: "nero") = {
  let posto = _posto(colore)
  let cornice = _cornice-larga(testo, formule)
  if not (_pieno(et) or _fuori(testo, formule)) { return (cornice, cornice, cornice) }
  let nome = measure(_nome(et, testo, formule, black, posto: posto)).width + 1pt
  let accanto = if _introduce(et, testo, formule, posto: posto) or posto == "sotto" { calc.max(cornice, nome) } else { cornice + 12pt + nome }  // sopra, mai a lato
  (accanto, calc.max(cornice, nome), calc.max(cornice, _parola(et, testo, formule)))
}
#let b-risultati(..r) = _bl(1.2em, 1.2em, width: 100%, layout(s => {
  let r = r.pos()
  let vuoto = 18pt
  let misure = r.map(x => _ris-misure(x.at(0), x.at(1), x.at(2), colore: x.at(3)))
  let netto = s.width - vuoto * (r.len() - 1)
  let scelta = range(3).find(k => misure.map(m => m.at(k)).sum() <= netto)
  if scelta == none { for x in r { b-risultato(..x) } } else {
    let minimi = misure.map(m => m.at(scelta))
    let celle = minimi.map(m => m + (netto - minimi.sum()) / r.len())
    grid(columns: celle, column-gutter: vuoto, align: center + horizon, ..r.zip(celle).map(((x, w)) => _ris(..x, w)))
  }
}))
#let b-nota(et, testo, formule) = { set text(size: 10pt); _riquadro(none, luma(110), luma(246), et, testo, formule) }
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
// Blocchi scritti uno a destra dell'altro negli appunti: sulla stessa riga se ci stanno, altrimenti uno sotto l'altro.
// Formule e risultati hanno la loro larghezza naturale (non vanno mai a capo per stare nella riga); i blocchi con del
// testo si dividono lo spazio che resta, ma solo se gliene resta abbastanza.
#let _blocchi-fila = (paragrafo: b-paragrafo, punto: b-punto, formula: b-formula, risultato: b-risultato, nota: b-nota,
  definizione: b-definizione)
// Larghezza minima di un blocco nella fila e se è fissa (formule, risultati) o si adatta (testo). Per i risultati ci sono
// tre misure (nome a destra, nome sotto, nome sotto a capo): si usa la prima con cui la fila sta su meno righe.
// Un testo che a tutta pagina sta su una riga non viene spezzato per affiancargli qualcosa.
// Freccia verso sinistra all'inizio di un testo (anche dentro un colore): punta al blocco che gli sta a sinistra.
#let _rx-freccia-sinistra = regex("^(\\s*#(?:rosso|blu|verde|nero)\\[)?(\\s*)(⇐|⟸|←|⟵|\\$\\s*arrow\\.l(?:\\.double)?(?:\\.long)?\\s*\\$|\\$\\s*<==?\\s*\\$|\\$\\s*<--?\\s*\\$)")
#let _freccia-sinistra(testo) = testo.text.match(_rx-freccia-sinistra)
#let _punta-su(testo) = {
  let m = _freccia-sinistra(testo)
  let f = m.captures.at(2)
  let su = if f.contains("=") or f.contains("double") or f in ("⇐", "⟸") { "⇑" } else { "↑" }
  raw(testo.text.slice(0, m.start) + (if m.captures.at(0) == none { "" } else { m.captures.at(0) }) + m.captures.at(1) + su + testo.text.slice(m.end))
}
// Codice delle formule di un blocco, per riconoscere una graffa che si chiude a destra (rcases, delim: "}").
#let _codice-formule(formule) = formule.map(f => if type(f) == dictionary {
  f.righe.map(r => r.map(p => p.at(1).text).join(" ", default: "")).join(" ", default: "") } else { f.text }).join(" ", default: "")
#let _graffa-destra(pezzo) = {
  let c = _codice-formule(pezzo.last().at(2))
  c.contains("rcases(") or c.contains("reverse: true") or c.match(regex("delim:\\s*\\(?\\s*(none\\s*,\\s*)?\"\\}\"")) != none
}
// Misure di un blocco nella fila: (tre larghezze minime, larghezza fissa?, larghezza naturale su una riga).
// `indicato`: il blocco a sinistra gli punta contro con una graffa chiusa; come con la freccia, il testo gli resta
// accanto e va a capo piuttosto che finire sotto.
#let _fila-misura(tipo, a, W, indicato: false) = {
  if tipo == "risultato" { let m = _ris-misure(a.at(0), a.at(1), a.at(2), colore: a.at(3)); return (m, true, m.first()) }
  let formule = a.at(2).map(_larga).fold(0pt, calc.max)
  if tipo == "formula" and not _pieno(a.at(0)) and not _pieno(a.at(1)) { return ((formule + 4pt,) * 3, true, formule + 4pt) }
  let rientro = if tipo in ("nota", "definizione") { 24pt } else if tipo == "punto" { 12pt } else { 0pt }
  let riga = if _pieno(a.at(1)) { measure({ if tipo == "nota" { set text(size: 10pt) }; _t(a.at(1)) }).width + rientro + 2pt } else { 0pt }
  // Un testo breve (fino a mezza pagina) non si spezza per stare accanto a qualcosa: va sotto. Un testo più lungo può
  // andare a capo, fino a metà della sua lunghezza. Un testo che indica con la freccia il blocco alla sua sinistra, o a
  // cui punta una graffa, deve stargli accanto: può andare a capo quanto serve.
  let corto = riga > 0pt and riga <= 0.5 * W and _freccia-sinistra(a.at(1)) == none and not indicato
  let lungo = riga > 0.5 * W and _freccia-sinistra(a.at(1)) == none and not indicato
  let minimo = calc.max(formule + rientro, if corto { riga } else if lungo { calc.max(0.5 * calc.min(riga, W), 0.3 * W) }
    else if riga == 0pt { 0.3 * W } else { calc.min(0.3 * W, riga) })
  ((minimo,) * 3, false, calc.max(minimo, riga, formule + rientro))
}
#let b-fila(..pezzi) = _bl(0.9em, 0.9em, width: 100%, layout(s => {
  let p = pezzi.pos()
  let vuoto = 16pt
  let mis = p.enumerate().map(((i, (t, a))) => _fila-misura(t, a, s.width, indicato: i > 0 and _graffa-destra(p.at(i - 1))))
  // Righe di blocchi consecutivi che stanno affiancati, con le misure k.
  let dividi(k) = {
    let (righe, cur) = ((), ())
    for i in range(p.len()) {
      let prova = cur + (i,)
      if cur.len() > 0 and prova.map(j => mis.at(j).first().at(k)).sum() + vuoto * (prova.len() - 1) > s.width { righe.push(cur); cur = (i,) }
      else { cur = prova }
    }
    righe + (cur,)
  }
  let k = range(3).fold(0, (m, k) => if dividi(k).len() < dividi(m).len() { k } else { m })
  // Un blocco che va a capo sotto quello che indicava con ⇐ o ←: la freccia ora punta in su (⇑, ↑).
  let blocco(j, primo: false) = {
    let (t, a) = p.at(j)
    if primo and j > 0 and _freccia-sinistra(a.at(1)) != none { a.at(1) = _punta-su(a.at(1)) }
    _blocchi-fila.at(t)(..a)
  }
  for r in dividi(k) {
    if r.len() == 1 { blocco(r.first(), primo: true); continue }
    let minimi = r.map(j => mis.at(j).first().at(k))
    // Una riga che comincia con del testo ("... con" + formula) si legge da sinistra: ogni blocco ha la sua larghezza
    // naturale, uno subito dopo l'altro, senza vuoti in mezzo.
    let naturali = r.map(j => calc.max(mis.at(j).last(), mis.at(j).first().at(k)))
    if not mis.at(r.first()).at(1) and naturali.sum() + 12pt * (r.len() - 1) <= s.width {
      grid(columns: naturali, column-gutter: 12pt, align: left + horizon, ..r.enumerate().map(((i, j)) => blocco(j, primo: i == 0)))
      continue
    }
    let flessibili = r.filter(j => not mis.at(j).at(1)).len()
    let extra = s.width - vuoto * (r.len() - 1) - minimi.sum()
    let celle = r.map(j => { let m = mis.at(j).first().at(k); if flessibili == 0 { m + extra / r.len() } else if mis.at(j).at(1) { m } else { m + extra / flessibili } })
    grid(columns: celle, column-gutter: vuoto, align: horizon, ..r.enumerate().map(((i, j)) => blocco(j, primo: i == 0)))
  }
}))

// Ogni pagina degli appunti comincia su un foglio nuovo, così il documento segue gli appunti pagina per pagina. Se però
// la pagina precedente non è stata in un foglio solo, si continua subito sotto: niente fine foglio lasciata vuota.
// La scelta (a-capo) la fa il programma leggendo i segni con `typst query` (vedi fogli_appunti): decisa qui dentro,
// ogni scelta sposterebbe le pagine dopo e Typst non arriverebbe a un layout stabile.
// I segni sono blocchi alti zero: restano attaccati al contenuto che li precede (un metadata da solo scivolerebbe
// dopo il salto pagina).
#let _segno-appunti(n, fine) = block(height: 0pt, above: 0pt, below: 0pt,
  context [#metadata((n: n, fine: fine, foglio: here().page()))<pagina-appunti>])
#let inizio-appunti(n) = _segno-appunti(n, false)
#let segue-appunti(n, a-capo) = { _segno-appunti(n, true); if a-capo { pagebreak(weak: true) } else { v(1.6em, weak: true) } }
#let b-grezzo(r) = block(width: 100%, inset: 8pt, stroke: (paint: red, thickness: 0.6pt, dash: "dashed"))[
  #text(size: 9pt, weight: "bold", fill: red)[Da rivedere a mano: contenuto non convertito] #parbreak() #text(size: 9pt, raw(r.text.trim()))]

// --- Documenti di più pagine: copertina, indice, intestazione col capitolo, numeri di pagina ---
// Stile minimal: copertina centrata, indice a sinistra, solo nero e grigi, Poppins (i caratteri che non ha, come greco e frecce, da DejaVu).
#let _font-titoli = ("Poppins", "DejaVu Sans")
#let (_nero, _scuro, _grigio, _chiaro) = (rgb("222222"), rgb("444444"), rgb("777777"), rgb("AAAAAA"))
// Righe del titolo in copertina: a capo tra le parole, mai una parola corta (≤ 3 lettere) da sola sull'ultima riga.
#let _a-capo(t, d, maxw) = {
  let (righe, cur) = ((), "")
  for p in t.split(" ").filter(x => x != "") {
    let prova = if cur == "" { p } else { cur + " " + p }
    if cur == "" or measure(text(size: d, prova)).width <= maxw { cur = prova } else { righe.push(cur); cur = p }
  }
  if cur != "" { righe.push(cur) }
  righe
}
// Meno righe possibile (fino a 3), poi la dimensione più grande tra 58 e 38 pt.
#let _righe-titolo(t, maxw) = {
  for n in (1, 2, 3) {
    for d in range(58, 37, step: -2).map(x => x * 1pt) {
      let r = _a-capo(t, d, maxw)
      if r.len() > 1 and r.last().clusters().len() <= 3 { r = _a-capo(t, d, maxw * 0.8) }
      if r.len() <= n and r.all(x => measure(text(size: d, x)).width <= maxw) { return (r, d) }
    }
  }
  (_a-capo(t, 30pt, maxw), 30pt)
}
#let copertina(titolo, autore, anno, sottotitolo: "") = page(header: none, footer: none, margin: 0pt, {
  set text(font: _font-titoli, weight: 300, fill: _nero, lang: "it", top-edge: "baseline", bottom-edge: "baseline")
  _segnalibro[Copertina]
  layout(s => {
    let (righe, d) = _righe-titolo(titolo, s.width - 48mm)
    let lh = d * 1.1
    let y = s.height * 0.38 - (righe.len() - 1) * lh / 2   // linea di base della prima riga
    for r in righe { place(top + center, dy: y, text(size: d, r)); y += lh }
    if sottotitolo != "" { place(top + center, dy: y - d * 0.3, text(size: 18pt, style: "italic", fill: _scuro, sottotitolo)); y += 8mm }
    let yl = y - d * 0.4
    place(top + center, dy: yl, line(length: 60mm, stroke: 0.5pt + _nero))
    if autore != "" { place(top + center, dy: yl + 9mm, text(size: 13pt, fill: _grigio)[Appunti di #autore]) }
    if anno != "" { place(top + center, dy: s.height - 30mm, text(size: 14pt, fill: _grigio)[Anno accademico #anno]) }
  })
})
// Indice: voci prese dai titoli delle pagine; il numero è quello della pagina nel PDF finale, cliccabile.
// Due capitoli con lo stesso nome si distinguono con la loro fonte, es. "(Rubakov)".
#let indice() = {
  _segnalibro[Indice]
  set text(font: _font-titoli, weight: 300, fill: _nero, lang: "it")
  set par(justify: false, leading: 0.45em)
  v(10mm)
  text(size: 26pt, style: "italic")[Indice]
  v(-3mm)
  line(length: 40mm, stroke: 0.5pt + _nero)
  v(8mm)
  // Come l'indice di un libro: capitoli in grassetto, sottocapitoli rientrati con i puntini di guida; il numero di
  // pagina (del PDF finale) sta a destra ed è un link. Il numero del capitolo è quello stampato davanti al titolo.
  context {
    let voci = query(<voce>)
    let capitoli = voci.filter(m => m.value.livello == 1).map(m => m.value.titolo.text.trim())
    // Il segno della voce sta subito prima del suo titolo: il contatore lì non conta ancora il titolo stesso.
    let numero(m) = {
      let c = counter(heading).at(m.location())
      if m.value.livello == 1 { numbering("1.1", c.at(0, default: 0) + 1) }
      else { numbering("1.1", c.at(0, default: 0), c.at(1, default: 0) + 1) }
    }
    let colonna = 8mm
    let pagina(m, peso) = text(weight: peso, fill: colore-titoli, str(counter(page).at(m.location()).first()))
    // Puntini di guida dal titolo al numero di pagina, per capitoli e sottocapitoli.
    let guida = box(width: 1fr, repeat(gap: 0.45em, text(weight: 300, fill: _chiaro)[.]))
    for (i, m) in voci.enumerate() {
      let v = m.value
      let doppio = v.livello == 1 and capitoli.filter(t => t == v.titolo.text.trim()).len() > 1
      let titolo = { _t(v.titolo); if doppio and v.nota != none and _pieno(v.nota) [ #_t(v.nota)] }
      let riga = if v.livello == 1 {
        set text(size: 12pt, weight: 500, fill: _nero)
        grid(columns: (colonna, 1fr), column-gutter: 2mm, numero(m), [#titolo #guida #pagina(m, 500)])
      } else {
        set text(size: 11pt, weight: 300, fill: _scuro)
        pad(left: colonna, grid(columns: (11mm, 1fr), numero(m), [#titolo #guida #pagina(m, 300)]))
      }
      block(above: if i == 0 { 0pt } else if v.livello == 1 { 6mm } else { 2.6mm }, below: 0pt, breakable: false,
        link(m.location(), riga))
    }
  }
}
// Intestazione: il capitolo in corso, piccolo, in alto a destra. Non c'è dove un capitolo comincia in cima alla pagina.
#let intestazione-capitolo = context {
  let p = here().page()
  let capitoli = query(<voce>).filter(m => m.value.livello == 1)
  let qui = capitoli.filter(m => m.location().page() == p)
  if qui.any(m => m.location().position().y < 0.15 * page.height) { return }
  let prima = capitoli.filter(m => m.location().page() < p)
  let nomi = ((if prima.len() > 0 { (prima.last(),) } else { () }) + qui).map(m => m.value.breve).filter(x => x != "").dedup()
  if nomi.len() > 0 { align(right, text(font: _font-titoli, size: 7.5pt, weight: 300, style: "italic", fill: _grigio, nomi.join(" / "))) }
}
#let numero-pagina = context align(center, text(font: _font-titoli, size: 8pt, weight: 300, fill: _grigio, counter(page).display()))
"""
MARCATORE_CORPO = "// --- FINE INTESTAZIONE ---\n"
CARTELLA_FONT = Path(__file__).resolve().parent / "fonts"  # Poppins e DejaVu: stesso risultato su ogni macchina

def stringa_typst(testo):
    """Testo come stringa Typst tra virgolette: un dato, mai codice."""
    testo = " ".join(str(testo).split())  # niente a capo né caratteri di controllo
    return '"' + testo.replace("\\", "\\\\").replace('"', '\\"') + '"'


def apertura_documento(titolo, autore, anno, sottotitolo="", con_indice=True):
    """Copertina e indice in testa al documento.

    La numerazione è quella del PDF finale (copertina = 1, poi l'indice, poi gli appunti): copertina e indice non
    mostrano il numero, le pagine degli appunti sì, con il capitolo in corso nell'intestazione.
    """
    parti = []
    if str(titolo).strip():  # senza un titolo dato dall'utente niente copertina: non si inventa
        parti.append(f"#copertina({stringa_typst(titolo)}, {stringa_typst(autore)}, {stringa_typst(anno)}, "
                     f"sottotitolo: {stringa_typst(sottotitolo)})\n")
    if con_indice:
        parti.append("#set page(header: none, footer: none)\n#indice()\n#pagebreak()\n")
    parti.append("#set page(header: intestazione-capitolo, footer: numero-pagina)\n")
    return "".join(parti)


# Livelli di compattezza di una pagina: fattore degli spazi verticali (l'altezza massima dei disegni scende della metà
# di quanto scendono gli spazi). Il testo e le formule non cambiano mai dimensione. Si usa il primo livello con cui la
# pagina degli appunti occupa il minor numero di fogli.
COMPATTEZZA = (1.0, 0.8, 0.6)


def regole_compattezza(livello):
    """Righe Typst che fissano la compattezza per il resto del documento (fino alla pagina dopo)."""
    k = COMPATTEZZA[livello]
    return (f"#set par(spacing: {0.75 * k:.4f}em)\n"
            f"#show math.equation.where(block: true): set block(above: {0.9 * k:.3f}em, below: {0.9 * k:.3f}em)\n")


# Compilazioni Typst contemporanee: sono il lavoro del PC (le pagine in parallelo per il resto aspettano Gemini).
# Più processi dei core non vanno più veloci, si rubano solo il processore a vicenda.
MAX_TYPST_PARALLELI = os.cpu_count() or 4
_typst = threading.BoundedSemaphore(MAX_TYPST_PARALLELI)


def compila(cartella, nome_typ):
    """Compila `nome_typ` dentro `cartella`. Restituisce (riuscito, output di Typst)."""
    with _typst:
        r = subprocess.run(
            ["typst", "compile", "--font-path", str(CARTELLA_FONT), nome_typ],
            cwd=cartella, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
    return r.returncode == 0, ((r.stderr or "") + (r.stdout or "")).strip()


def fogli_appunti(cartella, nome_typ):
    """{pagina degli appunti: [foglio d'inizio, foglio di fine]} del documento, letti dai segni lasciati dal template.

    None se Typst non riesce a leggerli. L'ultima pagina non ha il segno di fine (fine = None).
    """
    with _typst:
        r = subprocess.run(
            ["typst", "query", "--font-path", str(CARTELLA_FONT), nome_typ, "<pagina-appunti>", "--field", "value"],
            cwd=cartella, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
    if r.returncode:
        return None
    try:
        segni = json.loads(r.stdout)
    except json.JSONDecodeError:
        return None
    fogli = {}
    for v in segni:
        fogli.setdefault(v["n"], [None, None])[1 if v["fine"] else 0] = v["foglio"]
    return fogli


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
