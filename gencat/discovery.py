"""Public Gencat web discovery and bounded reads of official pages."""
import json
import re
import ssl
import subprocess
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from io import BytesIO
from textwrap import wrap
from urllib.parse import parse_qs, urljoin, urlsplit, urlunsplit
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

import httpx
import truststore
from bs4 import BeautifulSoup
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .text import clip, fold, terms, words

OPTIMOT = "https://aplicacions.llengua.gencat.cat/llc/AppJava/index.html"
WEB_SEARCH = "https://cercador.gencat.cat/cercador/AppJava/xml.jsp"
SEARCH_PAGE = "https://web.gencat.cat/ca/cercador"
MUNICIPAL_SELECTOR = ("https://tramits.gencat.cat/system/modules/"
                      "cat.vass.wcmResponsive.formatters.tramit/elements/municipis.jsp")
MUNICIPALITIES = "https://analisi.transparenciacatalunya.cat/resource/wpyq-we8x.json"
METEOCAT = "https://www.meteo.cat/prediccio/municipal/"
RODALIES = "https://rodalies.gencat.cat/ca/alteracions_del_servei"
RODALIES_NOTICES = "https://serveisgrs.rodalies.gencat.cat/api/notices"
MADRID = ZoneInfo("Europe/Madrid")
OFFICIAL_DOMAINS = (
    "gencat.cat", "analisi.transparenciacatalunya.cat", "meteo.cat", "mhcat.cat", "contractaciopublica.cat",
    "tauler.seu-e.cat", "promunsa.cat", "signasuite.aoc.cat", "idcatmobil.seu.cat", "seuelectronica.ajuntament.barcelona.cat", "sepe.es",
    "citapreviadnie.es", "seg-social.es", "agenciatributaria.gob.es",
    "administracionespublicas.gob.es", "dgt.gob.es", "www.boe.es",
    "www.miteco.gob.es", "icgc.cat", "ioc.xtec.cat", "www.fgc.cat", "dadesobertes.fgc.cat", "www.filmoteca.cat", "www.bnc.cat",
    "dadesobertes.seu-e.cat", "usuari.enotum.cat", "representa.cat", "representa.aoc.cat", "efact.eacat.cat", "efact.aoc.cat", "cido.diba.cat", "bop.diba.cat",
    "cataleg.atena.biblioteques.cat", "atena.biblioteques.cat", "aladi.diba.cat", "biblioteca.ebiblio.cat",
    "www.registresolicitants.cat", "www.consorcihabitatge.barcelona", "cima.aemps.es", "ec.europa.eu", "op.europa.eu", "servicios.consumo.gob.es", "portal-cec.consumo.gob.es", "online-forms.e-justice.europa.eu",
    "seguridadaerea.gob.es", "sede.transportes.gob.es", "www.tmb.cat", "www.atm.cat", "t-mobilitat.cat", "t-mobilitat.atm.cat", "www.atmgirona.cat", "atmlleida.cat", "www.atmcamptarragona.cat",
    "www.vxl.cat", "voluntariatambiental.cat", "www.residuonvas.cat", "sdr.arc.cat",
)
PRIVATE = re.compile(
    r"\b(?:\d[\s.-]*){8}[a-z]\b|\b[xyz](?:[\s.-]*\d){7}[\s.-]*[a-z]\b"
    r"|\b[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}\b"
    r"|(?<!\w)(?:\d[\s.-]*){8}\d(?!\w)"
    r"|\b(?:contrasenya|contrase(?:n|ñ)a|password|numero d['’]expedient|n[uú]mero de expediente)"
    r"\s*[:=]\s*\S+", re.IGNORECASE,
)
FILLER = set("""
    avui demà dema ahora mateix mismo actual ara necessito necesito voldria vull quiero com
    puc puedo pot fer faig saber mirar informació informacio quin quina quins quines que
    diu diu-me explica explicam please what where how can about i my the this today tomorrow
    doing does tell know help hola gracias thanks do get any another demanar solicitar em
""".split())
FILLER_TERMS = set(terms(" ".join(FILLER)))


class SourceTooLarge(ValueError):
    def __init__(self, url, mime):
        super().__init__("La pàgina supera el límit de lectura.")
        self.url, self.mime = url, mime

