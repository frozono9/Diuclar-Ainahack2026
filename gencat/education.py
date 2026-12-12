"""Read the public school directory, initial seat offers and pre-enrolment calendars."""
import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from .discovery import _download, _municipalities, read_page
from .sports import named_options, rows
from .text import fold, words

DIRECTORY = "https://educacio.gencat.cat/ca/serveis-tramits/directoris-centres/"
ADMISSION = "https://preinscripcio.gencat.cat/ca/inici"
DATA = "https://analisi.transparenciacatalunya.cat/resource/"
DATASETS = {"centres": "kvmv-ahh4", "places_obligatoris": "vaht-2sjk", "places_postobligatoris": "ky5m-v7i9"}
LEVELS = tuple("einf1c einf2c epri eso batx aa01 cfpm ppas aa03 cfps ee ife pfi pa01 cfam pa02 cfas "
               "esdi escm escs adr crbc idi dane danp dans muse musp muss tegm tegs estr adults".split())
STAGES = (
    (r"\b(?:0 3|i0|i1|i2|bressol|guarderia)\b", "infantil-0-3", "einf1c"),
    (r"\b(?:3 6|i3|i4|i5|p3|p4|p5|parvulari|infantil)\b", "infantil-3-6", "einf2c"),
    (r"\bprimaria\b", "primaria", "epri"),
    (r"\b(?:eso|secundaria obligatoria)\b", "eso", "eso"),
    (r"\b(?:batxillerat|bachillerato)\b", "batxillerat", "batx"),
    (r"\b(?:arts plastiques|artes plasticas).*(?:grau mitja|grado medio)\b", "apd-grau-mitja", "cfam"),
    (r"\b(?:arts plastiques|artes plasticas).*(?:grau superior|grado superior)\b", "apd-grau-superior", "cfas"),
    (r"\b(?:curs preparatori|curs d acces).*(?:grau mitja|grado medio)\b", "curs-acces-grau-mitja", "ppas"),
    (r"\b(?:curs preparatori|curs d acces).*(?:grau superior|grado superior)\b", "curs-acces-grau-superior", "aa03"),
    (r"\b(?:grau mitja|grado medio|cfpm)\b", "fp-grau-mitja", "cfpm"),
    (r"\b(?:grau superior|grado superior|cfps)\b", "fp-grau-superior", "cfps"),
    (r"\b(?:musica i dansa|musica y danza)\b", "musica-dansa", "musp"),
    (r"\b(?:grau basic|grado basico)\b", "fp-basica", None),
    (r"\b(?:cursos? d especialitzacio|cursos? de especializacion)\b", "cursos-especialitzacio-fp", None),
    (r"\b(?:ensenyaments esportius|ensenanzas deportivas)\b", "esportius", None),
    (r"\barts esceniques\b", "arts-esceniques", None),
    (r"\b(?:artistics superiors|artisticos superiores)\b", "artistics-superiors", None),
    (r"\bpfi\b", "pfi", "pfi"),
    (r"\bife\b", "ife", "ife"),
    (r"\b(?:eoi|idiomes|idiomas)\b", "idiomes-eoi", "idi"),
    (r"\b(?:adults|adultos)\b", "educacio-adults", "adults"),
)
COMPULSORY_CODES = {"einf2c": "EINFLOE 2C", "epri": "EPRILOE", "eso": "ESO LOE"}


def education_route(question):
    text = " ".join(words(question))
    if re.search(r"\bpreinscri\w*\b", text) and not re.search(r"\b(?:universita\w*|universidad)\b", text):
        return ADMISSION
    if re.search(r"\b(?:centres? educatius?|centros? educativos?|escoles?|escola|colegios?|instituts?)\b", text):
        if re.search(r"\b(?:busc\w*|trobar|quins?|quines?|que|donde|on|llista|directori|places)\b", text):
            return DIRECTORY
    return None


def _town(place):
    if not place:
        return []
    municipalities = _municipalities()
    direct = municipalities.get(" ".join(words(place)))
    options = sorted(direct) if direct else named_options(place, municipalities)
    if not direct and len(options) > 1 and not re.search(r"\bLes\b", place):
        options = [(label, code) for label, code in options if fold(label) != "les"]
    return options


