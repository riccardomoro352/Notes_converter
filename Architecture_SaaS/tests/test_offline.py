"""Modalità offline: con NOTES_OFFLINE=1 nessun servizio a pagamento; senza, tutto come prima.

Nessuna chiamata di rete e nessuna lettura di .env: ogni scenario gira in un processo a parte con il client Gemini e
load_dotenv sostituiti da finti, così si controlla anche COSA verrebbe creato. core_engine.py non viene importato:
la funzione di Mathpix viene presa dal sorgente ed eseguita da sola, con una cache finta.

Uso (dalla cartella Architecture_SaaS):  python -m unittest tests.test_offline -v
"""

import ast
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent

# Eseguito in un processo nuovo: sostituisce client e dotenv PRIMA di importare comune, poi stampa cosa è successo.
PREAMBOLO = textwrap.dedent(f"""
    import json, sys
    sys.path.insert(0, {str(BASE)!r})
    import dotenv
    from google import genai
    esito = {{"dotenv": [], "client": []}}
    dotenv.load_dotenv = lambda *a, **k: esito["dotenv"].append([str(x) for x in a])
    class FintoClient:
        def __init__(self, **k):
            esito["client"].append(sorted(k))
    genai.Client = FintoClient
""")


def esegui(codice, notes_offline=None):
    env = {k: v for k, v in os.environ.items() if k != "NOTES_OFFLINE"}
    if notes_offline is not None:
        env["NOTES_OFFLINE"] = notes_offline
    r = subprocess.run([sys.executable, "-c", PREAMBOLO + textwrap.dedent(codice) + "\nprint(json.dumps(esito))"],
                       capture_output=True, text=True, env=env, cwd=BASE, timeout=120)
    if r.returncode:
        raise AssertionError(f"processo fallito:\n{r.stderr}")
    return json.loads(r.stdout.strip().splitlines()[-1])


PROVA_OFFLINE = """
    import comune
    def solleva(f):
        try:
            f()
        except comune.ErroreModalitaOffline as e:
            return str(e)
        return None
    esito["offline"] = comune.modalita_offline()
    esito["crea_client"] = solleva(comune.crea_client_gemini)
    esito["usa_client"] = solleva(lambda: comune.client.models.generate_content)
    esito["chiedi_gemini"] = solleva(lambda: comune.chiedi_gemini("prova", ["x"], "s", None))
    esito["mathpix"] = solleva(lambda: comune.vieta_se_offline("Mathpix"))
"""


class Offline(unittest.TestCase):
    def controlla_offline(self, esito):
        self.assertTrue(esito["offline"])
        self.assertEqual(esito["client"], [], "in offline il client Gemini non va mai creato")
        self.assertEqual(esito["dotenv"], [], "in offline .env non va letto")
        for chiave in ("crea_client", "usa_client", "chiedi_gemini", "mathpix"):
            self.assertIsNotNone(esito[chiave], f"{chiave}: nessuna ErroreModalitaOffline")
            self.assertIn("NOTES_OFFLINE=1", esito[chiave])

    def test_variabile_attiva(self):
        self.controlla_offline(esegui(PROVA_OFFLINE, notes_offline="1"))

    def test_pacchetto_strumenti_revisione(self):
        # Il pacchetto attiva la modalità da solo, anche se la variabile valeva altro.
        self.controlla_offline(esegui("import strumenti_revisione\n" + textwrap.dedent(PROVA_OFFLINE), notes_offline="0"))

    def test_pacchetto_dopo_comune_online(self):
        esito = esegui("""
            import comune
            try:
                import strumenti_revisione
                esito["rifiutato"] = False
            except ImportError:
                esito["rifiutato"] = True
        """)
        self.assertTrue(esito["rifiutato"], "dopo comune online il pacchetto deve rifiutarsi")


PROVA_ONLINE = """
    import comune
    esito["offline"] = comune.modalita_offline()
    esito["tipo_client"] = type(comune.client).__name__
    esito["percorso_env"] = str(comune.BASE_DIR / ".env")
    comune.vieta_se_offline("Mathpix")   # non deve sollevare
    comune.crea_client_gemini()          # crea un secondo client (finto)
"""


class Online(unittest.TestCase):
    def controlla_online(self, esito):
        self.assertFalse(esito["offline"])
        self.assertEqual(esito["dotenv"], [[esito["percorso_env"]]], ".env va caricato una volta, come prima")
        self.assertEqual(esito["tipo_client"], "FintoClient", "il client va creato all'import, come prima")
        self.assertEqual(esito["client"], [["api_key", "http_options"]] * 2)

    def test_senza_variabile(self):
        self.controlla_online(esegui(PROVA_ONLINE))

    def test_variabile_diversa_da_1(self):
        self.controlla_online(esegui(PROVA_ONLINE, notes_offline="0"))


# ==========================================
# MATHPIX: in offline solo la cache
# ==========================================
def funzione_mathpix(offline):
    """estrai_testo_mathpix presa dal sorgente di core_engine (senza importarlo), con dipendenze finte."""
    sorgente = (BASE / "core_engine.py").read_text(encoding="utf-8")
    nodo = next(n for n in ast.parse(sorgente).body
                if isinstance(n, ast.FunctionDef) and n.name == "estrai_testo_mathpix")
    import hashlib

    class ErroreModalitaOffline(RuntimeError):
        pass

    def vieta_se_offline(servizio):
        if offline:
            raise ErroreModalitaOffline(servizio)

    class Requests:
        chiamate = 0

        @classmethod
        def post(cls, *a, **k):
            cls.chiamate += 1
            raise AssertionError("richiesta a Mathpix in un test")

    cache = Path(tempfile.mkdtemp())
    ns = {"hashlib": hashlib, "json": json, "log": __import__("logging").getLogger("test"),
          "CARTELLA_CACHE_MATHPIX": cache, "RILEGGI_SENZA_GEOMETRIA": True,
          "modalita_offline": lambda: offline, "vieta_se_offline": vieta_se_offline, "requests": Requests}
    exec(ast.get_source_segment(sorgente, nodo), ns)
    return ns["estrai_testo_mathpix"], cache, ErroreModalitaOffline, Requests


class MathpixOffline(unittest.TestCase):
    def pagina(self, cartella, contenuto=b"pagina finta"):
        p = Path(cartella) / "pagina_1.png"
        p.write_bytes(contenuto)
        return p

    def test_in_cache_con_righe(self):
        estrai, cache, _, req = funzione_mathpix(offline=True)
        p = self.pagina(cache)
        import hashlib
        h = hashlib.sha256(p.read_bytes()).hexdigest()
        (cache / f"{h}.txt").write_text("testo", encoding="utf-8")
        (cache / f"{h}.righe.json").write_text('{"line_data": []}', encoding="utf-8")
        self.assertEqual(estrai(p, "[t]"), ("testo", {"line_data": []}))
        self.assertEqual(req.chiamate, 0)

    def test_in_cache_senza_righe_non_rilegge(self):
        estrai, cache, _, req = funzione_mathpix(offline=True)
        p = self.pagina(cache)
        import hashlib
        (cache / f"{hashlib.sha256(p.read_bytes()).hexdigest()}.txt").write_text("testo", encoding="utf-8")
        self.assertEqual(estrai(p, "[t]"), ("testo", None))
        self.assertEqual(req.chiamate, 0)

    def test_fuori_cache_solleva(self):
        estrai, cache, Errore, req = funzione_mathpix(offline=True)
        with self.assertRaises(Errore):
            estrai(self.pagina(cache), "[t]")
        self.assertEqual(req.chiamate, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
