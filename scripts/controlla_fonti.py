"""Controlla che gli indirizzi citati nelle fonti (campo `fonti` dei JSON in Data) esistano ancora.

Uso:  python -I scripts/controlla_fonti.py                    tutte le fonti
      python -I scripts/controlla_fonti.py --solo wikipedia   solo gli indirizzi che contengono il testo
      python -I scripts/controlla_fonti.py --csv esito.csv    salva anche l'elenco completo
      python -I scripts/controlla_fonti.py --contenuti        controlla anche i testi (vedi sotto)

Non modifica le schede. Esiti:
  ROTTO       pagina inesistente (404, 410) o non più pubblica (401), dominio sparito o pagina che dice "non trovata"
  SOSPETTO    risponde, ma rimanda alla home o a un altro sito: il contenuto può non esserci più
  INCERTO     il sito rifiuta i programmi (403, 429 e a volte anche 5xx), è in errore o non risponde:
              aprirlo dal browser prima di cambiare la fonte
  OK          la pagina c'è (eventuali avvisi, per esempio sul certificato, sono nella nota)
Codice di uscita: 1 se c'è almeno un indirizzo ROTTO, altrimenti 0.

Con --contenuti legge anche il testo delle pagine citate e, per ogni scheda, cerca nelle sue fonti
gli anni e i numeri scritti nei testi che vanno documentati (cenno_storico delle escursioni,
testo_html di luoghi e guide, senza gli elenchi delle uscite di Luca e senza la sezione "Da sapere"). Le quote seguite da "metri"
valgono con 10 metri di tolleranza; la quota di un luogo si confronta anche con il suo punto
OpenStreetMap (campo "osm" della scheda), anche se non è tra le fonti. Segnala:
  NON TROVATO    un anno o un numero che nessuna fonte della scheda riporta: controllare il testo
  quote GPS      quote dei luoghi che OpenStreetMap non ha: vengono dalla traccia di Luca, solo contate
  verificati     numeri controllati a mano e segnati in docs/fonti-verificate.csv: solo contati
                 (aggiungere lì una riga per ogni dato verificato su una fonte che il programma non legge)
  FONTI NON LETTE la scheda ha numeri da verificare ma nessuna fonte leggibile (PDF, siti che rifiutano)
È un aiuto, non un giudizio: un numero trovato non prova che la frase sia giusta, e un numero
assente può essere scritto in altro modo (per esempio "XIII secolo"). Le frasi senza numeri
(nomi, leggende, descrizioni) vanno rilette a mano confrontandole con le fonti.

Dura circa un minuto: siti diversi vanno in parallelo, allo stesso sito al massimo 3 richieste insieme.
"""
import argparse
import csv
import glob
import html
import http.client
import json
import os
import re
import socket
import ssl
import sys
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, urlsplit, urlunsplit

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
DATA = os.path.join(ROOT, "Escursioni.Web", "Data")
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; controllo-link/1.0)",
    "Accept": "text/html,application/xhtml+xml,application/pdf,*/*;q=0.8",
    "Accept-Language": "it,en;q=0.7",
}
TIMEOUT = 12
CORSIE = 3         # richieste contemporanee allo stesso sito, al massimo
PAUSA = 0.3        # secondi tra due richieste della stessa corsia
PAUSA_RITENTA = 5  # secondi prima del secondo tentativo
LIMITE_TESTO = 3_000_000  # byte letti da ogni pagina per il controllo dei contenuti
TESTI = {}
LEGGI_TESTI = False  # url -> testo semplice della pagina (solo con --contenuti)
NON_TROVATA = re.compile(
    r"\b404\b|not found|pagina non (?:è stata )?trovata|pagina inesistente|pagina non esiste", re.I)


def raccogli():
    """{url: [(file, titolo), ...]} per ogni fonte, a qualunque livello del JSON."""
    trovate = defaultdict(list)

    def visita(nodo, nome):
        if isinstance(nodo, dict):
            for chiave, valore in nodo.items():
                if chiave == "fonti" and isinstance(valore, list):
                    for f in valore:
                        trovate[(f.get("url") or "").strip()].append((nome, f.get("titolo") or ""))
                else:
                    visita(valore, nome)
        elif isinstance(nodo, list):
            for x in nodo:
                visita(x, nome)

    for path in sorted(glob.glob(os.path.join(DATA, "**", "*.json"), recursive=True)):
        with open(path, encoding="utf-8-sig") as f:
            visita(json.load(f), os.path.relpath(path, DATA).replace(os.sep, "/"))
    return trovate


