import os
import json
from google import genai
from dotenv import load_dotenv

# Caricamento delle chiavi sicure
cartella_script = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(cartella_script, ".env"))

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
client = genai.Client(api_key=GEMINI_API_KEY)

FILE_LOG = "error_log.json"
FILE_REGOLE = "regole_apprese.json"

def sintetizza_regole():
    print("🧠 Avvio il Sintetizzatore di Memoria...")
    
    if not os.path.exists(FILE_LOG):
        print("📂 Nessun log di errore trovato. L'IA non ha ancora sbagliato nulla!")
        return

    # 1. Carica i Log e le Regole esistenti
    with open(FILE_LOG, "r", encoding="utf-8") as f:
        logs = json.load(f)
        
    if os.path.exists(FILE_REGOLE):
        with open(FILE_REGOLE, "r", encoding="utf-8") as f:
            regole_salvate = json.load(f)
    else:
        regole_salvate = []

    nuove_regole = 0

    # 2. Analizza solo i log NON ANCORA PROCESSATI
    for log in logs:
        if not log.get("processato", False):
            print(f"\n🔍 Analizzo Errore del {log['timestamp'][:16]}...")
            
            prompt_sintesi = f"""
            Sei un Senior Typst Engineer. Analizza questo errore passato e la sua risoluzione.
            
            ERRORE GENERATO:
            {log['errore']}
            
            CODICE ROTTO:
            {log['rotto']}
            
            CODICE RIPARATO:
            {log['riparato']}
            
            COMPITO:
            Estrai un'unica, sintetica regola da inserire nel prompt di un'intelligenza artificiale affinché non ripeta MAI PIÙ questo errore in futuro.
            ESEMPI DI STILE: 
            - "In Typst non usare la variabile inesistente phantom, usa hide() per nascondere il testo."
            - "La funzione mat() non accetta stringhe come 'sigma:' nei parametri; scrivi le etichette fuori dalla matrice."
            
            RESTITUISCI ESCLUSIVAMENTE LA FRASE DELLA REGOLA. Niente markdown, niente chiacchiere.
            """
            
            try:
                response = client.models.generate_content(model='gemini-3.8-flash', contents=[prompt_sintesi])
                regola_estratta = response.text.strip()
                
                # Salviamo la regola e marchiamo il log come processato
                if regola_estratta not in regole_salvate:
                    regole_salvate.append(regola_estratta)
                    print(f"   💡 Nuova regola appresa: {regola_estratta}")
                    nuove_regole += 1
                
                log["processato"] = True
                
            except Exception as e:
                print(f"   ❌ Errore API durante la sintesi: {e}")

    # 3. Salva i risultati nei rispettivi file
    with open(FILE_LOG, "w", encoding="utf-8") as f:
        json.dump(logs, f, indent=4, ensure_ascii=False)
        
    with open(FILE_REGOLE, "w", encoding="utf-8") as f:
        json.dump(regole_salvate, f, indent=4, ensure_ascii=False)
        
    print(f"\n✅ Addestramento completato. {nuove_regole} nuove regole estratte e salvate nel database delle regole.")

if __name__ == "__main__":
    sintetizza_regole()