# Named service destinations for intents whose official answer lives outside the catalogue.
# Each route links to the authoritative publisher, including when it is a different administration.
ROUTES = (
    (r"\boptimot\b", "servei", "Optimot, consultes lingüístiques", OPTIMOT),
    (r"\b(?:oac|oficin(?:a|es|as)(?: d.atencio ciutadana| de atencion ciudadana)?)\s+mo[bv]il"
     r"|\bmobile (?:citizen service )?office\b",
     "servei", "Calendari de l’Oficina d’Atenció Ciutadana mòbil",
     "https://web.gencat.cat/ca/ciutadania/atenem/oac-mobil/cercador"),
    (r"\brodalies\b.*\b(incid|alterac|retard|demor|estat|estado|afect)|\b(incid|retard|estat|afect).*\brodalies\b",
     "servei", "Estat del servei de Rodalies", RODALIES),
    (r"\b(museu|museo|museum)\b.*\b(historia|history)\b.*\b(catalunya|cataluna|catalonia)\b"
     r".*\b(horari|hora|open|visit|entrad)|\b(horari|hora|open|visit|entrad).*"
     r"\b(museu|museo|museum)\b.*\b(historia|history)\b.*\b(catalunya|cataluna|catalonia)\b",
     "servei", "Horaris del Museu d’Història de Catalunya", "https://www.mhcat.cat/la_visita/localitzacio_horaris_tarifes/horaris"),
    (r"\b(dogc|diari oficial de la generalitat)\b",
     "servei", "Diari Oficial de la Generalitat de Catalunya", "https://dogc.gencat.cat/ca/inici/"),
    (r"\b(licitacio(?:ns?)?|licitaciones?|contractacio publica|contratacion publica|pscp|sobre digital|plecs? de contractacio|registre public de contractes)\b",
     "servei", "Plataforma de Serveis de Contractació Pública", "https://contractaciopublica.cat/ca/"),
    (r"\b(calendari escolar|calendario escolar)\b",
     "servei", "Calendari escolar", "https://educacio.gencat.cat/ca/arees-actuacio/families/families-escola/escolaritat/comencem-curs"),
    (r"\b(sequera|sequia)\b.*\b(restric|estat|actual|nivell|embass)|\b(restric|estat|nivell).*\b(sequera|sequia)\b",
     "servei", "Estat de la sequera · Agència Catalana de l’Aigua", "https://aca.gencat.cat/ca/laigua/portal-sequera/estat-actual/"),
    (r"\b(proteccio civil|autoproteccio|conduir|consells)\b.*\b(neu|nevades|glacades)\b",
     "servei", "Consells de Protecció Civil per nevades i glaçades",
     "https://interior.gencat.cat/ca/arees_dactuacio/proteccio_civil/consells_autoproteccio_emergencia/riscos_naturals/nevades_glacades_i_onades_de_fred"),
    (r"\b(idcat mobil|idcat movil)\b.*\b(activ|alta|identific|registr)|\b(activ|donar.*alta|registr).*\bidcat mobil\b",
     "servei", "Alta a l’idCAT Mòbil", "https://idcatmobil.seu.cat/"),
    (r"\b(cita|hora)\b.*\b(oficina|oac|atencio ciutadana|atencion ciudadana)\b",
     "servei", "Demanar cita d’atenció ciutadana", "https://web.gencat.cat/ca/ciutadania/atenem/demanar-cita"),
    (r"\b(oficin\w*|oac)\b.*\b(proper\w*|atencio ciutadana|registre|atencion ciudadana|cercan\w*)\b"
     r"|\b(proper\w*|cercan\w*)\b.*\b(oficin\w*|oac)\b",
     "servei", "Cercador d’oficines d’atenció ciutadana", "https://web.gencat.cat/ca/ciutadania/atenem/cercador-oficines"),
    (r"\b(registrar|registro)\b.*\b(document\w*)\b.*\b(generalitat|gencat)\b",
     "servei", "Registrar un document adreçat a la Generalitat", "https://web.gencat.cat/ca/ciutadania/atenem/registrar-un-document"),
    (r"\b012\b|\b(parlar|hablar)\b.*\b(persona|agent|agente)\b",
     "servei", "Atenció ciutadana de la Generalitat", "https://web.gencat.cat/ca/ciutadania/atenem/"),
    (r"\b(estat|estado|seguiment)\b.*\b(sollicitud|solicitud|expedient|tramit)\b.*\b(generalitat|gencat)\b"
     r"|\b(area privada|carpeta ciutadana)\b",
     "servei", "Consultar l’estat d’un tràmit", "https://web.gencat.cat/ca/ciutadania/atenem/veure-estat-del-meu-tramit"),
    (r"\b(renov\w*|expedir|deman\w*|sac\w*|perd\w*)\s+"
     r"(?:cita\s+(?:per\s+(?:al?\s+)?|para\s+(?:el\s+)?)?)?"
     r"(?:el\s+|un\s+|meu\s+|mi\s+)*(?:dni|passaport|pasaporte)\b(?!\s+(per|para)\s+)",
     "altra_administracio", "Cita per al DNI o passaport · Policia Nacional", "https://www.citapreviadnie.es/"),
    (r"\b(cobr[a-z]*|prestacio[n]?|subsidi[o]?)\b.{0,42}\b(atur|paro|desocupacio|desempleo|sepe)\b",
     "altra_administracio", "Prestacions d’atur · SEPE", "https://www.sepe.es/"),
    (r"\b(empadron\w*|padro municipal)\b.*\bbarcelona\b|\bbarcelona\b.*\b(empadron\w*|padro municipal)\b",
     "altra_administracio", "Alta al padró · Ajuntament de Barcelona",
     "https://seuelectronica.ajuntament.barcelona.cat/APPS/portaltramits/ca/ciudadano/descripcio/T135i/PTCIU.html"),
)


