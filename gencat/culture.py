"""Search cultural equipment, archives, heritage libraries and Visitmuseum."""
import re
from datetime import date, datetime, timedelta
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from .discovery import MADRID, _download, _municipalities
from .sports import named_options, rows
from .text import fold, words

DATA = "https://analisi.transparenciacatalunya.cat/resource/"
CULTURE = "https://analisi.transparenciacatalunya.cat/d/48s6-82h2"
AGENDA = "https://agenda.cultura.gencat.cat/"
VISIT = "https://visitmuseum.gencat.cat/ca/tots-els-museus"
DATASETS = {"equipaments": "48s6-82h2", "arxius": "igtv-wrij", "patrimoni_bibliografic": "v366-9743"}
FIELDS = {
    "equipaments": ("nom,tipus,subtipus,municipi,comarca,adre_a,tel_fon,adre_a_web,titularitat,"
                    "codicions_accessibilitat,lavabos_accessibles,places_aparcament_reservades,pla_accessibilitat,actualitzaci"),
    "arxius": ("nom,acr_nim,t_tol_agrupaci_,t_tol_descripci,municipi,comarca,tipus_via,adre_a_nom_via,"
               "adre_a_num_via,tel_fon,adre_a_web,horari_hivern,horari_estiu,acc_s,serveis,abast_cronol_gic,"
               "darrera_actualitzaci_de_les_dades"),
    "patrimoni_bibliografic": ("nom,tipologia,municipi,comarca,adreca,telefon,adreca_web,titularitat,descriptors,"
                              "fons,manuscrits,incunables,documents_segles_16_18"),
}
TYPES = {
    "museus": "Museus, col·leccions i centres d'interpretació",
    "biblioteques": "Biblioteques",
    "arxius": "Arxius",
    "centres_culturals": "Centres culturals: ateneus, centres cívics i cases de cultura",
    "cinemes": "Cinemes",
    "arts_visuals": "Espais d'arts visuals",
    "escenics_musicals": "Espais escènics i musicals",
    "fabriques_creacio": "Fàbriques de Creació",
    "altres": "Altres espais aptes per a ús cultural",
}


def _place(place):
    if not place:
        return []
    names = _municipalities()
    key = " ".join(words(place))
    exact = names.get(key)
    options = sorted(exact) if exact else named_options(place, names)
    if not exact and len(options) > 1 and not re.search(r"\bLes\b", place):
        options = [(name, code) for name, code in options if fold(name) != "les"]
    return options


def museum_index():
    source, _, body = _download(VISIT)
    soup = BeautifulSoup(body, "html.parser")
    entries = {}
    for anchor in soup.select('a[href^="/ca/museu/"]'):
        url = urljoin(source, anchor["href"])
        slug = urlsplit(url).path
        if not re.fullmatch(r"/ca/museu/[a-z0-9-]+", slug):
            continue
        title, info = anchor.find("h2"), anchor.parent.find("p")
        if not title or not info:
            continue
        town, *topics = [part.strip() for part in info.get_text(" ", strip=True).split("·")]
        entries[url] = {"nom": title.get_text(" ", strip=True), "municipi_publicat": town,
                        "temes": topics, "url": url}
    if not entries:
        raise ValueError("Índex de museus buit.")
    return list(entries.values())


def museum_details(entry):
    url, _, body = _download(entry["url"])
    soup = BeautifulSoup(body, "html.parser")
    info = next((urljoin(url, a["href"]) for a in soup.select("a[href]")
                 if a["href"] == urlsplit(url).path.rstrip("/") + "/informacio-i-mapa"), None)
    if not info:
        return {"estat": "fitxa_visita_no_publicada", "font": url}
    source, _, body = _download(info)
    soup = BeautifulSoup(body, "html.parser")
    fields = {}
    for selector, name in [("collapseContact", "contacte"), ("collapseSchedule", "horaris"),
                           ("collapseRates", "tarifes")]:
        panel = soup.find(id=selector)
        if panel:
            if text := panel.get_text("\n", strip=True):
                fields[name] = text
    return {"estat": "informacio_publicada" if fields else "informacio_no_extreta",
            "font": source, **fields, "disponibilitat_i_reserva": "no_verificades"}


def cultural(mode, place, query, kind, detail, offset, limit):
    options = _place(place)
    portal = VISIT if mode == "visitmuseum" else CULTURE
    if place and len(options) != 1:
        return {"estat": "cal_municipi", "mode": mode, "opcions": [name for name, _ in options],
                "files": [], "font": portal, "seguent": None}
    town, code = options[0] if options else (None, None)
    if mode == "visitmuseum":
        tokens = set(words(query or ""))
        selected = [entry for entry in museum_index()
                    if (not town or " ".join(words(town)) in
                        {" ".join(words(label)) for label in entry["municipi_publicat"].split(" / ")})
                    and tokens <= set(words(entry["nom"] + " " + " ".join(entry["temes"])))]
        exact = [r for r in selected if words(r["nom"]) == words(query or "")]
        if exact:
            selected = exact
        end = offset + limit
        entries = selected[offset:end]
        if detail and len(selected) == 1 and entries:
            entries = [{**entries[0], "visita": museum_details(entries[0])}]
        return {"mode": mode, "estat": "resultats_publicats" if entries else "sense_resultats",
                "files": entries, "font": VISIT, "total": len(selected), "seguent": end if end < len(selected) else None}
    source = DATA + DATASETS[mode] + ".json"
    filters = {}
    if town:
        if mode == "equipaments":
            filters["id_municipi"] = code
        elif mode == "arxius":
            filters["codi_ine"] = code
        else:
            filters["municipi"] = town
    if query:
        filters["$q"] = query
    if kind:
        filters["tipus"] = TYPES[kind]
    url, found = rows(source, **filters, **{"$select": FIELDS[mode], "$order": "nom,:id",
                                            "$offset": offset, "$limit": limit + 1})
    return {"mode": mode, "estat": "resultats_publicats" if found else "sense_resultats",
            "files": found[:limit], "font": source, "url_consulta": url, "municipi": town,
            "seguent": offset + limit if len(found) > limit else None}


