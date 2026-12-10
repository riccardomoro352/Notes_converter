"""Posizioni vere sulla pagina, dalle righe lette da Mathpix (`include_line_data`), per decidere l'impaginazione
senza indovinarla dalla foto.

Gemini capisce il contenuto e lo divide in blocchi, ma dove sta ogni cosa (a destra, sotto) lo stima guardando la
foto, e da una run all'altra cambia idea. Mathpix restituisce per ogni riga il contorno in pixel: qui si ritrova a quali
righe corrisponde ogni blocco, confrontando le parole, e si corregge `a_destra` dove la geometria è netta. Dove non è
netta (blocco non ritrovato, posizioni ambigue) resta la scelta di Gemini.

Nessuna dipendenza da API o .env: lavora sul JSON già salvato.
"""

import re
from dataclasses import dataclass
from difflib import SequenceMatcher

from documento import AFFIANCABILI


@dataclass
class Riga:
    """Una riga di Mathpix, con le coordinate in frazione della pagina (0 = sinistra/alto, 1 = destra/basso)."""
    testo: str
    tipo: str
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def alta(self):
        return self.y1 - self.y0


def righe_da_risposta(dati):
    """Righe di testo e formule di una risposta di Mathpix con `include_line_data`.

    Si tengono solo le righe "foglia" con del testo (i contenitori ripetono le righe che contengono), anche quelle che
    Mathpix non mette nel suo testo: una zona con formule e frasi affiancate la legge come tabella, e le righe vere sono
    dentro le celle. Se Mathpix ha ruotato l'immagine le coordinate non sono quelle della foto: meglio nessuna
    geometria che una sbagliata.
    """
    if not dati or dati.get("auto_rotate_degrees") or not dati.get("image_width") or not dati.get("image_height"):
        return []
    w, h = dati["image_width"], dati["image_height"]
    righe = []
    for r in dati.get("line_data") or []:
        cnt = r.get("cnt") or []
        if not cnt or r.get("children_ids") or not (r.get("text") or "").strip():
            continue
        if r.get("type") in ("diagram", "chart", "page_info", "form_field"):
            continue
        xs, ys = [p[0] for p in cnt], [p[1] for p in cnt]
        righe.append(Riga(r["text"], r.get("type", ""), min(xs) / w, min(ys) / h, max(xs) / w, max(ys) / h))
    return righe


# ==========================================
# BLOCCHI <-> RIGHE
# ==========================================
# Parole che dicono come si scrive, non cosa: comandi LaTeX di Mathpix e funzioni Typst di Gemini.
_RUMORE = set("""
left right mathrm mathbf mathcal mathbb text textbf operatorname frac dfrac tfrac quad qquad begin end array cases
rcases aligned cdot cdots ldots dots dot hat vec overline underline rosso blu verde annota mat delim nota
display limits mid big bigg bigl bigr stackrel overbrace underbrace boxed color red blue green alt
longrightarrow rightarrow leftarrow longleftarrow arrow prime hook dagger
""".split())
_RX_GETTONE = re.compile(r"[a-zà-öø-ÿ]+|\d+")


def scheletro(testo):
    """Il testo ridotto a lettere e cifre in fila, senza sintassi: `\\left[P_{\\mu}, P_{v}\\right]=0` e
    `[P_mu, P_nu] = 0` diventano "pmupv0" e "pmupnu0", che si somigliano."""
    t = re.sub(r"\\var(?=[a-z])", " ", testo.lower()).replace("\\", " ")  # \\varepsilon e epsilon
    return "".join(g for g in _RX_GETTONE.findall(t) if g not in _RUMORE)


MIN_PEZZO = 4            # pezzi in comune più corti possono capitare per caso
MIN_LETTERE_RIGA = 6     # una riga più corta ("= 0", "1)") può stare in troppi blocchi
MIN_SOMIGLIANZA = 0.6    # frazione della riga ritrovata, in pezzi nello stesso ordine, nel blocco
MIN_COPERTURA = 0.35     # frazione del blocco ritrovata nelle sue righe: sotto, il blocco non è ritrovato
MIN_DISTACCO = 0.15      # una riga che somiglia quasi uguale a due blocchi (N_i N_i e N_i^† N_i^†) non si assegna


def somiglianza(riga, blocco):
    """Frazione dello scheletro della riga che si ritrova nel blocco, in pezzi di almeno MIN_PEZZO caratteri nello
    stesso ordine. Un blocco lungo non vince per caso: le lettere devono essere in fila come nella riga."""
    if not riga:
        return 0.0
    m = SequenceMatcher(None, riga, blocco, autojunk=False)
    return sum(p.size for p in m.get_matching_blocks() if p.size >= MIN_PEZZO) / len(riga)


def _contenuto(b):
    return " ".join([b.etichetta, b.testo, *b.formule, *(n.testo for n in b.note_formula)])