# Public-sector hosts beyond the explicit list: Spanish state (.gob.es and agencies with
# their own domain), the EU, Catalan local government networks, and every local authority's
# website as published in the Municat register (data/local-authorities.json).
PUBLIC_SUFFIXES = ("gob.es", "europa.eu", "seu-e.cat", "aoc.cat", "diba.cat", "ddgi.cat", "dipta.cat",
                   "diputaciolleida.cat", "amb.cat", "dnielectronico.es", "policia.es", "guardiacivil.es",
                   "ine.es", "060.es", "mjusticia.es", "seg-social.gob.es", "imserso.es", "sepe.gob.es")
_LOCAL_HOSTS = None


def _local_host(domain):
    global _LOCAL_HOSTS
    if _LOCAL_HOSTS is None:
        try:
            from .local_gov import web_hosts
            _LOCAL_HOSTS = web_hosts()
        except (OSError, ValueError, KeyError):
            _LOCAL_HOSTS = set()
    return any(domain == h or domain.endswith("." + h) for h in _LOCAL_HOSTS)


def official_url(url):
    try:
        p = urlsplit(url)
        domain = p.hostname or ""
        return (
            p.scheme == "https" and not p.username and not p.password and p.port in (443, None)
            and not any(c.isspace() or c == "\\" for c in url)
            and (any(domain == root or domain.endswith("." + root) for root in OFFICIAL_DOMAINS + PUBLIC_SUFFIXES)
                 or _local_host(domain)
                 or domain == "hb.wpmucdn.com"
                 and re.fullmatch(r"/www\.atmgirona\.cat/[a-f0-9-]{36}\.js", p.path) is not None
                 or domain == "servicios.idee.es" and p.path == "/wms-inspire/riesgos-naturales/inundaciones"
                 or domain == "www.rva.nl" and p.path in (
                     "/en/alle-geaccrediteerden/l005/",
                     "/wp-content/uploads/scopes_files/home/rva-ftp/L005-sce.pdf",
                 )
                 or domain == "www.enac.es" and (
                     p.path in ("/entidades-acreditadas/buscador-de-acreditados",
                                "/web/enac/validacion-electronica", "/validacion-electronica")
                     or re.fullmatch(r"/documents/7020/[a-f0-9-]{36}/?", p.path, re.I) is not None
                 )
                 or domain == "services7.arcgis.com" and re.fullmatch(
                     r"/ZCqVt1fRXwwK6GF4/arcgis/rest/services/(?:Pla_Alfa_Municipal_Avui_FL_alternatiu_VW|"
                     r"pla_alfa_municipal_dema_FL_VW|Pla_Alfa_Comarcal_(?:Avui|Dema)_FL_VW|"
                     r"tancaments_pla_alfa_(?:avui|dema)_VW)/FeatureServer/[0-5](?:/query)?", p.path) is not None)
        )
    except ValueError:
        return False


def public_query(q):
    if re.fullmatch(r"https://contractaciopublica\.cat/portal-api/descarrega-document/[0-9]+/[0-9a-fA-F]{32}", q):
        return True
    # The identifier pattern permits separators, so mask recognizable calendar dates first.
    public_text = re.sub(r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4})\b", " [data] ", q)
    public_text = re.sub(r"\bRAISC\s+(?:[A-Za-z0-9]{2,12}-\d{2}-\d{2,5})\b", "RAISC [codi] ", public_text, flags=re.I)
    if re.search(r"\b(?:caducitat|caducidad|numero de xip|numero de chip)\b", fold(public_text)) and re.search(
        r"(?<!\w)\d(?:[ .-]*\d){9}(?:(?:[ .-]*\d){2})?(?!\w)", public_text
    ):
        return False
    return not PRIVATE.search(public_text)


