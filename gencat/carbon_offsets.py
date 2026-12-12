"""Published project and credit records from the voluntary offset programme."""
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from functools import lru_cache
from io import BytesIO
from time import time
from urllib.parse import urljoin, urlsplit

import httpx
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .discovery import MADRID, _download, official_url
from .environmental_assessment import _get
from .text import fold, words

PROGRAMME = "https://web.gencat.cat/ca/entitats/serveis-tramits/medi-ambient/programa-voluntari-compensacio-emissions-geh"
PURCHASE = PROGRAMME + "/comprar-credits-geh"
LEGACY = ("https://canviclimatic.gencat.cat/ca/ambits/mitigacio/"
          "programa-voluntari-de-compensacio-de-gasos-amb-efecte-dhivernacle/")
SALES = LEGACY + "resultats-programa/evolucio-venda-credits-geh/"
PROJECTS = LEGACY + "resultats-programa/entitats-socials-projectes-reduccio/"
CALL = ("https://tramits.gencat.cat/ca/tramits/tramits-temes/"
        "20467-Programa-voluntari-de-compensacio-demissions-de-gasos-amb-efecte-hivernacle")
SOURCES = {"bosses": PURCHASE, "credits_projectes": PURCHASE, "compres_publicades": SALES,
           "convocatories": PROJECTS, "compra": PURCHASE}
PROJECT_ID = re.compile(r"(20\d{2})\s*-\s*([A-Z]{1,8})\s*-\s*(\d{3})\s*-\s*(20\d{2})\s*-\s*B\s*(\d+)")
CREDITS = re.compile(r"(\d[\d.]*)\s+cr[eè]dits?\s+de\s+GEH", re.I)
POOL = re.compile(r"\bBossa\s+(\d+)\b", re.I)
YEAR = re.compile(r"\b20\d{2}\b")
MONTHS = ("gener", "febrer", "marc", "abril", "maig", "juny", "juliol", "agost", "setembre", "octubre", "novembre", "desembre")


def _text(node):
    return " ".join(node.get_text(" ", strip=True).split())


def _assets(source, node):
    for tag in node.select("a[href]"):
        url = urljoin(source, tag["href"])
        if url.startswith("http://"):
            url = "https://" + url[7:]
        if official_url(url):
            yield {"nom": re.split(r"\s*[.(]?\s*Obre en (?:una finestra|pestanya nova)", _text(tag))[0],
                   "url": url}


def _panels(source, main, pattern):
    for link in main.select("a[href^='#bloc']"):
        if (match := pattern.fullmatch(_text(link))) and (section := main.find(id=link["href"][1:])):
            yield int(match[1]), urljoin(source, link["href"]), section


def _purchase_section(page, title):
    heading = next((tag for tag in page.select("h2") if _text(tag) == title), None)
    if not heading:
        raise ValueError("La pàgina de compra ha canviat les seccions.")
    return heading.parent.parent


@lru_cache(maxsize=3)
def _purchase(hour):
    source, page = _get(PURCHASE)
    section = _purchase_section(page, "Consulteu els crèdits disponibles")
    assets = {}
    for row in _assets(source, page):
        if match := re.search(r"Fitxa-projectes-bossa-(\d+)\.pdf$", urlsplit(row["url"]).path, re.I):
            assets[int(match[1])] = row["url"]
    pools = []
    for item in section.select("li"):
        label = _text(item)
        if not (match := re.fullmatch(r"Bossa\s+(\d+)\s*\((exhaurida|disponible)\)\s*:\s*(.+)", label, re.I)):
            continue
        number = int(match[1])
        entry = {"bossa": number, "nom": f"Bossa {number}", "estat_font": match[2].lower(),
                 "anys_convocatoria_font": [int(year) for year in YEAR.findall(match[3])],
                 "url": source, "quantitat_disponible": None}
        if number in assets:
            entry["fitxa_projectes"] = assets[number]
        elif match[2].lower() == "disponible" and "compensacio.territori@gencat.cat" in _text(section):
            entry["estat_fitxa_projectes"] = "sollicitud_per_correu"
        pools.append(entry)
    if not pools:
        raise ValueError("La pàgina no ha retornat estats de bosses.")
    seller = next((urljoin(source, tag["href"]) for tag in page.select("a[href]")
                   if urlsplit(urljoin(source, tag["href"])).hostname == "www.sendeco2.com"), None)
    contact = _text(_purchase_section(page, "Contacte amb l’entitat de compravenda i compra de crèdits de GEH"))
    email = re.search(r"[\w.+-]+@sendeco2\.com\b", contact, re.I)
    price = _purchase_section(page, "Rebeu el pressupost")
    text = _text(price)
    match = re.search(r"(\d+(?:,\d+)?)\s*€\s+per\s+crèdit", text, re.I)
    return source, pools, {"url_operador_publicat": seller, "preu_base_eur_font": match[1] if match else None,
                           "correu_operador_publicat": email[0] if email else None,
                           "preu_final": "pendent_pressupost_operador", "unitat_credit_font": "t CO2e",
                           "components_preu": ["costos_transaccio", "IVA"],
                           "estat_compra": "no_verificada"}