def assegna_righe(blocchi, righe):
    """{indice del blocco: [righe]}: ogni riga va al blocco in cui si ritrova di più.

    A parità vince il blocco più corto (contiene la riga senza bisogno di altro), poi il più vicino all'ordine di
    lettura (le righe di Mathpix seguono la pagina dall'alto).
    """
    scheletri = [scheletro(_contenuto(b)) for b in blocchi]
    assegnate = {}
    for k, r in enumerate(righe):
        sr = scheletro(r.testo)
        if len(sr) < MIN_LETTERE_RIGA:
            continue
        atteso = k / max(1, len(righe) - 1) * (len(blocchi) - 1)
        punteggi = sorted(((round(somiglianza(sr, sb), 2), -len(sb), -abs(i - atteso), i)
                           for i, sb in enumerate(scheletri)), reverse=True)
        punteggio, *_, i = punteggi[0]
        secondo = punteggi[1][0] if len(punteggi) > 1 else 0
        if punteggio >= MIN_SOMIGLIANZA and punteggio - secondo >= MIN_DISTACCO:
            assegnate.setdefault(i, []).append(r)
    # Un blocco di cui si è ritrovata solo una piccola parte non ha una posizione affidabile.
    ritrovati = {}
    for i, rr in assegnate.items():
        trovato = sum(len(scheletro(r.testo)) for r in rr)
        if scheletri[i] and min(trovato, len(scheletri[i])) / len(scheletri[i]) >= MIN_COPERTURA:
            ritrovati[i] = sorted(rr, key=lambda r: (r.y0, r.x0))
    return ritrovati


# ==========================================
# A DESTRA O SOTTO
# ==========================================
MIN_SOVRAPPOSIZIONE = 0.5  # due righe sono alla stessa altezza se si sovrappongono per metà della più bassa
TOLLERANZA_X = 0.02        # frazione della larghezza: le righe scritte a mano non sono perfettamente staccate


def _sovrapposizione(a, b):
    comune = min(a.y1, b.y1) - max(a.y0, b.y0)
    return comune / max(1e-6, min(a.alta, b.alta))


def posizione_relativa(prima, dopo):
    """"destra" se una riga del blocco `dopo` sta alla stessa altezza e a destra di una riga del blocco `prima`;
    "sotto" se tutto il blocco `dopo` comincia sotto la fine di `prima`; None se la geometria non è netta."""
    for a in prima:
        for b in dopo:
            if _sovrapposizione(a, b) >= MIN_SOVRAPPOSIZIONE and b.x0 >= a.x1 - TOLLERANZA_X:
                return "destra"
    fondo = max(a.y1 for a in prima)
    alta = min(a.alta for a in prima + dopo)
    if min(b.y0 for b in dopo) >= fondo - 0.3 * alta:
        return "sotto"
    return None


MIN_CONDIVISA = 0.6   # frazione di una riga ritrovata in due blocchi consecutivi messi in fila
MIN_GUADAGNO = 0.2    # quanto i due blocchi insieme spiegano la riga meglio di ciascuno da solo
MAX_ALTEZZA_RIGA = 1.6  # rispetto alla riga tipica della pagina: più alta, contiene più righe