def codifica(url):
    """Percent-encoding di accenti e spazi, senza toccare ciò che è già codificato; via l'ancora."""
    s = urlsplit(url)
    host = s.netloc.encode("idna").decode("ascii")
    return urlunsplit((s.scheme, host, quote(s.path, safe="/%:@!$&'()*+,;=~-._"),
                       quote(s.query, safe="/%:@!$&'()*+,;=~-._?"), ""))


def host_base(url):
    return re.sub(r"^www\.", "", urlsplit(url).netloc.lower())


def e_home(url):
    s = urlsplit(url)
    return not s.query and re.fullmatch(r"/?(?:(?:it|en|it-it)/?)?(?:(?:index|home)(?:\.\w+)?/?)?", s.path, re.I) is not None


def scarica(url, contesto):
    req = urllib.request.Request(codifica(url), headers=HEADERS)
    # Cookie validi solo per questa richiesta: senza, alcuni siti rimandano all'infinito
    apri = urllib.request.build_opener(urllib.request.HTTPSHandler(context=contesto),
                                       urllib.request.HTTPCookieProcessor())
    with apri.open(req, timeout=TIMEOUT) as r:
        corpo = b""
        if "html" in (r.headers.get("Content-Type") or "").lower():
            corpo = r.read(LIMITE_TESTO if LEGGI_TESTI else 300_000)
            charset = r.headers.get_content_charset() or "utf-8"
            try:
                corpo = corpo.decode(charset, "replace")
            except LookupError:
                corpo = corpo.decode("utf-8", "replace")
        return r.status, r.geturl(), corpo or ""


def tenta(url):
    """(esito, codice, indirizzo finale, nota, conviene ritentare)"""
    nota = ""
    try:
        try:
            stato, finale, testo = scarica(url, ssl.create_default_context())
        except urllib.error.URLError as e:
            if not isinstance(e.reason, ssl.SSLCertVerificationError):
                raise
            # Si inviano solo richieste anonime: si rilegge senza verifica per sapere se la pagina c'è
            nota = f"certificato non valido ({e.reason.verify_message})"
            stato, finale, testo = scarica(url, ssl._create_unverified_context())
    except urllib.error.HTTPError as e:
        if e.code in (404, 410):
            return "ROTTO", e.code, e.url or url, "pagina inesistente", True
        if e.code == 401:
            return "ROTTO", e.code, e.url or url, "pagina non più pubblica", True
        return "INCERTO", e.code, e.url or url, "il sito rifiuta o è in errore", e.code >= 500 or e.code == 429
    except urllib.error.URLError as e:
        if isinstance(e.reason, socket.gaierror):
            return "ROTTO", "", url, "dominio non trovato", True
        return "INCERTO", "", url, f"connessione fallita: {e.reason}", True
    except (OSError, http.client.HTTPException) as e:
        return "INCERTO", "", url, f"connessione fallita: {e or type(e).__name__}", True
    except ValueError as e:
        return "ROTTO", "", url, f"indirizzo non valido: {e}", False

    if LEGGI_TESTI and testo:
        TESTI[url] = testo_semplice(testo)
    m = re.search(r"<title[^>]*>(.*?)</title>", testo, re.I | re.S)
    titolo = html.unescape(re.sub(r"\s+", " ", m.group(1))).strip() if m else ""
    if NON_TROVATA.search(titolo):
        return "ROTTO", stato, finale, f"titolo della pagina: «{titolo[:80]}»", False
    if e_home(finale) and not e_home(url):
        return "SOSPETTO", stato, finale, "rimanda alla home", False
    if host_base(finale) != host_base(url):
        return "SOSPETTO", stato, finale, "rimanda a un altro sito", False
    return "OK", stato, finale, nota, False


def testo_semplice(codice_html):
    t = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", codice_html)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", t)))


# ---- Controllo dei contenuti ----

NUMERO = re.compile(r"(?<![\w.,])(\d{1,3}(?:[.\u202f\u00a0 ]\d{3})+|\d{3,})(?![\w]|[.,]\d)")
SEPARATORE = re.compile(r"(?<=\d)[.,\u00a0\u202f\u2009' ](?=\d{3}(?!\d))")


def numeri(testo):
    testo = SEPARATORE.sub("", testo)
    return {int(re.sub(r"\D", "", n)) for n in NUMERO.findall(testo)} | \
           {int(n) for n in re.findall(r"\d+", testo)} | \
           {int(n) * 1000 for n in re.findall(r"(\d+)\s*mila\b", testo)}  # "100 mila"


VERIFICATI = os.path.join(ROOT, "docs", "fonti-verificate.csv")


def verificati_a_mano():
    """(scheda, numero) già controllati a mano su fonti che lo strumento non sa leggere."""
    if not os.path.exists(VERIFICATI):
        return set()
    with open(VERIFICATI, encoding="utf-8", newline="") as f:
        return {(r["scheda"], int(r["numero"])) for r in csv.DictReader(f)}