def keywords(q):
    return set(terms(q)) - FILLER_TERMS


def route(q, *, municipalities=True):
    text = fold(q)
    if re.search(
        r"\b(meteocat|previsio meteorologica|prediccio meteorologica|prediccio municipal|"
        r"pronostico del tiempo|previsio del temps|weather forecast)\b|"
        r"\b(temps|tiempo|weather)\b.*\b(dema|fara|manana|hoy|tomorrow)\b",
        text,
    ):
        name, url = _weather_destination(q) if municipalities else ("Predicció municipal de Meteocat", METEOCAT)
        return {"tipus": "servei", "titol": name, "url": url, "extracte": "", "font": url}
    for pattern, kind, title, url in ROUTES:
        if re.search(pattern, text):
            return {"tipus": kind, "titol": title, "url": url, "extracte": "",
                    "font": url}
    return None


def _download(url, *, params=None, max_bytes=2_000_000, pdf_max_bytes=None, timeout=7):
    """Restrict redirects and bound the amount of content read from an official origin."""
    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    with httpx.Client(verify=context, timeout=timeout, headers={"User-Agent": "Gencat-MCP/0.1 (public search)"}) as client:
        for _ in range(8):
            if not official_url(url):
                raise ValueError("Domini fora de les fonts oficials admeses.")
            with client.stream("GET", url, params=params) as response:
                if response.is_redirect:
                    location = response.headers.get("location")
                    if not location:
                        raise ValueError("Redirecció sense destinació.")
                    destination = urlsplit(urljoin(str(response.url), location))
                    # Some legacy catalogue links advertise HTTP on the way to their HTTPS page.
                    if destination.scheme == "http":
                        destination = destination._replace(scheme="https")
                    url = urlunsplit(destination)
                    params = None
                    continue
                response.raise_for_status()
                mime = response.headers.get("content-type", "")
                limit = pdf_max_bytes if pdf_max_bytes and "application/pdf" in mime else max_bytes
                content = bytearray()
                for chunk in response.iter_bytes():
                    if len(content) + len(chunk) > limit:
                        raise SourceTooLarge(str(response.url), mime)
                    content.extend(chunk)
                return str(response.url), mime, bytes(content)
    raise ValueError("Massa redireccions.")


@lru_cache(maxsize=1)
def _municipalities():
    _, _, data = _download(MUNICIPALITIES, params={"$select": "municipi,codi_municipi", "$limit": 1500})
    places = {}
    for item in json.loads(data):
        name, code = item["municipi"], item["codi_municipi"]
        if re.fullmatch(r"[0-9]{6}", code):
            names = [words(name)]
            if names[0][0] in {"el", "la", "l", "els", "les"}:
                names.append(names[0][1:])
            for alias in names:
                places.setdefault(" ".join(alias), set()).add((name, code))
    return places


def _weather_destination(q):
    text = " " + " ".join(words(q)) + " "
    try:
        matches = [(alias, places) for alias, places in _municipalities().items() if f" {alias} " in text]
    except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError):
        matches = []
    if matches:
        longest = max(len(alias) for alias, _ in matches)
        top = set().union(*(places for alias, places in matches if len(alias) == longest))
        if len(top) == 1:
            name, code = next(iter(top))
            return f"Predicció municipal · {name}", f"{METEOCAT}{code}/"
    return "Predicció municipal de Meteocat", METEOCAT


def _plain(value):
    return " ".join(BeautifulSoup(value or "", "html.parser").get_text(" ", strip=True).split())


def search_web(q, *, timeout=7):
    """Return only public-index results with terms from the query in their titles."""
    short_query = " ".join(token for token in re.findall(r"[^\W_]+", q) if keywords(token))
    _, _, content = _download(WEB_SEARCH, params={"q": short_query or q, "num": 20}, max_bytes=400_000, timeout=timeout)
    root = ElementTree.fromstring(content)
    if root.tag != "GSP":
        raise ValueError("Format inesperat del cercador de Gencat.")
    query = keywords(q)
    if not query:
        return []
    results = {}
    for item in root.findall("./RES/R"):
        url = item.findtext("U") or ""
        if not official_url(url):
            continue
        url = urlunsplit(urlsplit(url)._replace(fragment=""))
        title, excerpt = _plain(item.findtext("T")), _plain(item.findtext("S"))
        title_terms = keywords(title)
        overlap = query & title_terms
        if len(overlap) < min(2, len(query)):
            continue
        results.setdefault(url, (
            len(overlap), -len(title_terms),
            {"tipus": "pagina", "titol": clip(title, 220), "url": url,
             "extracte": clip(excerpt, 430), "font": SEARCH_PAGE},
        ))
    return [r[2] for r in sorted(results.values(), key=lambda r: r[:2], reverse=True)[:5]]


