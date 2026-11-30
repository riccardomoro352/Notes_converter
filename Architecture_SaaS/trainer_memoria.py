"""Impara dagli errori di compilazione registrati da core_engine.py.

Per ogni lotto di errori Gemini propone:
  - correzioni meccaniche (regex -> sostituzione): vengono VERIFICATE ricompilando con Typst
    i casi del log; se passano finiscono in correzioni_apprese.json e si applicano sempre,
    a costo zero. Se non passano si ripiega sulla loro regola testuale alternativa.
  - regole testuali (regole_apprese.json) per gli errori non meccanici, con parole chiave:
    core_engine le manda solo alle chiamate in cui sono pertinenti (vedi memoria_regole.py).

Uso:
  python trainer_memoria.py              analizza i log non ancora processati
                                         (1 chiamata Gemini ogni LOG_PER_CHIAMATA log)
  python trainer_memoria.py --consolida  unisce/deduplica le regole, toglie quelle già coperte
                                         dalle correzioni automatiche e rivede le parole chiave
                                         (fa un backup)
"""

import argparse
import json
import re
import shutil

from pydantic import BaseModel

from comune import CARTELLA_OUTPUT, FILE_LOG, carica_prompt, chiedi_gemini, configura_log, log
from correzioni_typst import (
    aggiungi_correzione_appresa, descrivi_correzioni, pattern_appresi, verifica_correzione,
)
from costi import nuova_run
from memoria_regole import FILE_REGOLE, Regola, carica_regole, salva_regole

LOG_PER_CHIAMATA = 15          # log inviati in un'unica richiesta
MAX_CARATTERI_CODICE = 2500    # i log vecchi contengono l'intero documento: basta il contesto dell'errore
RAGGIO_CONTESTO = 10           # righe attorno all'errore quando il codice va accorciato
SOGLIA_PROMOZIONE = 3          # errori ricomparsi dopo la creazione di una regola specifica -> diventa generale
MAX_LOG_CONSERVATI = 300       # i log già processati più vecchi vengono scartati oltre questa soglia

PROMPT_ESTRAZIONE = carica_prompt("trainer_estrazione")
PROMPT_CONSOLIDAMENTO = carica_prompt("trainer_consolidamento")


# ==========================================
# SCHEMI DI OUTPUT STRUTTURATO
# ==========================================
class RegolaProposta(BaseModel):
    testo: str
    parole_chiave: list[str]  # token letterali che rendono la regola pertinente
    generale: bool            # True solo se vale per quasi ogni pagina


class CorrezioneProposta(BaseModel):
    pattern: str                           # regex Python che trova SOLO il costrutto errato
    sostituzione: str                      # testo sostitutivo (\1, \2... per i gruppi)
    descrizione: str                       # es. "matrix( -> mat("
    regola_alternativa: RegolaProposta     # usata se la verifica scarta la correzione


class RisultatoAnalisi(BaseModel):
    regole: list[RegolaProposta]
    correzioni: list[CorrezioneProposta]


class ElencoRegole(BaseModel):
    regole: list[RegolaProposta]