def da_verificare(d, nome):
    """Testo con i fatti da documentare: senza elenchi delle uscite e numeri delle tracce di Luca."""
    if nome.startswith("hikes"):
        t = d.get("cenno_storico") or ""
    else:
        t = d.get("testo_html") or ""
        t = re.sub(r"(?is)<li\b.*?</li>", " ", t)
        # "Da sapere": consigli pratici, non fatti da documentare
        t = re.sub(r"(?is)<h[23][^>]*>\s*Da sapere\s*</h[23]>.*?(?=<h[23]|$)", " ", t)
        t = re.sub(r"(?is)<p>[^<]*(?:mie escursioni|mia escursione)[^<]*(?:<(?!/p)[^<]*)*</p>", " ", t)
    t = re.sub(r"\([^()]*\bkm\b[^()]*\)", " ", t)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", t))).strip()


OSM = re.compile(r"^https://www\.openstreetmap\.org/(node|way|relation)/(\d+)$")


def leggi_osm(urls):
    """Le pagine di OpenStreetMap a volte rispondono ai programmi con una verifica anti-bot:
    i dati (nome, quota...) si leggono dall'API ufficiale, con una richiesta per tipo."""
    gruppi = defaultdict(list)
    for u in urls:
        m = OSM.match(u)
        if m:
            gruppi[m.group(1)].append(m.group(2))
    for tipo, ids in gruppi.items():
        for i in range(0, len(ids), 200):
            parte = ids[i:i + 200]
            api = f"https://api.openstreetmap.org/api/0.6/{tipo}s.json?{tipo}s=" + ",".join(parte)
            dati = None
            for attesa in (0, 15, 45):  # l'API chiede di rallentare con 429
                time.sleep(attesa)
                try:
                    with urllib.request.urlopen(urllib.request.Request(api, headers=HEADERS), timeout=30) as r:
                        dati = json.load(r)
                    break
                except urllib.error.HTTPError as e:
                    if e.code != 429:
                        break
                except (OSError, ValueError):
                    break
            if dati is None:
                print(f"OpenStreetMap non letto ({tipo}): le quote di questi luoghi risulteranno non trovate")
                continue
            for el in dati.get("elements", []):
                TESTI[f"https://www.openstreetmap.org/{tipo}/{el['id']}"] = \
                    " ".join(f"{k} {v}" for k, v in el.get("tags", {}).items())


def controlla_contenuti(esiti):
    problemi, non_lette, da_gps, a_mano = [], [], 0, 0
    gia_visti = verificati_a_mano()
    schede = {}
    for path in sorted(glob.glob(os.path.join(DATA, "**", "*.json"), recursive=True)):
        with open(path, encoding="utf-8-sig") as f:
            schede[os.path.relpath(path, DATA).replace(os.sep, "/")] = json.load(f)
    # Anche i luoghi che non citano OpenStreetMap: la quota del testo viene da lì
    propri = {f"https://www.openstreetmap.org/{d['osm']}" for d in schede.values()
              if isinstance(d, dict) and isinstance(d.get("osm"), str)}
    leggi_osm(set(esiti) | propri)
    # Quota dei luoghi: da OpenStreetMap (tag ele) o, se manca, dalla traccia GPS di Luca
    with open(os.path.join(DATA, "luoghi.json"), encoding="utf-8-sig") as f:
        luoghi = json.load(f)
    luoghi = luoghi["luoghi"] if isinstance(luoghi, dict) else luoghi
    quote = {l["osm"]: l.get("quota_m") for l in luoghi}
    for nome, d in schede.items():
        if not isinstance(d, dict) or not d.get("fonti"):
            continue
        testo = da_verificare(d, nome)
        cercati = [(m.group(1), m.start(), m.end()) for m in NUMERO.finditer(testo)]
        if not cercati:
            continue
        urls = [(x.get("url") or "").strip() for x in d["fonti"]]
        lette = [TESTI[u] for u in urls if u in TESTI]
        if not lette:
            non_lette.append((nome, [u for u in urls if u in esiti]))
            continue
        nelle_fonti = set().union(*(numeri(t) for t in lette))
        for n, (grezzo, inizio, fine) in enumerate(cercati):
            # Numeri di sentieri, strade e telefoni; dislivelli delle tracce di Luca
            if re.search(r"(?:sentiero|statale|chiama il|numero)\s*$", testo[max(0, inizio - 20):inizio], re.I) \
                    or re.match(r"\s*metri di dislivello", testo[fine:fine + 25]):
                continue
            valore = int(re.sub(r"\D", "", grezzo))
            quota = re.match(r"\s*(?:metri|m\b)", testo[fine:fine + 7])
            if valore in nelle_fonti or (quota and any(abs(valore - n) <= 10 for n in nelle_fonti)):
                continue
            osm_url = f"https://www.openstreetmap.org/{d.get('osm')}"
            if quota and n == 0 and osm_url in TESTI:  # la prima quota è quella del luogo
                ele = re.search(r"\bele (\d[\d.,]*)", TESTI[osm_url])
                if ele:
                    ele = round(float(ele.group(1).replace(",", ".")))
                    if abs(valore - ele) <= 10:
                        continue
                    grezzo = f"{grezzo} (OpenStreetMap: {ele})"
                elif quote.get(d.get("osm")) is not None and abs(valore - quote[d["osm"]]) <= 10:
                    da_gps += 1
                    continue
            if (nome, valore) in gia_visti:
                a_mano += 1
                continue
            frase = testo[max(0, inizio - 70):fine + 50]
            problemi.append((nome, grezzo, frase))
    return problemi, non_lette, da_gps, a_mano