def _rodalies(q):
    source, mime, content = _download(RODALIES_NOTICES, params=[
        ("limit", 100), ("sort", "date,desc"), ("sort", "time,desc"),
    ])
    data = json.loads(content)
    if not isinstance(data, dict) or not isinstance(data.get("included"), list):
        raise ValueError("Format inesperat del servei de Rodalies.")
    requested = set(re.findall(r"\bR[A-Z]?\d+[A-Z]?\b", (q or "").upper()))
    notices = []
    for item in data["included"]:
        lines = [line["name"] for line in item.get("lines", []) if line.get("name")]
        if requested and not any(line.upper().split()[0] in requested for line in lines):
            continue
        desc = _plain((item.get("description") or {}).get("ca") or (item.get("title") or {}).get("ca"))
        if desc and lines:
            notices.append(clip(f"{', '.join(lines)} · {item.get('date', '')} {item.get('time', '')} · {desc}", 500))
    return {
        "url": RODALIES, "font": source, "titol": "Avisos publicats per Rodalies",
        "estat": "text_public" if notices else "obrir_font", "extractes": notices[:12],
        "tipus_contingut": mime, "consultada": datetime.now(timezone.utc).isoformat(),
    }


def _forecast_tables(soup, q):
    """Read Meteocat's accessibility tables for the requested local date."""
    today = datetime.now(MADRID).date()
    query = fold(q or "")
    requested = today
    if re.search(r"\b(dema passat|pasado manana|day after tomorrow)\b", query):
        requested += timedelta(days=2)
    elif re.search(r"\b(dema|manana|tomorrow)\b", query):
        requested += timedelta(days=1)
    dates = re.findall(r"\b\d{4}-\d{2}-\d{2}\b", query)
    if dates:
        requested = datetime.strptime(dates[0], "%Y-%m-%d").date()
    for table in soup.find_all("table"):
        if not table.caption or "Predicció municipal automàtica" not in table.caption.get_text(" ", strip=True):
            continue
        timestamp = table.parent.find("time")
        if not timestamp or timestamp.get("datetime", "")[:10] != requested.isoformat():
            continue
        rows = []
        for row in table.find_all("tr"):
            cells = [cell.get_text(" ", strip=True) or "—" for cell in row.find_all(["td", "th"])]
            if cells:
                rows.append(clip(" | ".join(cells), 500))
        return [f"{requested.isoformat()} · {table.caption.get_text(' ', strip=True)}", *rows]
    return []


def _pdf_content(content, q, page_number=None, offset=0):
    query = keywords(q or "")
    blocks = []
    result = {"estat": "obrir_font", "extractes": []}
    try:
        document = PdfReader(BytesIO(content))
        if document.is_encrypted:
            return result
        pages = document.pages
        result["total_pagines"] = len(pages)
        if page_number is not None and not 1 <= page_number <= len(pages):
            return {**result, "estat": "pagina_inexistent"}
        numbers = [page_number] if page_number else range(1, min(12, len(pages)) + 1)
        for number in numbers:
            page = pages[number - 1]
            stream = page.get_contents()
            if stream is None or len(stream.get_data()) > 2_000_000:
                continue
            text = " ".join(page.extract_text().split())
            if page_number:
                if not text:
                    return result
                if offset > len(text):
                    return {**result, "estat": "posicio_inexistent", "longitud_text": len(text)}
                end = min(offset + 6000, len(text))
                return {**result, "estat": "text_public", "pagina_pdf": number, "text_pagina": text[offset:end],
                        "inici_text": offset, "seguent_inici_text": end if end < len(text) else None}
            for passage in wrap(text, width=380):
                blocks.append((len(query & keywords(passage)), f"Pàgina {number} · {passage}"))
    except (PdfReadError, ValueError, TypeError, NotImplementedError):
        pass
    blocks.sort(key=lambda block: block[0], reverse=True)
    result.update(estat="text_public" if blocks else "obrir_font", extractes=[p for _, p in blocks[:12]])
    return result


