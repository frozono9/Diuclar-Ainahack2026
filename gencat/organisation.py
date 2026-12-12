"""Search the Generalitat's published organisation hierarchy and contact cards."""
import json
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from time import time

import httpx

from .discovery import _download
from .environmental_assessment import _get
from .justice import _place
from .text import words

ORGANIGRAM = "https://web.gencat.cat/ca/generalitat/com-ens-organitzem/organigrama"
DETAIL = ("https://web.gencat.cat/ca/generalitat/com-ens-organitzem/adreces-i-telefons/"
          "detall-adreces-i-telefons?objectID=")
DATASET = "https://analisi.transparenciacatalunya.cat/d/czns-gsc6"
API = "https://analisi.transparenciacatalunya.cat/resource/czns-gsc6.json"
BRANCHES = {"sim": "17056", "oavd": "17174", "restaurativa": "17166"}
FIELDS = ("id,nom,carrec,resp,iddep,dep,idpare,datacreacio,data_modificacio,pob,com,adreca,cp")
PLACE_FIELDS = {"pob": "municipi", "com": "comarca", "adreca": "adreca", "cp": "codi_postal"}


def _label(node):
    return " ".join(node.get_text(" ", strip=True).split()) if node else ""


def _matches(query, value):
    return set(words(query or "")) <= set(words(value or ""))


@lru_cache(maxsize=3)
def _index(hour):
    limit = 5000
    offset = 0
    units = {}
    children = defaultdict(list)
    while True:
        _, _, body = _download(API, max_bytes=5_000_000, timeout=20,
                               params={"$limit": limit, "$offset": offset,
                                       "$select": FIELDS, "$order": "id,nom,pob,adreca,:id"})
        page = json.loads(body)
        if not isinstance(page, list):
            raise ValueError("Format inesperat del conjunt d’organismes.")
        for row in page:
            code = row["id"]
            if code not in units:
                units[code] = {"codi": code, "nom": row["nom"], "departament": row.get("dep"),
                               "codi_departament": row.get("iddep"), "codi_superior": row.get("idpare"),
                               "carrec_font": row.get("carrec"), "responsable_font": row.get("resp"),
                               "data_modificacio_font": row.get("data_modificacio", "").split("T")[0] or None,
                               "seus": [], "url": DETAIL + code}
                children[row.get("idpare")].append(code)
            place = {dest: row[src] for src, dest in PLACE_FIELDS.items() if row.get(src)}
            if place and place not in units[code]["seus"]:
                units[code]["seus"].append(place)
        offset += len(page)
        if len(page) < limit:
            break

    # The export sometimes repeats a location with the street address omitted.
    for unit in units.values():
        complete = {(row.get("municipi"), row.get("codi_postal")) for row in unit["seus"] if row.get("adreca")}
        unit["seus"] = [row for row in unit["seus"] if row.get("adreca")
                        or (row.get("municipi"), row.get("codi_postal")) not in complete]
    return units, children, offset


def _contact_sites(main):
    sites = []
    for group in main.select("[class~='dades-estructurades-@info-practica'] ul.js-summary-list-items"):
        site = {}
        for item in group.select("li.dades-estructurades__item"):
            title = " ".join(words(_label(item.select_one(".dades-estructurades__row-title"))))
            node = item.select_one(".dades-estructurades__row-description")
            content = _label(node)
            if not content:
                continue
            if title == "adreca":
                site["adreca"] = content
            elif title == "cp i territori":
                if location := re.fullmatch(r"(\d{5})\s+(.+)", content):
                    site.update(codi_postal=location[1], municipi=location[2])
                else:
                    site["territori_font"] = content
            elif title == "telefon":
                site.setdefault("telefons", []).append(content)
            elif title == "correu electronic":
                emails = [tag["href"][7:].split("?", 1)[0] for tag in node.select("a[href^='mailto:']")]
                if emails:
                    site["correus"] = emails
            elif title in {"horari", "horari d atencio"}:
                site["horari_font"] = content
        if site:
            sites.append(site)
    return sites


@lru_cache(maxsize=120)
def _contacts(code, hour):
    source, soup = _get(DETAIL + code)
    title = _label(soup.select_one(".secondary-header__title"))
    main = soup.select_one(".js-search-detail-container")
    if not title or main is None:
        raise ValueError("La fitxa no mostra dades estructurades.")
    stamp = re.search(r"Data d.actualització\s*:\s*(\d{2}-\d{2}-\d{4})", _label(main))
    functions = []
    for heading in main.select("h2"):
        if _label(heading) == "Funcions":
            body = heading.find_parent(class_="title-text").find_next_sibling()
            text = _label(body)
            if text:
                functions.append(text)
    return source, title, stamp[1] if stamp else None, _contact_sites(main), functions


