"""Strumenti per rivedere i job già elaborati con Claude Code, senza servizi a pagamento.

Ogni script di questo pacchetto è offline per costruzione: NOTES_OFFLINE=1 viene impostato qui, prima che venga
importato qualunque modulo del progetto. Gemini non viene mai creato e Mathpix si legge solo dalla cache (vedi
comune.py). Da lanciare dalla cartella Architecture_SaaS con:  python -m strumenti_revisione.<script>
"""

import os
import sys

os.environ["NOTES_OFFLINE"] = "1"  # anche se valeva altro: qui dentro non si paga

# Se comune.py fosse già stato importato in modalità normale, il client Gemini vero esisterebbe già.
_comune = sys.modules.get("comune")
if _comune is not None and not isinstance(getattr(_comune, "client", None), getattr(_comune, "_ClientOffline", ())):
    raise ImportError("strumenti_revisione va importato prima di qualunque modulo del progetto: "
                      "comune.py è già stato caricato con il client Gemini attivo.")