def _page_links(main, target, query):
    links = {}
    for anchor in main.select("a[href]"):
        href = anchor["href"].strip()
        if not href or href.startswith("#"):
            continue
        url = urljoin(target, href)
        if url.startswith("http://"):
            url = "https://" + url[7:]
        if not official_url(url) or not public_query(url) or url == target:
            continue
        label = anchor.get("aria-label") or anchor.get_text(" ", strip=True) or anchor.get("title", "")
        if not label:
            continue
        priority = len(query & keywords(label))
        if fold(label).startswith(("ves-hi", "accedeix", "inicia", "tramita")):
            priority += 1
            heading = anchor.find_previous(["h2", "h3", "h4"])
            if heading and len(label) < 15:
                label += " · " + heading.get_text(" ", strip=True)
        if url not in links or priority > links[url][0]:
            links[url] = (priority, clip(label, 220))
    ranked = sorted(links, key=lambda url: links[url][0], reverse=True)
    return [{"titol": links[url][1], "url": url} for url in ranked[:20]]


def municipal_destination(row):
    target = (row.get("web") or "").strip()
    if re.match(r"^(?:www|seu)\.[a-z0-9.-]+(?:/|$)", target, re.IGNORECASE):
        target = "https://" + target
    destination = urlsplit(target)
    if destination.scheme not in {"http", "https"} or not destination.hostname:
        return "sense_enllac_publicat", None
    direct = str(row.get("hasTramit")).lower()
    if direct not in {"true", "false"}:
        raise ValueError("Tipus de canal municipal desconegut")
    return ("fitxa_municipal" if direct == "true" else "web_ajuntament"), target


def search_optimot(q, mode, page):
    modes = {"basica": "cerca.tot", "frase_exacta": "cerca.queSignifica", "fitxes": "cerca.fitxes",
             "castella_catala": "cerca.traduir", "verbs": "cerca.verbs"}
    target, _, content = _download(OPTIMOT, params={
        "action": "Principal", "method": "cerca_generica", "input_cercar": q,
        "tipusCerca": modes[mode], "numPagina": page,
    })
    soup = BeautifulSoup(content, "html.parser")
    items = []
    for row in soup.select(".font_resultats"):
        link = row.parent.find("a", href=True)
        if not link:
            continue
        # The publisher also emits session-bound detail URLs. Share the public search URL.
        source = row.select_one(".text-xs2")
        excerpt = row.select_one("div.text-xs")
        items.append({"titol": link.get_text(" ", strip=True),
                      "font": source.get_text(" ", strip=True) if source else "",
                      "extracte": clip(excerpt.get_text(" ", strip=True), 300) if excerpt else ""})
    summary = soup.get_text(" ", strip=True)
    count = re.search(r"Resultats de la cerca[^:]{0,100}:\s*([\d.]+)", summary)
    if not count and not items and "No hi ha resultats" not in summary:
        raise ValueError("Format de resposta d’Optimot desconegut.")
    total = int(count[1].replace(".", "")) if count else None
    next_page = page + 1 if items and total is not None and page * 10 < total else None
    return {"url": target, "resultats": items, "total": total if total is not None or items else 0,
            "pagina": page, "seguent": next_page}


def _embedded_services(main, target):
    services = {}
    heading = main.find("h1")
    for frame in main.select("iframe[src]"):
        url = urljoin(target, frame["src"])
        if url == target or not official_url(url) or not public_query(url):
            continue
        title = frame.get("title") or ""
        if not title or title.lower() == "inline frame example":
            title = heading.get_text(" ", strip=True) if heading else "Servei incrustat"
        services[url] = {"titol": clip(title, 220), "url": url}
    return list(services.values())[:20]


def _form_controls(main):
    controls = []
    for number, form in enumerate(main.select("form"), start=1):
        labels = {label["for"]: label.get_text(" ", strip=True) for label in form.select("label[for]")}
        for field in form.select("input, textarea, select, button"):
            kind = str(field.get("type") or {"input": "text", "button": "submit"}.get(field.name, field.name)).lower()
            if kind in {"hidden", "button", "reset", "image"} or field.has_attr("disabled"):
                continue
            if field.find_parent(attrs={"hidden": True}) or field.has_attr("hidden"):
                continue
            name = labels.get(field.get("id")) or field.get("aria-label")
            if not name and field.has_attr("aria-labelledby"):
                references = [main.find(id=ref) for ref in field["aria-labelledby"].split()]
                name = " ".join(ref.get_text(" ", strip=True) for ref in references if ref)
            label = field.find_parent("label")
            if not name and label:
                name = label.get_text(" ", strip=True)
            if kind == "submit":
                name = name or field.get("value") or field.get_text(" ", strip=True)
            name = name or field.get("placeholder") or field.get("title")
            if not name:
                row = field.find_parent(class_="row")
                caption = row.find("strong") if row and len(row.select("input[type=text]")) == 1 else None
                name = caption.get_text(" ", strip=True) if caption else None
            if not name:
                name = field.get("name")
            if not name:
                continue
            control = {"formulari": str(number), "tipus": kind, "etiqueta": clip(name, 160)}
            if kind == "select":
                choices = [o.get_text(" ", strip=True) for o in field.select("option:not([disabled])")
                           if o.get_text(" ", strip=True)]
                if choices:
                    control["opcions_visibles"] = clip(" | ".join(choices[:20]), 600)
                    control["nombre_opcions"] = str(len(choices))
            if field.has_attr("required") or field.get("aria-required") == "true":
                control["obligatori"] = "sí"
            if str(field.get("maxlength", "")).isdigit():
                control["longitud_maxima"] = str(field["maxlength"])
            controls.append(control)
            if len(controls) >= 50:
                return controls
    return controls


