"""Passenger guidance and public documents published by transport authorities."""
import re
from datetime import date, datetime, timedelta
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from .digital import inventory
from .discovery import MADRID, _download, official_url
from .text import fold, words

AIR = "https://consum.gencat.cat/ca/els-meus-drets/transport-aeri/"
RAIL = "https://transport.ec.europa.eu/transport-themes/passenger-rights/rail-passenger-rights_en"
ROAD = "https://territori.gencat.cat/ca/03_infraestructures_i_mobilitat/activitats_i_professionals_del_transport/junta_arbitral_del_transport/"
SEA = "https://sede.transportes.gob.es/areas-actividad/marina-mercantemaritimo/reclamaciones-pasajeros-que-viajan-mar-vias-navegables"
AWARDS = ROAD + "laudes/"
RODALIES = "https://rodalies.gencat.cat/ca/atencio_al_client/"
CERTIFICATES = RODALIES + "justificants-de-retard/"
ROUTES = {"aeri": AIR, "ferrocarril": RAIL, "carretera": ROAD, "maritim": SEA,
          "laudes": AWARDS, "justificants_rodalies": CERTIFICATES}

AIR_OPERATIONS = {
    "general": ("passatgers-aeri-aerolinia", "passatgers-aesa-reclamacio", "passatgers-equipatge"),
    "equipatge": ("passatgers-equipatge",),
    "vol": ("passatgers-aeri-aerolinia", "passatgers-aesa-reclamacio"),
    "estat": ("passatgers-aesa-estat",),
}
RAIL_OPERATIONS = {
    "rodalies": ("passatgers-rodalies-reclamacio", "passatgers-rodalies-xpress", "passatgers-rodalies-perduts"),
    "fgc": ("passatgers-fgc-reclamacio", "passatgers-fgc-justificant", "passatgers-fgc-perduts"),
    "tmb": ("passatgers-tmb-reclamacio",),
}


def guidance(mode, incident, operator):
    board = ("passatgers-junta-reclamacio", "passatgers-junta-estat")
    if mode == "aeri":
        operations = AIR_OPERATIONS[incident]
    elif mode == "ferrocarril":
        if operator:
            operations = (*RAIL_OPERATIONS[operator], *board)
        else:
            operations = (*(ids[0] for ids in RAIL_OPERATIONS.values()), *board)
    elif mode == "carretera":
        operations = ("passatgers-tmb-reclamacio", *board) if operator == "tmb" else board
    else:
        operations = ("passatgers-maritim-reclamacio",)
    return {"mode": mode, "font": ROUTES[mode], "estat": "canals_publicats", "competencia": "no_verificada",
            "operacions": [inventory(None, key, None, 0, 1)["operacions"][0] for key in operations]}


def documents(mode, query, day, offset, limit):
    source, _, body = _download(ROUTES[mode], timeout=15)
    soup = BeautifulSoup(body, "html.parser")
    certificates = mode == "justificants_rodalies"
    records = []
    seen = set()
    for anchor in soup.select("main a[href], article a[href]"):
        url = urljoin(source, anchor["href"])
        path = urlsplit(url).path
        title = anchor.get_text(" ", strip=True)
        if not path.lower().endswith(".pdf") or not official_url(url) or not title or url in seen:
            continue
        record = {"titol": title, "url": url}
        if certificates:
            match = re.search(r"/Justificants/(\d{4})/(\d{2})_(\d{2})\.pdf$", path, re.I)
            if not match or not fold(title).startswith("justificant"):
                continue
            try:
                record["dia"] = date(*map(int, match.groups())).isoformat()
            except ValueError:
                continue
        elif not anchor.select_one(".list-group-item-wrapper-content"):
            continue
        seen.add(url)
        records.append(record)
    if not records:
        raise ValueError("La font no ha retornat documents llegibles.")
    if certificates:
        records.sort(key=lambda row: row["dia"], reverse=True)
        window = {"des_de": records[-1]["dia"], "fins_a": records[0]["dia"]}
        records = [row for row in records if day is None or row["dia"] == day.isoformat()]
    else:
        window = {}
        tokens = set(words(query or ""))
        records = [row for row in records if tokens <= set(words(row["titol"]))]
    end = offset + limit
    return {"mode": mode, "font": source, "estat": "documents_publicats" if records else "sense_coincidencies",
            "files": records[offset:end], "total": len(records), "seguent": end if end < len(records) else None,
            "abast": "dates_visibles_al_portal" if certificates else "recull_publicat", **window}


def chat_args(question):
    key = " ".join(words(question))
    if re.search(r"\b(?:laudes?|laudos?)\b", key) and re.search(r"\b(?:transport|transporte|ports|mercaderies)\b", key):
        query = re.search(r'[«“"]([^»”"]+)[»”"]', question)
        return {"mode": "laudes", **({"q": query[1]} if query else {})}
    if re.search(r"\b(?:justificant\w*|certificat\w*|justificante\w*)\b", key) and re.search(r"\b(?:rodalies|cercanias)\b", key):
        iso = re.search(r"\b\d{4}-\d{2}-\d{2}\b", question)
        if iso:
            try:
                return {"mode": "justificants_rodalies", "dia": date.fromisoformat(iso[0]).isoformat()}
            except ValueError:
                return None
        relative = re.search(r"\b(?:hoy|avui|ahir|ayer)\b", key)
        if relative:
            day = datetime.now(MADRID).date() - timedelta(days=int(relative[0] in {"ahir", "ayer"}))
            return {"mode": "justificants_rodalies", "dia": day.isoformat()}
        return {"mode": "justificants_rodalies"}
    rights = re.search(r"\b(?:drets|derechos|reclam\w*|queix\w*|queja\w*|compensaci\w*|reembors\w*|reembols\w*)\b", key)
    air = re.search(
        r"\b(?:avions?|aerolin\w*|aeroports?|aeropuertos?|vols|vuelos?|aeri|aereo|(?:el|un|meu|del) vol|"
        r"vol (?:cancell\w*|retard\w*))\b", key,
    )
    if air and (rights or re.search(
        r"\b(?:retard\w*|retras\w*|cancel\w*|equipatge|equipaje|maleta|deneg\w*|embarcam\w*)\b", key
    )):
        incident = "equipatge" if re.search(r"\b(?:equipatge|equipaje|maleta)\b", key) else "vol"
        return {"mode": "aeri", "incidencia": incident}
    if not rights:
        return None
    if re.search(r"\b(?:ferrocarril|trens?|trenes?|rodalies|cercanias|fgc|metro)\b", key):
        operator = re.search(r"\b(?:rodalies|cercanias|fgc|tmb|metro)\b", key)
        if not operator:
            return {"mode": "ferrocarril"}
        return {"mode": "ferrocarril", "operador": {"cercanias": "rodalies", "metro": "tmb"}.get(operator[0], operator[0])}
    if re.search(r"\b(?:autobus\w*|autocar\w*|taxi\w*|tramvi\w*|bus|transport terrestre|transporte terrestre)\b", key):
        return {"mode": "carretera", **({"operador": "tmb"} if "tmb" in key.split() else {})}
    if re.search(r"\b(?:ferri\w*|ferry|vaixell\w*|barco\w*|maritim\w*)\b", key):
        return {"mode": "maritim"}
    return None