def _clean_number(value):
    return int(value.replace(".", ""))


def _credit_rows(pdf, source, pool):
    entries = []
    for page_number, page in enumerate(pdf.pages, 1):
        text = " ".join(page.extract_text().split())
        entity = re.search(r"L[’']entitat social\s*(.+?)(?:\s*El project|\s+https?://)", text, re.I)
        last_end = 0
        for match in PROJECT_ID.finditer(text):
            if int(match[5]) != pool:
                continue
            section = text[last_end:match.start()]
            last_end = match.end()
            credits = re.split(r"crèdits?\s+de\s+GEH\s+generats\s+són\s*:", section, flags=re.I)[-1]
            amounts = [_clean_number(item[1]) for item in CREDITS.finditer(credits[-320:])]
            project = re.split(r"\b(?:L[’']altre projecte|El projecte de reducció d[’']emissions de GEH)"
                               r"|(?=\bEl projecte consisteix)", section, flags=re.I)
            description = re.split(r"L[’']informe de verificació|La reducció d[’']emissions|Els crèdits",
                                   project[-1], flags=re.I)[0].strip() if len(project) > 1 else None
            code = "-".join((*match.groups()[:4], "B" + match[5]))
            entries.append({"nom": code, "codi": code, "bossa": pool, "any_font": int(match[1]),
                            "credits_generats_font": sum(amounts) if amounts else None,
                            "entitat_extracte": entity[1].split(" https://")[0][:220].strip() if entity else None,
                            "projecte_extracte": description[:280] if description else None, "pagina": page_number,
                            "url": f"{source}#page={page_number}"})
    if not entries or len({row["codi"] for row in entries}) != len(entries):
        raise ValueError("La fitxa no ha retornat codis de projecte únics.")
    return entries


@lru_cache(maxsize=24)
def _read_credits(source, pool, hour):
    downloaded, _, content = _download(source, pdf_max_bytes=6_000_000, timeout=16)
    if not content.startswith(b"%PDF-"):
        raise ValueError("La fitxa de la bossa no ha retornat un PDF.")
    pdf = PdfReader(BytesIO(content))
    cover = " ".join(pdf.pages[0].extract_text().split())
    total = re.search(r"Total crèdits de GEH pels projectes de la Bossa\s+\d+\s*:\s*(\d[\d.]*)", cover, re.I)
    count = re.search(r"Total projectes Bossa\s+\d+\s*:\s*(\d+)", cover, re.I)
    entries = _credit_rows(pdf, downloaded, pool)
    observed = sum(row["credits_generats_font"] or 0 for row in entries)
    reported = _clean_number(total[1]) if total else None
    project_count = int(count[1]) if count else None
    metadata = {"bossa": pool, "url": downloaded, "credits_sumats_fitxes": observed, "credits_resum_font": reported,
                "projectes_llegits": len(entries), "projectes_resum_font": project_count,
                "estat_font": ("coincideix_amb_resum" if reported == observed and project_count == len(entries)
                               else "diferencia_amb_resum")}
    return metadata, entries


def _projects():
    source, soup = _get(PROJECTS)
    main = soup.select_one("main")
    if not main:
        raise ValueError("No s’ha trobat l’arxiu de projectes.")
    rows = []
    for year, link, panel in _panels(source, main, re.compile(r"Convocatòria (20\d{2})")):
        documents = list(_assets(source, panel))
        count = re.search(r"s.han aprovat\s+(\d+) projectes", _text(panel), re.I)
        rows.append({"nom": f"Convocatòria {year}", "any_font": year, "url": link, "documents": documents,
                     **({"projectes_aprovats_font": int(count[1])} if count else {})})
    if not rows:
        raise ValueError("L’arxiu no publica convocatòries llegibles.")
    return rows


def _published_call():
    source, soup = _get(CALL)
    main = soup.select_one("main")
    if not main:
        raise ValueError("La fitxa de la convocatòria no es pot llegir.")
    text = fold(_text(main))
    match = re.search(r"termini per presentar el document pin\s*:\s*del (\d{1,2}) d[e ’']+([a-z]+)"
                      r" al (\d{1,2}) d[e ’']+([a-z]+) de (20\d{2})", text)
    if not match:
        raise ValueError("La fitxa no ha publicat un termini PIN amb el format esperat.")
    year = int(match[5])
    start = date(year, MONTHS.index(match[2]) + 1, int(match[1]))
    end = date(year, MONTHS.index(match[4]) + 1, int(match[3]))
    today = datetime.now(MADRID).date()
    state = ("termini_publicat_finalitzat" if today > end else "termini_publicat_obert" if today >= start
             else "termini_publicat_futur")
    documents = [item for item in _assets(source, main) if f"/{year}" in item["nom"] and "Resolució" in item["nom"]]
    return {"nom": f"Convocatòria {year}", "any_font": year, "url": source, "documents": documents,
            "estat_font": state, "termini_pin_inici_font": start.isoformat(), "termini_pin_fi_font": end.isoformat()}