def _dogc_document(target, q):
    """Read the public document payload used by the DOGC detail page."""
    parsed = urlsplit(target)
    path = re.fullmatch(r"/(ca|es|oc)/document-del-dogc/?", parsed.path)
    params = parse_qs(parsed.query)
    identifier = params.get("documentId", [""])[0]
    if parsed.hostname != "dogc.gencat.cat" or not path or not re.fullmatch(r"[0-9]{1,12}", identifier):
        return None
    language = params.get("language", [path[1]])[0]
    if language not in {"ca", "es", "oc"}:
        language = path[1]
    endpoint = "https://portaldogc.gencat.cat/eadop-rest/api/dogc/documentDOGC"
    fallback = {"url": target, "estat": "obrir_font", "extractes": [],
                "consultada": datetime.now(timezone.utc).isoformat(), "font": endpoint}
    # Use the system TLS client for this publisher. Some OpenSSL builds fail its handshake.
    try:
        response = subprocess.run(
            ["curl", "--disable", "--silent", "--fail", "--max-time", "12", "--max-filesize", "8000000",
             "--data", f"documentId={identifier}&language={language}", endpoint],
            check=True, capture_output=True, timeout=14,
        )
        doc = json.loads(response.stdout)
        if not isinstance(doc, dict) or not isinstance(doc.get("textDocument"), str):
            return fallback
        markup = BeautifulSoup(doc["textDocument"], "html.parser")
        sections = [p.get_text(" ", strip=True) for p in markup.select("p,li,h1,h2,h3,tr")
                    if not p.find(["p", "li", "tr"])]
        if not sections:
            sections = wrap(markup.get_text(" ", strip=True), width=450)
        query = keywords(q or "")
        passages = list(dict.fromkeys(t for t in sections if t))
        passages.sort(key=lambda t: len(query & keywords(t)), reverse=True)
        if passages:
            return {**fallback, "estat": "text_public", "titol": doc.get("titleDocument") or "",
                    "extractes": [clip(t, 500) for t in passages[:12]]}
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return fallback