# ==========================================
# UTILITÀ
# ==========================================
def leggi_json(percorso, default):
    try:
        return json.loads(percorso.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def scrivi_json(percorso, dati):
    percorso.write_text(json.dumps(dati, indent=4, ensure_ascii=False), encoding="utf-8")


def elenco_regole(regole):
    """Regole con le loro parole chiave, come contesto per Gemini."""
    if not regole:
        return "- (nessuna)"
    return "\n".join(
        f"- {'[GENERALE] ' if r.generale else ''}{r.testo}  (parole chiave: {', '.join(r.parole_chiave) or '-'})"
        for r in regole
    )


def a_regola(proposta):
    return Regola(proposta.testo.strip(), [k for k in proposta.parole_chiave if k.strip()], proposta.generale)


def aggiungi_regola(regole, proposta, etichetta="💡 Nuova regola"):
    """Aggiunge la regola se non è vuota né già presente. Restituisce 1 se aggiunta."""
    nuova = a_regola(proposta)
    if not nuova.testo or any(r.testo == nuova.testo for r in regole):
        return 0
    regole.append(nuova)
    tipo = "generale" if nuova.generale else f"parole chiave: {', '.join(nuova.parole_chiave) or '-'}"
    log.info(f"   {etichetta} ({tipo}): {nuova.testo}")
    return 1


# ==========================================
# PREPARAZIONE DEI LOG E DELLA VERIFICA
# ==========================================
def accorcia_codice(codice, errore):
    """Per i log vecchi (documento intero) tiene solo le righe attorno all'errore."""
    if len(codice) <= MAX_CARATTERI_CODICE:
        return codice
    m = re.search(r"\.typ:(\d+):\d+", errore)
    righe = codice.split("\n")
    if m and int(m.group(1)) <= len(righe):
        i = int(m.group(1)) - 1
        codice = "\n".join(righe[max(0, i - RAGGIO_CONTESTO):i + RAGGIO_CONTESTO + 1])
    return codice[:MAX_CARATTERI_CODICE]


def formatta_log(numero, voce):
    errore = voce.get("errore", "")
    return (f"### ERRORE {numero}\n{errore}\n\n"
            f"CODICE ROTTO:\n{accorcia_codice(voce.get('rotto', ''), errore)}\n\n"
            f"CODICE RIPARATO:\n{accorcia_codice(voce.get('riparato', ''), errore)}")


def casi_verificabili(logs):
    """(sorgente completo, errore) dei log su cui si può ricompilare una correzione."""
    casi = []
    for voce in logs:
        sorgente = voce.get("sorgente")
        if not sorgente and "#set page" in voce.get("rotto", ""):
            sorgente = voce["rotto"]  # log vecchi: "rotto" conteneva l'intero documento
        if sorgente and voce.get("errore"):
            casi.append((sorgente, voce["errore"]))
    return casi


def corpus_valido():
    """Sorgenti Typst che hanno compilato davvero (il PDF è più recente del .typ)."""
    testi = []
    for typ in CARTELLA_OUTPUT.glob("temp_job_*/*.typ"):
        pdf = typ.with_suffix(".pdf")
        if pdf.exists() and pdf.stat().st_mtime >= typ.stat().st_mtime:
            testi.append(typ.read_text(encoding="utf-8", errors="replace"))
    return testi


def valuta_correzione(proposta, casi, corpus, regole):
    """Verifica una correzione proposta; se è sicura la attiva, altrimenti usa la regola alternativa.

    Restituisce (correzioni attivate, regole aggiunte).
    """
    if proposta.pattern in pattern_appresi():
        return 0, 0
    ammessa, motivo = verifica_correzione(proposta.pattern, proposta.sostituzione, casi, corpus)
    if ammessa:
        aggiungi_correzione_appresa(proposta.pattern, proposta.sostituzione, proposta.descrizione, motivo)
        log.info(f"   🔧 Correzione verificata e attivata: {proposta.descrizione} ({motivo})")
        return 1, 0
    log.info(f"   ✖️ Correzione scartata: {proposta.descrizione} ({motivo})")
    return 0, aggiungi_regola(regole, proposta.regola_alternativa, "💡 Uso la regola alternativa")


def promuovi_regole_insufficienti(regole, logs):
    """Una regola specifica il cui errore continua a ripresentarsi non basta in riparazione:
    la promuovo a generale, così arriva anche al layout e previene l'errore a monte."""
    promosse = 0
    for regola in regole:
        if regola.generale or not regola.parole_chiave:
            continue
        ricadute = sum(
            1 for voce in logs
            if voce.get("timestamp", "") > regola.creata
            and any(k in voce.get("errore", "") + voce.get("rotto", "") for k in regola.parole_chiave)
        )
        if ricadute >= SOGLIA_PROMOZIONE:
            regola.generale = True
            promosse += 1
            log.info(f"   ⬆️ Regola promossa a generale ({ricadute} errori dopo la sua creazione): {regola.testo}")
    return promosse


def sfoltisci_log(logs):
    """Tiene al massimo MAX_LOG_CONSERVATI voci, scartando le processate più vecchie."""
    eccesso = len(logs) - MAX_LOG_CONSERVATI
    if eccesso <= 0:
        return logs
    tenuti, scartati = [], 0
    for voce in logs:  # in ordine cronologico
        if scartati < eccesso and voce.get("processato"):
            scartati += 1
            continue
        tenuti.append(voce)
    return tenuti


def conta_log_da_processare():
    return sum(1 for voce in leggi_json(FILE_LOG, []) if not voce.get("processato", False))


# ==========================================
# ESTRAZIONE DELLE REGOLE
# ==========================================
def estrai_regole():
    log.info("🧠 Avvio il Sintetizzatore di Memoria...")
    logs = leggi_json(FILE_LOG, [])
    da_processare = [voce for voce in logs if not voce.get("processato", False)]
    if not da_processare:
        log.info(f"📂 Nessun errore nuovo da analizzare in {FILE_LOG.name}.")
        return

    regole = carica_regole()
    casi, corpus = casi_verificabili(logs), corpus_valido()
    nuove, attivate = 0, 0
    log.info(f"🔍 {len(da_processare)} errori da analizzare, in lotti da {LOG_PER_CHIAMATA} "
             f"({len(casi)} casi ricompilabili, {len(corpus)} sorgenti validi per la verifica).")

    for inizio in range(0, len(da_processare), LOG_PER_CHIAMATA):
        lotto = da_processare[inizio:inizio + LOG_PER_CHIAMATA]
        # Parte stabile prima (regole + correzioni), errori dopo: prefisso riutilizzabile dalla cache.
        contesto = (f"REGOLE GIÀ PRESENTI:\n{elenco_regole(regole)}\n\n"
                    f"CORREZIONI GIÀ AUTOMATICHE NEL CODICE:\n{descrivi_correzioni()}")
        errori = "\n\n".join(formatta_log(i + 1, voce) for i, voce in enumerate(lotto))
        try:
            risposta = chiedi_gemini("trainer", [contesto, errori], PROMPT_ESTRAZIONE, RisultatoAnalisi)
        except Exception as e:
            log.error(f"   ❌ Errore API sul lotto {inizio // LOG_PER_CHIAMATA + 1}, lo riprovo al prossimo avvio: {e}")
            continue

        for proposta in risposta.correzioni:
            attivata, aggiunta = valuta_correzione(proposta, casi, corpus, regole)
            attivate += attivata
            nuove += aggiunta
        for proposta in risposta.regole:
            nuove += aggiungi_regola(regole, proposta)
        for voce in lotto:
            voce["processato"] = True

        # Salvo dopo ogni lotto: se un lotto successivo fallisce, questo non va ripetuto.
        salva_regole(regole)
        scrivi_json(FILE_LOG, logs)

    promosse = promuovi_regole_insufficienti(regole, logs)
    salva_regole(regole)
    scrivi_json(FILE_LOG, sfoltisci_log(logs))
    log.info(f"\n✅ Addestramento completato: {attivate} correzioni automatiche attivate, "
             f"{nuove} nuove regole, {promosse} promosse a generali ({len(regole)} in totale).")


# ==========================================
# CONSOLIDAMENTO DELLE REGOLE
# ==========================================
def consolida_regole():
    regole = carica_regole()
    if not regole:
        log.info("📂 Nessuna regola da consolidare.")
        return

    log.info(f"🧹 Consolido {len(regole)} regole...")
    richiesta = (f"CORREZIONI GIÀ AUTOMATICHE NEL CODICE:\n{descrivi_correzioni()}\n\n"
                 f"REGOLE ATTUALI:\n{elenco_regole(regole)}")
    risposta = chiedi_gemini("consolidamento", [richiesta], PROMPT_CONSOLIDAMENTO, ElencoRegole)
    consolidate = [a_regola(p) for p in risposta.regole if p.testo.strip()]
    if not consolidate:
        log.error("❌ Risposta vuota, regole lasciate invariate.")
        return

    backup = FILE_REGOLE.with_suffix(".bak.json")
    shutil.copy(FILE_REGOLE, backup)
    salva_regole(consolidate)
    generali = sum(r.generale for r in consolidate)
    log.info(f"✅ Regole: {len(regole)} -> {len(consolidate)} ({generali} generali). "
             f"Backup della versione precedente: {backup.name}")
    log.info(elenco_regole(consolidate))


if __name__ == "__main__":
    configura_log()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--consolida", action="store_true", help="unisce e deduplica le regole esistenti")
    consolida = parser.parse_args().consolida
    with nuova_run() as costi:
        try:
            consolida_regole() if consolida else estrai_regole()
        finally:
            if costi.fasi:
                log.info(costi.riepilogo())
                costi.salva("consolidamento" if consolida else "trainer")