def _sales(pool):
    source, soup = _get(SALES)
    main = soup.select_one("main")
    if not main:
        raise ValueError("No s’ha trobat l’arxiu de vendes.")
    entries = []
    records_per_pool = {}
    for number, url, panel in _panels(source, main, POOL):
        if pool is not None and pool != number:
            continue
        count = 0
        for node in panel.select("li"):
            label = _text(node)
            match = re.fullmatch(r"(.+?)\s*:\s*(\d[\d.]*)\s+cr[eè]dits?\s+de\s+GEH\.?\s*", label, re.I)
            if match and not node.select("li"):
                entries.append({"nom": match[1], "credits_compra_publicada": _clean_number(match[2]),
                                "bossa": number, "url": url})
                count += 1
        records_per_pool[number] = count
    if not records_per_pool:
        raise ValueError("No s’han trobat bosses al llistat de vendes.")
    return entries, records_per_pool


def lookup(mode, query, year, pool, code, offset, limit):
    metadata = {}
    partial = False
    hour = int(time()) // 3600
    if mode in {"bosses", "compra", "credits_projectes"}:
        _, pools, operator = _purchase(hour)
        selected = [row for row in pools if pool is None or pool == row["bossa"]]
        metadata.update(operador=operator)
        if mode == "credits_projectes":
            def read(row):
                if not (url := row.get("fitxa_projectes")):
                    return {"bossa": row["bossa"], "url": row["url"],
                            "estat_font": row.get("estat_fitxa_projectes", "fitxa_no_enllacada")}, []
                try:
                    return _read_credits(url, row["bossa"], hour)
                except (httpx.HTTPError, PdfReadError, ValueError):
                    return {"bossa": row["bossa"], "url": url, "estat_font": "font_no_disponible"}, []
            with ThreadPoolExecutor(max_workers=4) as workers:
                loaded = list(workers.map(read, selected))
            metadata["auditoria_bosses"] = [audit for audit, _ in loaded]
            partial = any(audit["estat_font"] != "coincideix_amb_resum" for audit, _ in loaded)
            entries = [row for _, rows in loaded for row in rows]
        else:
            entries = selected
    elif mode == "compres_publicades":
        entries, counts = _sales(pool)
        metadata.update(files_llegides_per_bossa=counts, abast="compres_publicades_sense_total_de_mercat")
    else:
        entries = _projects()
        if year is None or year > max(row["any_font"] for row in entries):
            try:
                call = _published_call()
                if all(call["any_font"] != row["any_font"] for row in entries):
                    entries.insert(0, call)
            except (httpx.HTTPError, ValueError):
                partial = True
                metadata["font_convocatoria_pendent"] = CALL
    terms = set(words(query or ""))
    chosen = [row for row in entries if (not code or row.get("codi") == code)
              and (year is None or row.get("any_font") == year)
              and terms <= set(words(" ".join(row.get(key) or "" for key in ("nom", "entitat_extracte", "projecte_extracte"))))]
    status = "lectura_parcial" if partial else "resultats_publicats" if chosen else "sense_resultats"
    return {"mode": mode, "font": SOURCES[mode], "estat": status, "total": len(chosen), **metadata,
            "resultats": chosen[offset:offset + limit],
            "seguent": offset + limit if offset + limit < len(chosen) else None}


def arguments(question):
    text = fold(question)
    if re.search(r"\b(?:presentar|sollicitar|solicitar|eacat|tramitar|obrir|descarregar|descargar|"
                 r"model de certificat|model d.acord|manual de suport)\b", text):
        return None
    match = PROJECT_ID.search(question.upper())
    if match:
        return {"mode": "credits_projectes", "bossa": int(match[5]),
                "codi": "-".join((*match.groups()[:4], "B" + match[5]))}
    if not re.search(r"\b(?:credits? de (?:geh|carboni|carbono)|bossa de credits|programa voluntari de compensacio)\b", text):
        return None
    pool = re.search(r"\bbossa (\d{1,2})\b", text)
    result = {"bossa": int(pool[1])} if pool and 1 <= int(pool[1]) <= 50 else {}
    if re.search(r"\b(?:comprar|compra|preu|precio|pressupost|presupuesto)\b", text):
        return {"mode": "compra", **result}
    title = re.search(r'["«]([^"»]{2,180})["»]', question)
    if title:
        result["q"] = title[1]
    if re.search(r"\b(?:compres publicades|compradors|compradores|vendes)\b", text):
        return {"mode": "compres_publicades", **result}
    if re.search(r"\b(?:fitxa|projectes|proyectos)\b", text) and pool:
        return {"mode": "credits_projectes", **result}
    if re.search(r"\b(?:convocatoria|convocatories|projectes aprovats|proyectos aprobados)\b", text):
        year = YEAR.search(text)
        return {"mode": "convocatories", **({"any": int(year[0])} if year else {})}
    if re.search(r"\b(?:fitxes?|projectes|proyectos)\b", text):
        return {"mode": "credits_projectes", **result}
    return {"mode": "bosses", **result}