def read_page(url, q=None, pagina_pdf=None, inici_text=0):
    parsed = urlsplit(url)
    if pagina_pdf is None and parsed.hostname == "rodalies.gencat.cat" and (
        parsed.path.rstrip("/") == "/ca/alteracions_del_servei"
        or (parsed.path.rstrip("/") == "/ca/inici" and q and re.search(r"\b(estat|incid)", fold(q)))
    ):
        return _rodalies(q)
    try:
        target, mime, content = _download(url, pdf_max_bytes=8_000_000)
    except SourceTooLarge as exc:
        return {"url": exc.url, "estat": "obrir_font", "extractes": [],
                "tipus_contingut": exc.mime, "avís": str(exc),
                "consultada": datetime.now(timezone.utc).isoformat()}
    if content.startswith(b"%PDF-"):
        return {"url": target, **_pdf_content(content, q, pagina_pdf, inici_text), "tipus_contingut": "application/pdf",
                "consultada": datetime.now(timezone.utc).isoformat()}
    if pagina_pdf is not None:
        return {"url": target, "estat": "no_es_pdf", "extractes": [], "tipus_contingut": mime,
                "consultada": datetime.now(timezone.utc).isoformat()}
    dogc = _dogc_document(target, q)
    if dogc is not None:
        return dogc
    if "text/html" not in mime and "application/xhtml+xml" not in mime:
        return {"url": target, "estat": "obrir_font", "extractes": [],
                "tipus_contingut": mime, "consultada": datetime.now(timezone.utc).isoformat()}

    soup = BeautifulSoup(content, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else target
    job_details = {}
    if (urlsplit(target).hostname == "web.gencat.cat" and "/treballar-generalitat/oposicions/" in urlsplit(target).path
            and soup.select_one('meta[name="codi"][content]') and soup.find("h1")):
        fields = {"codi": "codi", "non_convocatoria": "titol", "description": "descripcio", "tags": "estat_publicat",
                  "places": "places", "personal-type": "personal", "body": "cossos", "qualification": "titulacions",
                  "type": "sistema", "organizing-body": "organisme", "specific-group": "grup"}
        details = {}
        for key, name in fields.items():
            tag = soup.find("meta", attrs={"name": key})
            if tag and tag.get("content", "").strip():
                details[name] = tag["content"].strip()
        status = soup.select_one(".cell-inscription p")
        if status:
            details["estat_publicat"] = " ".join(status.stripped_strings)
        period = soup.select(".container-cell .content-date .text-date")
        if len(period) == 2:
            details["inscripcio_des_de"], details["inscripcio_fins"] = [d.get_text(strip=True) for d in period]
        sections = {}
        for anchor in soup.find("h1").find_all_next("a", href=True):
            link = urljoin(target, anchor["href"])
            label = " ".join(anchor.stripped_strings)
            if label and link.startswith(target.rstrip("/") + "/") and official_url(link):
                sections.setdefault(link, label)
        job_details = {"convocatoria": details,
                       "seccions": [{"titol": label, "url": link} for link, label in sections.items()]}
    if (urlsplit(target).hostname == "citasalut.gencat.cat" and "/Access/Login" in urlsplit(target).path
            and "CIP" in soup.get_text(" ", strip=True)):
        return {"url": target, "titol": title, "estat": "cal_identificador",
                "extractes": ["La pantalla d’accés demana el codi d’identificació personal (CIP)."],
                "disponibilitat": "no_verificada", "consultada": datetime.now(timezone.utc).isoformat()}
    if urlsplit(target).hostname == "citaprevia.serveiocupacio.gencat.cat":
        steps = [" ".join(e.stripped_strings) for e in soup.select("#textos-pasos [id^=texto-tab]")]
        if steps:
            return {"url": target, "titol": title, "estat": "interaccio_web", "passos_publicats": steps,
                    "extractes": [], "disponibilitat": "no_verificada",
                    "consultada": datetime.now(timezone.utc).isoformat()}
    if (re.match(r"(inicia sessio|iniciar sesion|inici de sessio|log in|sign in)\b", fold(title))
            and soup.select_one('input[type="password"]')):
        return {"url": target, "titol": clip(title, 220), "estat": "cal_identificacio",
                "extractes": [], "tipus_contingut": mime,
                "consultada": datetime.now(timezone.utc).isoformat()}
    if re.fullmatch(r"https://(?:www\.)?meteo\.cat/prediccio/municipal/[0-9]{6}/?", target):
        excerpts = _forecast_tables(soup, q)
        return {"url": target, "titol": clip(title, 220), "estat": "text_public" if excerpts else "obrir_font",
                "extractes": excerpts, "tipus_contingut": mime,
                "consultada": datetime.now(timezone.utc).isoformat()}
    main = soup.find("main") or soup.find(attrs={"role": "main"}) or soup.find("article") or soup.body
    if main is None:
        return {"url": target, "titol": clip(title, 220), "estat": "obrir_font", "extractes": [],
                "tipus_contingut": mime, "consultada": datetime.now(timezone.utc).isoformat()}
    for element in main.select("script, style, nav, footer, header, [hidden], [aria-hidden=true]"):
        element.decompose()
    controls = _form_controls(main)
    query = keywords(q or "")
    blocks = []
    for element in main.select("h1, h2, h3, p, li, tr"):
        if element.find(["p", "li", "tr"]):
            continue
        text = " ".join(element.get_text(" ", strip=True).split())
        if len(text) >= 18:
            blocks.append((len(query & keywords(text)), clip(text, 500)))
    if query and any(score for score, _ in blocks):
        blocks.sort(key=lambda block: block[0], reverse=True)
    excerpts = list(dict.fromkeys(text for _, text in blocks))[:12]
    return {"url": target, "titol": clip(title, 220), "estat": "text_public" if excerpts else "obrir_font",
            **job_details, "extractes": excerpts, "enllacos": _page_links(main, target, query),
            "controls_formulari": controls, "serveis_incrustats": _embedded_services(main, target),
            "tipus_contingut": mime,
            "consultada": datetime.now(timezone.utc).isoformat()}