def lookup(mode, place, school, query, level, academic_year, offset, limit):
    directory = mode == "centres"
    source = DATA + DATASETS[mode] + ".json"
    result = {"mode": mode, "font": source, "portal": DIRECTORY if directory else ADMISSION,
              "files": [], "seguent": None}
    options = _town(place)
    if place and len(options) != 1:
        return {**result, "estat": "cal_municipi", "opcions": [name for name, _ in options]}
    filters = {}
    where = []
    if options:
        town, code = options[0]
        result["municipi"] = town
        if directory:
            filters["codi_municipi_6"] = code
        else:
            where.append(f"(codi_municipi_5 = '{code[:5]}' OR codi_municipi_5 = '{code}')")
    if school:
        filters["codi_centre"] = school
    if level:
        if directory:
            where.append(level + " IS NOT NULL")
        elif mode == "places_postobligatoris" and level in {"batx", "cfpm", "cfps", "cfam", "cfas", "pfi", "ife"}:
            where.append(f"codi_ensenyament LIKE '{level.upper()}%'")
        else:
            filters["codi_ensenyament"] = COMPULSORY_CODES.get(level, level)
    if query:
        filters["$q"] = query
    if where:
        filters["$where"] = " AND ".join(where)
    if not academic_year:
        _, latest = rows(source, **{"$select": "curs", "$order": "curs DESC", "$limit": 1})
        if not latest:
            return {**result, "estat": "sense_resultats"}
        academic_year = latest[0]["curs"]
    filters["curs"] = academic_year
    columns = "curs,codi_centre,denominaci_completa,nom_naturalesa,nom_titularitat,nom_municipi"
    if directory:
        columns += ",adre_a,codi_postal,tel_fon,e_mail_centre,url,nom_dm," + ",".join(LEVELS)
    else:
        columns += ",codi_ensenyament,nom_ensenyament,nivell,nombre_grups,nombre_places,places_ofertades_a_la"
        if mode == "places_postobligatoris":
            columns += ",torn"
    url, found = rows(source, **filters, **{"$select": columns, "$limit": limit + 1, "$offset": offset,
                                            "$order": "denominaci_completa,codi_centre,:id"})
    items = found[:limit]
    if directory:
        items = [{**{k: v for k, v in r.items() if k not in LEVELS},
                  "ensenyaments_autoritzats": [r[k] for k in LEVELS if r.get(k)]} for r in items]
    else:
        result["tipus_places"] = "oferta_inicial"
        result["vacants_actuals"] = "no_verificades"
    return {**result, "estat": "resultats_publicats" if items else "sense_resultats", "curs": academic_year,
            "url_consulta": url, "files": items, "seguent": offset + limit if len(found) > limit else None}


def _links(soup, url, stage=None):
    catalog = {}
    for anchor in soup.select("a[href]"):
        destination = urljoin(url, anchor["href"])
        parts = urlsplit(destination)
        match = re.fullmatch(r"/ca/estudis/([a-z0-9-]+)/(?:inici/|informat/calendari/)", parts.path)
        if parts.hostname != "preinscripcio.gencat.cat" or not match:
            continue
        slug = match[1]
        if stage and slug != stage:
            continue
        label = " ".join(anchor.stripped_strings)
        if label and (slug not in catalog or "/informat/calendari/" in parts.path):
            catalog[slug] = {"titol": label, "url": destination}
    return catalog