def events(place, query, start, end, offset, limit):
    options = _place(place)
    source = DATA + "rhpv-yr4f.json"
    base = {"mode": "agenda", "font": source, "portal": AGENDA, "files": [], "seguent": None,
            "assistencia": "disponibilitat_no_verificada"}
    if place and len(options) != 1:
        return {**base, "estat": "cal_municipi", "opcions": [label for label, _ in options]}
    start = start or datetime.now(MADRID).date()
    end = end or start
    if end < start or end == date.max:
        raise ValueError("Interval de dates no admès.")
    following = (end + timedelta(days=1)).isoformat()
    predicates = [f"data_inici < '{following}T00:00:00' AND data_fi >= '{start.isoformat()}T00:00:00'"]
    if options:
        town, _ = options[0]
        variants = [words(town)]
        if variants[0][0] in {"el", "la", "l", "els", "les"}:
            variants.append(variants[0][1:])
        clauses = [f"municipi LIKE 'agenda:ubicacions/%/%/{'-'.join(tokens)}'" for tokens in variants]
        predicates.append("(" + " OR ".join(clauses) + ")")
        base["municipi"] = town
    params = {"$where": " AND ".join(predicates), "$order": "data_inici DESC,data_fi,denominaci,codi,:id",
              "$select": ("codi,denominaci,data_inici,data_fi,data_fi_aproximada,amagar_dates,municipi,espai,"
                          "horari,gratuita,entrades,linkbotoentrades,urlactivitat,modalitat"),
              "$limit": limit + 1, "$offset": offset}
    if query:
        params["$q"] = query
    url, values = rows(source, **params)
    return {**base, "estat": "resultats_publicats" if values else "sense_resultats",
            "des_de": start.isoformat(), "fins_a": end.isoformat(), "url_consulta": url,
            "files": values[:limit], "seguent": offset + limit if len(values) > limit else None}


def chat_args(question):
    text = " ".join(words(question))
    if re.search(r"\b(?:agenda cultural|activitats culturals|actividades culturales|cultural events)\b", text):
        args = {"mode": "agenda"}
        place = re.search(r"\b(?:a|en|in)\s+([A-ZÀ-Ü][^?,.]*?)(?=\s+(?:avui|dema|hoy|manana|el|del)\b|[?,.]|$)",
                          question)
        if place:
            args["municipi"] = place[1].strip()
        dates = re.findall(r"\b20\d{2}-\d{2}-\d{2}\b", question)
        if dates:
            args["des_de"] = dates[0]
            if len(dates) > 1:
                args["fins_a"] = dates[1]
        elif re.search(r"\b(?:dema|manana|tomorrow)\b", text):
            args["des_de"] = (datetime.now(MADRID).date() + timedelta(days=1)).isoformat()
        return args
    if not re.search(r"\b(?:quins?|quines?|qu[ei]|busc\w*|trobar|llista|directori|on|donde|horaris?|"
                     r"horarios?|tarifes?|adreca|acces|accessibilitat|visita)\b", text):
        return None
    if re.search(r"\b(?:arxius?|archivos?)\b", text) and not re.search(r"\b(?:digital|descarreg|descarg|fitxer)\w*\b", text):
        return {"mode": "arxius", "municipi": question}
    if re.search(r"\b(?:biblioteques|bibliotecas?)\b", text) and re.search(r"\bpatrimoni\w*\b", text):
        return {"mode": "patrimoni_bibliografic", "municipi": question}
    if re.search(r"\b(?:museus?|museos?)\b", text) and re.search(r"\b(?:horaris?|horarios?|tarifes?|visita)\b", text):
        name = re.search(r"\b(?:museu|museo)\s+(.+?)(?:[?!.]|$)", question, re.I)
        if name:
            suffix = re.split(r"\b(?:avui|dema|demà|hoy|manana|mañana)\b", name[1], flags=re.I)[0]
            return {"mode": "visitmuseum", "q": "museu " + suffix.strip(), "detall": True}
    patterns = {"museus": r"museus?|museos?", "biblioteques": r"biblioteques|bibliotecas?",
                "cinemes": r"cinemes?|cines?", "centres_culturals": r"centres? civics?|centros? civicos?",
                "escenics_musicals": r"teatres?|teatros?|sales? de concerts?"}
    for kind, pattern in patterns.items():
        if re.search(r"\b(?:" + pattern + r")\b", text):
            return {"mode": "equipaments", "municipi": question, "tipus": kind}
    return None
