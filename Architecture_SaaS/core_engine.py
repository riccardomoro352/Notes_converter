import os 
import base64
import requests
import json
from datetime import datetime
import subprocess
import time
import uuid
import shutil
import pymupdf
import re
from google import genai  
from PIL import Image
from dotenv import load_dotenv

# SELF HEALING SETTING riga 290 circa

# Caricamento sicuro delle chiavi
load_dotenv()
MATHPIX_APP_ID = os.getenv("MATHPIX_APP_ID")
MATHPIX_APP_KEY = os.getenv("MATHPIX_APP_KEY")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

client = genai.Client(api_key=GEMINI_API_KEY)

# ==========================================
# FASE 1: RITAGLIO DEI DISEGNI
# ==========================================
def estrai_e_ritaglia_disegni(percorso_immagine, cartella_lavoro):
    img = Image.open(percorso_immagine)
    prompt = r"""
        Analizza questa pagina di appunti. Cerca ESCLUSIVAMENTE disegni, schizzi, grafici o diagrammi fatti a mano.
        IGNORA completamente il testo e le formule matematiche.
        Restituisci SOLO un array JSON contenente le coordinate dei disegni trovati. 
        Usa questo esatto formato, dove i valori sono normalizzati da 0 a 1000 (ymin, xmin, ymax, xmax):
        [
          {"box": [ymin, xmin, ymax, xmax]}
        ]
        Se non ci sono disegni, restituisci un array vuoto []. NON aggiungere testo, markdown o spiegazioni.
        """
    
    try:
        response = client.models.generate_content(model='gemini-3.8-flash', contents=[img, prompt])
        testo = response.text.strip().replace("```json", "").replace("```", "")
        dati = json.loads(testo)
    except Exception as e:
        print(f"⚠️ Nessun disegno o errore nel parsing: {e}")
        return []
        
    immagini_salvate = []
    width, height = img.size
    
    for i, item in enumerate(dati):
        box = item.get("box")
        if box and len(box) == 4:
            ymin, xmin, ymax, xmax = box
            left, top = max(0, (xmin / 1000.0) * width - 20), max(0, (ymin / 1000.0) * height - 20)
            right, bottom = min(width, (xmax / 1000.0) * width + 20), min(height, (ymax / 1000.0) * height + 20)
            
            # Salva l'immagine nella cartella isolata dell'utente
            nome_file = os.path.join(cartella_lavoro, f"disegno_{os.path.basename(percorso_immagine)}_{i+1}.png")
            img.crop((left, top, right, bottom)).save(nome_file)
            immagini_salvate.append(nome_file)
            
    return immagini_salvate

# ==========================================
# FASE 1.5: VETTORIALIZZAZIONE SVG
# ==========================================
def vettorializza_in_svg(lista_png):
    lista_svg = []
    prompt_svg = r"""
        Sei un esperto di grafica vettoriale e matematica. 
        Il tuo compito è convertire questo schizzo a mano in un codice vettoriale SVG pulito e professionale.
        REGOLE:
        1. Riproduci fedelmente assi, linee, curve, frecce e annotazioni presenti nello schizzo.
        2. Usa uno sfondo trasparente e tratti precisi (neri o colorati in base al senso logico del grafico).
        3. Includi SEMPRE l'attributo `xmlns="[http://www.w3.org/2000/svg](http://www.w3.org/2000/svg)"` e un attributo `viewBox` corretto nel tag di apertura `<svg>`.
        4. Restituisci ESCLUSIVAMENTE il codice sorgente XML/SVG puro. Niente testo, niente spiegazioni, niente markdown.
        """
    
    for png_file in lista_png:
        img = Image.open(png_file)
        try:
            response = client.models.generate_content(model='gemini-3.8-flash', contents=[img, prompt_svg])
            codice_svg = response.text.strip().replace("```xml", "").replace("```svg", "").replace("```", "")
            
            nome_svg = png_file.replace('.png', '.svg')
            with open(nome_svg, "w", encoding="utf-8") as f:
                f.write(codice_svg)
            lista_svg.append(nome_svg)
        except Exception as e:
            print(f"⚠️ Errore vettorializzazione, uso PNG. Errore: {e}")
            lista_svg.append(png_file)
            
    return lista_svg