def _with_contacts(unit, town, hour):
    known = unit["seus"]
    try:
        source, title, stamp, sites, functions = _contacts(unit["codi"], hour)
    except (httpx.HTTPError, ValueError, AttributeError):
        return {**unit, "estat_fitxa": "font_no_disponible"}
    if not _matches(unit["nom"], title) and not _matches(title, unit["nom"]):
        return {**unit, "estat_fitxa": "fitxa_no_concordant"}
    known_towns = {_place(site.get("municipi", "")) for site in sites}
    locations = (sites + [row for row in known if _place(row.get("municipi", "")) not in known_towns]) if sites else known
    if town:
        locations = [place for place in locations if _place(place.get("municipi", "")) == _place(town)]
    return {**unit, "url": source, "seus": locations, "data_fitxa_font": stamp, "funcions": functions,
            "estat_fitxa": "correcte" if sites else "sense_contactes_publicats"}


def _chain(code, units):
    parents = []
    seen = {code}
    parent = units[code]["codi_superior"]
    while parent in units and parent not in seen:
        seen.add(parent)
        parents.append(parent)
        parent = units[parent]["codi_superior"]
    if parent in seen:
        state = "cicle_organigrama"
    elif parent and parent != "0":
        state = "superior_no_publicat"
    else:
        state = "completa"
    return parents, state, parent if state != "completa" else None


def _child_codes(code, children, recursive):
    found = []
    seen = {code}
    pending = list(children.get(code, []))
    for child in pending:
        if child not in seen:
            seen.add(child)
            found.append(child)
            if recursive:
                pending.extend(children.get(child, []))
    return found


def lookup(mode, code, query, department, town, recursive, contacts, start, limit):
    hour = int(time()) // 3600
    base = {"mode": mode, "font": ORGANIGRAM, "font_dades": DATASET, "resultats": [], "seguent": None}
    try:
        units, children, rows = _index(hour)
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return {**base, "estat": "font_no_disponible"}
    base.update(total_organismes_font=len(units), files_font=rows)
    if code:
        if code not in units and (mode != "unitats" or code not in children):
            return {**base, "estat": "codi_no_publicat", "total": 0, "fitxa": DETAIL + code}
        base["organisme"] = units[code]["nom"] if code in units else None
        base["codi_organisme"] = code
    if mode == "fitxa":
        selected = [code]
    elif mode == "unitats":
        selected = _child_codes(code, children, recursive)
    elif mode == "superiors":
        selected, state, unresolved = _chain(code, units)
        base.update(estat_cadena=state, codi_superior_pendent=unresolved)
    else:
        selected = units
    matched = []
    place_key = _place(town) if town else None
    for identifier in selected:
        row = units[identifier]
        if department and not _matches(department, row["departament"]):
            continue
        if query and not _matches(query, row["nom"]):
            continue
        sites = [site for site in row["seus"] if _place(site.get("municipi", "")) == place_key] if place_key else row["seus"]
        if place_key and not sites:
            continue
        matched.append({**row, "seus": sites, "unitats_directes": len(children.get(identifier, [])),
                        "estat_fitxa": "pendent_consulta"})
    if query and mode == "cerca":
        key = " ".join(words(query))
        matched.sort(key=lambda row: (0 if " ".join(words(row["nom"])) == key else 1,
                                      len(words(row["nom"])), row["nom"], row["codi"]))
    elif mode != "superiors":
        matched.sort(key=lambda row: (row["nom"], row["codi"]))
    end = start + limit
    visible = matched[start:end]
    if visible and (contacts or mode == "fitxa"):
        with ThreadPoolExecutor(max_workers=5) as pool:
            visible = list(pool.map(lambda row: _with_contacts(row, town, hour), visible))
    return {**base, "estat": "correcte" if matched else "sense_resultats", "total": len(matched),
            "resultats": visible, "seguent": end if end < len(matched) else None}


def arguments(question):
    text = " ".join(words(question))
    for pattern, branch in (
        (r"oficin(?:a|es) d atencio a (?:les victimes|la victima) del delicte|oavd", "oavd"),
        (r"serveis? d informacio mediadora|oficin(?:a|es) sim (?:de mediacio|d informacio)|sim de mediacio", "sim"),
        (r"equips? de justicia restaurativa", "restaurativa"),
    ):
        if re.search(rf"\b(?:{pattern})\b", text):
            return {"mode": "unitats", "codi": BRANCHES[branch], "contactes": True}
    if match := re.search(r"\b(?:organisme|organismo|organigrama)(?: (?:amb codi|codi|amb id|id))? (\d{1,9})\b", text):
        mode = "superiors" if re.search(r"\b(?:depen|superiors)\b", text) else "unitats" if "unitats" in text else "fitxa"
        return {"mode": mode, "codi": match[1]}
    if match := re.search(r"\borganigrama (?:del|de l|de la|de|d)\s+(.+)$", text):
        return {"mode": "cerca", "q": match[1]}
    return {"mode": "cerca"} if text in {"organigrama", "organigrama generalitat"} else None