def controlla_corsia(urls):
    esiti = {}
    for i, url in enumerate(urls):
        if i:
            time.sleep(PAUSA)
        *esito, ritenta = tenta(url)
        if ritenta:
            time.sleep(PAUSA_RITENTA)
            *esito, _ = tenta(url)
        esiti[url] = esito
    return esiti


def main():
    ap = argparse.ArgumentParser(description="Controlla gli indirizzi delle fonti.")
    ap.add_argument("--solo", metavar="TESTO", help="solo gli indirizzi che contengono TESTO")
    ap.add_argument("--csv", metavar="FILE", help="salva l'elenco completo in un CSV")
    ap.add_argument("--contenuti", action="store_true", help="cerca anche nelle fonti anni e numeri dei testi")
    args = ap.parse_args()
    global LEGGI_TESTI
    LEGGI_TESTI = args.contenuti

    fonti = {u: usi for u, usi in raccogli().items() if not args.solo or args.solo.lower() in u.lower()}
    siti = defaultdict(list)
    for url in fonti:
        siti[host_base(url)].append(url)
    print(f"{sum(map(len, fonti.values()))} citazioni, {len(fonti)} indirizzi diversi su {len(siti)} siti")

    esiti = {}
    # Prima le corsie più lunghe: sono quelle che decidono la durata
    corsie = [urls[i::CORSIE] for urls in siti.values() for i in range(min(CORSIE, len(urls)))]
    corsie.sort(key=len, reverse=True)
    with ThreadPoolExecutor(max_workers=40) as pool:
        for parziale in pool.map(controlla_corsia, corsie):
            esiti.update(parziale)

    for categoria in ("ROTTO", "SOSPETTO", "INCERTO"):
        elenco = sorted(u for u, e in esiti.items() if e[0] == categoria)
        if not elenco:
            continue
        print(f"\n== {categoria} ({len(elenco)})")
        for url in elenco:
            _, codice, finale, nota = esiti[url]
            print(f"- {url}\n    {codice} {nota}".rstrip() + (f" -> {finale}" if categoria == "SOSPETTO" else ""))
            for nome, titolo in fonti[url]:
                print(f"    in {nome}  [{titolo}]")

    if args.csv:
        with open(args.csv, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["esito", "codice", "url", "indirizzo_finale", "nota", "file"])
            for url, (esito, codice, finale, nota) in sorted(esiti.items(), key=lambda x: (x[1][0], x[0])):
                w.writerow([esito, codice, url, finale, nota, " ".join(sorted({n for n, _ in fonti[url]}))])

    if args.contenuti:
        problemi, non_lette, da_gps, a_mano = controlla_contenuti(esiti)
        print(f"\nQuote dei luoghi prese dalla traccia GPS (OpenStreetMap non ha la quota): {da_gps}")
        print(f"Numeri già verificati a mano (docs/fonti-verificate.csv): {a_mano}")
        if problemi:
            print(f"\n== NON TROVATO NELLE FONTI ({len(problemi)})")
            for nome, grezzo, frase in problemi:
                print(f"- {nome}: {grezzo}  «…{frase}…»")
        if non_lette:
            print(f"\n== FONTI NON LETTE ({len(non_lette)}): da confrontare a mano")
            for nome, urls in non_lette:
                print(f"- {nome}: " + ", ".join(urls))

    conteggio = Counter(e[0] for e in esiti.values())
    print("\nTotale: " + ", ".join(f"{k} {conteggio[k]}" for k in ("OK", "ROTTO", "SOSPETTO", "INCERTO")))
    return 1 if conteggio["ROTTO"] else 0


if __name__ == "__main__":
    sys.exit(main())