# ==========================================
# FASE 2: MATHPIX
# ==========================================
def estrai_latex_da_mathpix(percorso_immagine):
    with open(percorso_immagine, "rb") as image_file:
        encoded_string = base64.b64encode(image_file.read()).decode('utf-8')
    
    headers = {"app_id": MATHPIX_APP_ID, "app_key": MATHPIX_APP_KEY, "Content-type": "application/json"}
    payload = {
        "src": "data:image/jpeg;base64," + encoded_string,
        "formats": ["text", "latex_styled"],
        "math_inline_delimiters": ["$", "$"],
        "math_display_delimiters": ["[", "]"]
    }
    
    for _ in range(3):
        try:
            response = requests.post("https://api.mathpix.com/v3/text", headers=headers, data=json.dumps(payload))
            if response.status_code == 503:
                time.sleep(5)
                continue
            response.raise_for_status()
            res = response.json()
            testo = res.get("latex_styled", res.get("text", ""))
            print(f"   ✅ Mathpix OK: estratti {len(testo)} caratteri.")
            return testo
        except Exception as e:
            time.sleep(3)
    return None

# ==========================================
# FASE 3: RICOSTRUZIONE LAYOUT E FONT SCALING DYNAMICO
# ==========================================
def converti_e_correggi_in_typst(testo_latex_sporco, percorso_immagine, file_grafici):
    img = Image.open(percorso_immagine)
    lista_grafici_str = ", ".join([os.path.basename(f) for f in file_grafici]) if file_grafici else "Nessuno"

    # 1. LETTURA DINAMICA DELLE REGOLE APPRESE
    regole_dinamiche = "- Nessuna regola specifica."
    file_regole = "regole_apprese.json"
    if os.path.exists(file_regole):
        try:
            with open(file_regole, "r", encoding="utf-8") as f:
                lista_regole = json.load(f)
                if lista_regole:
                    regole_dinamiche = "\n".join([f"- {r}" for r in lista_regole])
        except json.JSONDecodeError:
            pass

    prompt = rf"""
    Sei un brillante fisico teorico e un maestro di tipografia digitale Typst.
    Ti fornisco l'immagine originale della pagina di appunti e il testo/matematica grezza estratta da Mathpix.
    
    IL TUO COMPITO:
    1. Ricrea il LAYOUT: Guarda la foto. Riproduci fedelmente la struttura spaziale.
    2. INSERISCI I GRAFICI VETTORIALI: File disponibili: [{lista_grafici_str}]. Osserva la foto: nel punto esatto in cui si trova un disegno, usa il comando `#align(center)[#image("NOME_FILE.svg", width: 60%)]` associando il file SVG corretto.
    
    3. DIMENSIONAMENTO DINAMICO (FONT SCALING) - FONDAMENTALE:
    Devi stimare la densità della scrittura nella foto. Uno studente scrive molto largo rispetto a un font standard.
    - Se la scrittura è grande/ariosa, imposta un `text(size: 14pt)` o `16pt` e un `par(leading: 1.5em)`.
    - Se la scrittura è fitta, usa `12pt`.
    L'obiettivo è che il testo digitale riempia la pagina ESATTAMENTE come nella foto.

    REGOLE DI SINTASSI TYPST OBBLIGATORIE DA APPLICARE:
    - Usa l'indentazione o le parentesi per raggruppare i blocchi, Typst non usa le parentesi graffe `{{ }}` come LaTeX.
    - Per la notazione di Dirac bra-ket usa ESCLUSIVAMENTE le funzioni personalizzate che troverai nell'intestazione: `ket(...)`, `bra(...)` e `braket(..., ...)`. Esempio: `ket(psi(t))` invece di `|psi(t) rangle`. NON USARE angle.l, angle.r, langle, rangle o raw unicode.
    

    REGOLE APPRESE DAGLI ERRORI PASSATI (MASSIMA PRIORITÀ):
    {regole_dinamiche}

    REGOLA DI OUTPUT: RESTITUISCI ESCLUSIVAMENTE IL CODICE SORGENTE TYPST PURO.
    
    INTESTAZIONE DA INCLUDERE SEMPRE ALL'INIZIO DEL FILE (Sostituisci la 'X' coi tuoi valori stimati):
    #set page(paper: "a4", margin: 2cm)
    #set text(size: Xpt)
    #set par(justify: true, leading: Xem)
    
    // Definizioni per la meccanica quantistica
    #let ket(psi) = $|#psi ⟩$
    #let bra(psi) = $⟨ #psi|$
    #let braket(psi, phi) = $⟨ #psi | #phi ⟩$
    
    // --- FINE INTESTAZIONE ---
    
    TESTO GREZZO DA CORREGGERE:
    {testo_latex_sporco}
    """
    
    try:
        response = client.models.generate_content(model='gemini-3.8-flash', contents=[img, prompt])
        codice_grezzo = response.text.strip()
        
        # Estrazione con Regex per forzare il recupero del codice
        match = re.search(r'```(?:typst)?(.*?)```', codice_grezzo, re.DOTALL | re.IGNORECASE)
        codice_typst = match.group(1).strip() if match else codice_grezzo.strip()
            
        print(f"   ✅ Gemini OK: generati {len(codice_typst)} caratteri di codice Typst.")
        return codice_typst
    except Exception as e:
        print(f"❌ Errore Gemini Layout: {e}")
        return None