def righe_condivise(blocchi, righe):
    """Indici i dei blocchi che iniziano sulla stessa riga della pagina in cui finisce il blocco i-1.

    Mathpix legge una riga intera: "Pauli-Lubanski vector ... con [W_mu = ...]" è una riga sola anche se Gemini ne fa
    due blocchi. Se la riga si spiega solo con i due blocchi messi in fila, il secondo sta a destra del primo.
    """
    scheletri = [scheletro(_contenuto(b)) for b in blocchi]
    altezze = sorted(r.alta for r in righe)
    tipica = altezze[len(altezze) // 2] if altezze else 0
    trovati = set()
    for r in righe:
        sr = scheletro(r.testo)
        # Una formula su più righe (un sistema, una tabella) è letta come una riga sola: i suoi pezzi stanno uno sotto
        # l'altro, non in fila.
        if len(sr) < 2 * MIN_LETTERE_RIGA or r.alta > MAX_ALTEZZA_RIGA * tipica or "\\\\" in r.testo:
            continue
        da_soli = [somiglianza(sr, sb) for sb in scheletri]
        for i in range(1, len(blocchi)):
            insieme = somiglianza(sr, scheletri[i - 1] + scheletri[i])
            if insieme >= MIN_CONDIVISA and insieme - max(da_soli[i - 1], da_soli[i]) >= MIN_GUADAGNO \
                    and max(da_soli) < insieme:
                trovati.add(i)
    return trovati


def lati_da_geometria(blocchi, righe):
    """{i: "destra" | "sotto"} per i blocchi di cui la geometria dice netto dove stanno rispetto al precedente."""
    if not righe or len(blocchi) < 2:
        return {}
    posti = assegna_righe(blocchi, righe)
    condivise = righe_condivise(blocchi, righe)
    lati = {}
    for i in range(1, len(blocchi)):
        if blocchi[i - 1].tipo not in AFFIANCABILI or blocchi[i].tipo not in AFFIANCABILI:
            continue
        if i in condivise:
            lati[i] = "destra"
        elif i - 1 in posti and i in posti:
            lato = posizione_relativa(posti[i - 1], posti[i])
            if lato:
                lati[i] = lato
    return lati


def affiancamenti_dubbi(blocchi, righe):
    """Indici dei blocchi messi a destra del precedente senza che la geometria della pagina lo confermi."""
    lati = lati_da_geometria(blocchi, righe)
    return [i for i, b in enumerate(blocchi) if b.a_destra and lati.get(i) != "destra"]


def correggi_affiancamenti(blocchi, righe):
    """(blocchi con `a_destra` deciso dalla geometria dove è netta, elenco delle correzioni fatte)."""
    nuovi, correzioni = list(blocchi), []
    for i, lato in sorted(lati_da_geometria(blocchi, righe).items()):
        b = blocchi[i]
        if (lato == "destra") == b.a_destra:
            continue
        nuovi[i] = b.model_copy(update={"a_destra": lato == "destra"})
        correzioni.append((i, lato))
    return nuovi, correzioni


# ==========================================
# DENTRO UN BLOCCO: FRASE E CORNICE, FORMULE IN COLONNA
# ==========================================
def _parti(b, righe):
    """Le righe del blocco divise in (righe del testo, righe delle formule), confrontandole con l'uno e con le altre."""
    st, sf = scheletro(b.testo), scheletro(" ".join(b.formule))
    testo, formule = [], []
    for r in righe:
        sr = scheletro(r.testo)
        a, f = somiglianza(sr, st), somiglianza(sr, sf)
        if max(a, f) >= MIN_SOMIGLIANZA and abs(a - f) >= MIN_DISTACCO:
            (testo if a > f else formule).append(r)
    return testo, formule


def posto_del_testo(b, righe):
    """Dove sta il testo di un risultato rispetto alle sue formule (la cornice): "sopra", "sotto", "lato" o "" se la
    pagina non lo dice con certezza."""
    testo, formule = _parti(b, righe)
    if not testo or not formule:
        return ""
    alta = min(r.alta for r in testo + formule)
    t0, t1 = min(r.y0 for r in testo), max(r.y1 for r in testo)
    f0, f1 = min(r.y0 for r in formule), max(r.y1 for r in formule)
    if t1 <= f0 + 0.3 * alta:
        return "sopra"
    if t0 >= f1 - 0.3 * alta:
        return "sotto"
    if min(r.x0 for r in testo) >= max(r.x1 for r in formule) - TOLLERANZA_X:
        return "lato"
    return ""


TOLLERANZA_COLONNA = 0.025  # frazione della larghezza: formule che iniziano qui intorno sono scritte in colonna


def formule_in_colonna(b, righe):
    """Gruppi di formule consecutive del blocco che negli appunti iniziano allo stesso punto a sinistra, una sotto
    l'altra: [(prima, ultima)] come indici in b.formule. Una formula che non si ritrova da sola in una riga interrompe
    il gruppo."""
    if len(b.formule) < 2:
        return []
    inizi, usate = [], set()
    for f in b.formule:
        sf = scheletro(f)
        scelta = max(((somiglianza(scheletro(r.testo), sf), k) for k, r in enumerate(righe) if k not in usate),
                     default=(0, None))
        if "&" in f or scelta[0] < MIN_SOMIGLIANZA or len(sf) < MIN_LETTERE_RIGA:
            inizi.append(None)
            continue
        usate.add(scelta[1])
        inizi.append(righe[scelta[1]])
    gruppi, primo = [], 0
    for i in range(1, len(b.formule) + 1):
        a, c = inizi[i - 1], inizi[i] if i < len(b.formule) else None
        continua = a and c and abs(c.x0 - a.x0) <= TOLLERANZA_COLONNA and c.y0 >= a.y1 - 0.3 * min(a.alta, c.alta)
        if not continua:
            if i - 1 > primo and all(inizi[primo:i]):
                gruppi.append((primo, i - 1))
            primo = i
    return gruppi


def sistema_dentro(blocchi, righe):
    """(blocchi, correzioni): il testo dei risultati sopra o sotto la cornice come negli appunti, e le formule scritte
    in colonna unite in una sola formula su più righe, che il template fa partire dallo stesso punto."""
    if not righe:
        return blocchi, []
    posti = assegna_righe(blocchi, righe)
    nuovi, correzioni = [], []
    for i, b in enumerate(blocchi):
        rr = posti.get(i, [])
        if b.tipo == "risultato" and b.testo.strip() and b.formule:
            posto = posto_del_testo(b, rr)
            if posto and posto != b._posto_testo:
                b = b.model_copy()
                b._posto_testo = posto
                correzioni.append((i, f"testo {posto}"))
        gruppi = formule_in_colonna(b, rr) if rr else []
        if gruppi:
            formule = list(b.formule)
            for primo, ultimo in reversed(gruppi):
                formule[primo:ultimo + 1] = [" \\ ".join(formule[primo:ultimo + 1])]
            posto = b._posto_testo
            b = b.model_copy(update={"formule": formule})
            b._posto_testo = posto
            correzioni.append((i, "formule in colonna"))
        nuovi.append(b)
    return nuovi, correzioni