def calendar(stage, academic_year, action=None):
    portal, _, content = _download(ADMISSION)
    catalog = _links(BeautifulSoup(content, "html.parser"), portal)
    if not catalog:
        raise ValueError("No s’ha trobat el directori d’estudis.")
    base = {"portal": ADMISSION, "presentacio": "execucio_no_verificada", "files": []}
    if stage not in catalog:
        return {**base, "estat": "cal_ensenyament", "ensenyaments": [
            {"id": key, **value} for key, value in catalog.items()]}
    url, _, content = _download(catalog[stage]["url"])
    stage_page = BeautifulSoup(content, "html.parser")
    available = _links(stage_page, url, stage)
    actions = {}
    for anchor in stage_page.select("a[href]"):
        link = urljoin(url, anchor["href"])
        prefix = f"https://preinscripcio.gencat.cat/ca/estudis/{stage}/preinscriute/"
        if link in {prefix + "sollicitud/", prefix + "seguiment-sollicitud/"}:
            actions[link] = "sollicitud" if link == prefix + "sollicitud/" else "seguiment"
    base["accions"] = [{"operacio": operation, "url": link, "execucio": "no_verificada"}
                       for link, operation in actions.items()]
    if stage not in available or "/informat/calendari/" not in available[stage]["url"]:
        return {**base, "estat": "calendari_no_trobat", "font": url}
    url, _, content = _download(available[stage]["url"])
    soup = BeautifulSoup(content, "html.parser")
    base.update(font=url, ensenyament=stage)
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    cycle = re.search(r"\b20\d\d[-/]20\d\d\b", title)
    published_year = cycle[0].replace("-", "/") if cycle else None
    if academic_year and published_year != academic_year:
        return {**base, "estat": "curs_no_publicat", "curs_publicat": published_year, "curs_demanat": academic_year}
    if action:
        matching = next((item for item in base["accions"] if item["operacio"] == action), None)
        if not matching:
            return {**base, "estat": "accio_no_trobada", "curs_publicat": published_year}
        page = read_page(matching["url"], "formulari sol·licitud identificació digital preinscripció")
        excerpts = page["extractes"]
        content = " ".join(words(" ".join(excerpts)))
        methods = []
        if "amb identificacio digital" in content:
            methods.append("amb_identificacio_digital")
        if "sense identificacio digital" in content or "sense certificat digital" in content:
            methods.append("via_alternativa_publicada")
        details = {**matching, "metodes_publicats": methods, "lectura": page["estat"],
                   "enllacos": page.get("enllacos", []), "extractes": excerpts}
        return {**base, "estat": "guia_accio_publicada", "curs_publicat": published_year, "detall_accio": details}
    milestones = []
    for group in soup.select(".wrapper_llista_enllacIcones"):
        heading = group.find(["h2", "h3"])
        if not heading:
            continue
        for item in group.select(".content-col > p"):
            label = item.get_text(" ", strip=True)
            if re.search(r"\b20\d\d\b", label):
                milestones.append({"fase": heading.get_text(" ", strip=True), "termini": label})
    if not milestones:
        page = read_page(url, "calendari actuacions termini presentació sol·licituds centre")
        return {**base, "estat": "calendari_en_text", "curs_publicat": published_year,
                "files": [{"termini": text} for text in page.get("extractes", [])]}
    return {**base, "estat": "calendari_publicat", "curs_publicat": published_year, "files": milestones}


def chat_args(question, portal):
    text = " ".join(words(question))
    stage, level = next(((s, l) for pattern, s, l in STAGES if re.search(pattern, text)), (None, None))
    args = {"mode": "calendari"} if portal == ADMISSION else {"mode": "centres", "municipi": question}
    if portal == ADMISSION:
        if stage:
            args["nivell"] = stage
        if re.search(r"\b(?:seguiment|seguimiento|estat|estado|resultats?|admes\w*)\b", text):
            args["fase"] = "seguiment"
        elif re.search(r"\b(?:presentar|presento|apuntar|tramitar|faig|hago|fer)\b", text):
            args["fase"] = "sollicitud"
    else:
        if level:
            args["nivell"] = level
        if "places" in text or "plazas" in text:
            args["mode"] = "places_postobligatoris" if level and level not in COMPULSORY_CODES else "places_obligatoris"
        if code := re.search(r"\b\d{8}\b", question):
            args.pop("municipi", None)
            args["centre"] = code[0]
    if cycle := re.search(r"\b(20\d\d)[/-](20\d\d)\b", question):
        args["curs"] = "/".join(cycle.groups())
    return args