# ==========================================
# MEMORIA: SALVATAGGIO ERRORI (LOG)
# ==========================================
def salva_log_errore(errore_typst, codice_rotto, codice_riparato):
    file_log = "error_log.json"
    nuovo_log = {
        "timestamp": datetime.now().isoformat(),
        "errore": errore_typst.strip(),
        "rotto": codice_rotto,
        "riparato": codice_riparato,
        "processato": False # Ci servirà per la Parte 3
    }
    
    # Se il file esiste, lo legge. Altrimenti crea una lista vuota.
    if os.path.exists(file_log):
        with open(file_log, "r", encoding="utf-8") as f:
            try:
                logs = json.load(f)
            except json.JSONDecodeError:
                logs = []
    else:
        logs = []
        
    logs.append(nuovo_log)
    
    with open(file_log, "w", encoding="utf-8") as f:
        json.dump(logs, f, indent=4, ensure_ascii=False)


# ==========================================
# GENERAZIONE DOCUMENTO PRINCIPALE (GESTIONE MULTIPAGINA)
# ==========================================
def processa_documento(file_input):
    job_id = str(uuid.uuid4())[:8]
    cartella_lavoro = f"temp_job_{job_id}"
    os.makedirs(cartella_lavoro, exist_ok=True)
    
    print(f"🚀 Avvio elaborazione isolata [{job_id}] per: {file_input}")
    
    immagini_pagine = []
    
    if file_input.lower().endswith(".pdf"):
        doc = pymupdf.open(file_input)
        for num_pag in range(len(doc)):
            pagina = doc.load_page(num_pag)
            pix = pagina.get_pixmap(dpi=200)
            percorso_img = os.path.join(cartella_lavoro, f"pagina_{num_pag + 1}.png")
            pix.save(percorso_img)
            immagini_pagine.append(percorso_img)
        doc.close()
    else:
        percorso_img = os.path.join(cartella_lavoro, "pagina_1.png")
        shutil.copy(file_input, percorso_img)
        immagini_pagine.append(percorso_img)

    # Inizializziamo una stringa vuota! L'intestazione verrà fornita da Gemini per ogni singola pagina.
    codice_typst_totale = ""

    for num, img_path in enumerate(immagini_pagine):
        print(f"➡️  Elaborazione Pagina {num + 1}/{len(immagini_pagine)}...")
        
        png_ritagliati = estrai_e_ritaglia_disegni(img_path, cartella_lavoro)
        svg_finali = vettorializza_in_svg(png_ritagliati)
        testo_matematico = estrai_latex_da_mathpix(img_path)
        
        if testo_matematico:
            layout_pagina = converti_e_correggi_in_typst(testo_matematico, img_path, svg_finali)
            
            if layout_pagina:
                # Manteniamo la leggibilità dei commenti
                codice_typst_totale += f"// ==========================\n"
                codice_typst_totale += f"// --- INIZIO PAGINA {num + 1} ---\n"
                codice_typst_totale += f"// ==========================\n\n"
                
                codice_typst_totale += layout_pagina
                
                if num < len(immagini_pagine) - 1:
                    codice_typst_totale += "\n\n#pagebreak()\n\n"
            else:
                print(f"⚠️ Errore critico: layout_pagina vuoto per la pagina {num + 1}")

    file_typst = os.path.join(cartella_lavoro, "documento_finale.typ")
    with open(file_typst, "w", encoding="utf-8") as f:
        f.write(codice_typst_totale)
        
    print(f"\n ⚙️ Compilazione PDF in corso (File typst di {len(codice_typst_totale)} caratteri)...")
    if len(codice_typst_totale) == 0:
         print("❌ ERRORE CRITICO: Il file Typst è completamente vuoto. Nessuna compilazione possibile.")
         return None
    
    USA_SELF_HEALING = True  # Imposta a True per riattivare la riparazione automatica AI
    errore_precedente = ""
    contatore_stesso_errore = 0
    controllo_visivo_effettuato = False
    pagine_attese = len(immagini_pagine)
    
    for step in range(10):
        print(f"   ▶️ Compilazione (Step {step + 1})...")
        try:
            subprocess.run(
                ["typst", "compile", "documento_finale.typ"], 
                check=True, 
                cwd=cartella_lavoro, 
                capture_output=True, 
                text=True
            )
            
            pdf_finale = os.path.join(cartella_lavoro, "documento_finale.pdf")

            # ==========================================
            # VISUAL SELF-HEALING (Eseguito MAX 1 VOLTA)
            # ==========================================
            if not USA_SELF_HEALING or controllo_visivo_effettuato:
                print(f"🎉 Job [{job_id}] completato! PDF pronto in: {pdf_finale}")
                return pdf_finale

            controllo_visivo_effettuato = True
            print("   👁️ Avvio il controllo visivo (1/1)...")

            with open(file_typst, "r", encoding="utf-8") as f:
                codice_attuale = f.read()

            # Il blocco `with` chiude subito il PDF evitando blocchi di scrittura su Windows
            with pymupdf.open(pdf_finale) as doc_pdf:
                num_pagine = doc_pdf.page_count
                if num_pagine <= pagine_attese:
                    pix = doc_pdf[0].get_pixmap(dpi=150)
                    path_immagine_pdf = os.path.join(cartella_lavoro, "render_controllo.png")
                    pix.save(path_immagine_pdf)

            try:
                if num_pagine > pagine_attese:
                    print(f"   ⚠️ ERRORE VISIVO: {num_pagine} pagine generate invece di {pagine_attese}. Ricalibro spazi e font...")
                    prompt_visivo = f"""
                    Il seguente codice Typst ha generato {num_pagine} pagine invece di {pagine_attese}.
                    COMPITO OBBLIGATORIO: Riduci `text(size: ...)`, `par(leading: ...)` e le spaziature verticali `#v(...)` per far stare tutto in {pagine_attese} pagina/e senza tagliare alcun testo.
                    RESTITUISCI ESCLUSIVAMENTE IL CODICE TYPST CORRETTO.

                    CODICE ATTUALE:
                    {codice_attuale}
                    """
                    contenuti_visivi = [prompt_visivo]
                else:
                    print("   ⚖️ Confronto visivo tra originale e PDF generato...")
                    img_originale_obj = Image.open(percorso_img)
                    img_generata_obj = Image.open(path_immagine_pdf)
                    prompt_visivo = f"""
                    Agisci da revisore tipografico. Ti fornisco:
                    1. La fotografia originale degli appunti.
                    2. Il render del PDF appena generato.
                    3. Il codice sorgente Typst attuale.

                    Confronta le due immagini cercando solo difetti strutturali:
                    - Testo o formule tagliati fuori dai margini della pagina.
                    - Riquadri, evidenziazioni o colori della penna mancanti.
                    - Frecce o annotazioni posizionate nel punto sbagliato.
                    - Frasi a capo nel punto errato o compresse dentro matrici matematiche.

                    Se il PDF è già ben impaginato e fedele, rispondi ESCLUSIVAMENTE con la parola: APPROVATO.
                    Se servono correzioni, modifica il CODICE ATTUALE qui sotto (senza far sforare il documento in una nuova pagina) e restituisci ESCLUSIVAMENTE il codice Typst completo e corretto. Niente spiegazioni.

                    CODICE ATTUALE:
                    {codice_attuale}
                    """
                    contenuti_visivi = [prompt_visivo, img_originale_obj, img_generata_obj]

                risposta_visiva = client.models.generate_content(
                    model='gemini-3.8-flash',
                    contents=contenuti_visivi
                )
                giudizio = risposta_visiva.text.strip()

                if "APPROVATO" in giudizio.upper() and len(giudizio) < 20:
                    print(f"🎉 Job [{job_id}] completato e approvato visivamente! PDF pronto in: {pdf_finale}")
                    return pdf_finale

                print("   🛠️ Applico la ricalibrazione visiva e ricompilo...")
                match = re.search(r'```(?:typst)?(.*?)```', giudizio, re.DOTALL | re.IGNORECASE)
                codice_ricalibrato = match.group(1).strip() if match else giudizio

                with open(file_typst, "w", encoding="utf-8") as f:
                    f.write(codice_ricalibrato)
                continue

            except Exception as ex:
                print(f"   ⚠️ Errore nel controllo visivo (procedo col PDF attuale): {ex}")
                return pdf_finale
            
        except subprocess.CalledProcessError as e:
            errore_typst = (e.stderr if e.stderr else "") + (e.stdout if e.stdout else "")

            errore_pulito = errore_typst.strip()
            if errore_pulito == errore_precedente:
                contatore_stesso_errore += 1
            else:
                errore_precedente = errore_pulito
                contatore_stesso_errore = 1

            if USA_SELF_HEALING and contatore_stesso_errore <= 2:
                print("   🛠️ Avvio il Self-Healing Loop: Chiedo a Gemini di riparare il codice...")
                
                with open(file_typst, "r", encoding="utf-8") as f:
                    codice_rotto = f.read()
                
                prompt_riparazione = f"""
                Sei un programmatore Typst esperto. Il mio codice Typst ha generato questo errore fatale:
                {errore_typst}
                
                Ecco il codice completo:
                {codice_rotto}
                
                COMPITO: 
                Trova la riga che ha causato l'errore e correggila. Mantieni tutto il resto identico.
                RESTITUISCI SOLO ED ESCLUSIVAMENTE IL CODICE TYPST RIPARATO. NESSUNA SPIEGAZIONE.
                """
                
                try:
                    risposta_fix = client.models.generate_content(
                        model='gemini-3.8-flash', 
                        contents=[prompt_riparazione]
                    )
                    codice_riparato = risposta_fix.text.strip()
                    
                    # Estrazione Regex per ignorare eventuali chiacchiere dell'IA
                    match = re.search(r'```(?:typst)?(.*?)```', codice_riparato, re.DOTALL | re.IGNORECASE)
                    if match:
                        codice_riparato = match.group(1).strip()
                        
                    # Sovrascrive il file buggato con la versione curata
                    with open(file_typst, "w", encoding="utf-8") as f:
                        f.write(codice_riparato)
                        
                    # SALVA L'ERRORE NEL DATABASE
                    salva_log_errore(errore_typst, codice_rotto, codice_riparato)
                    
                    print("   ✅ Codice riparato e salvato nel Database Log. Riavvio il compilatore...")
                    
                except Exception as ex:
                    print(f"   ❌ Impossibile chiamare l'IA per l'auto-correzione: {ex}")
                    break # Interrompe il loop se le API di Gemini falliscono
            else:
                motivo = "Self-Healing disattivato" if not USA_SELF_HEALING else "Stesso errore ripetuto più di 2 volte"
                print(f"\n❌ Compilazione fallita ({motivo}). Copia l'errore per la risoluzione manuale.")
                print(f"👇 COPIA QUESTO ERRORE PER LA RISOLUZIONE MANUALE 👇\n{'-'*50}\n{errore_pulito}\n{'-'*50}")
                return None

# ==========================================
# ESECUZIONE TEST LOCALE
# ==========================================
if __name__ == "__main__":
    file_test = os.path.join("test_inputs", "prova8.png")
    if os.path.exists(file_test):
        processa_documento(file_test)
    else:
        print(f"❌ File '{file_test}' non trovato.")