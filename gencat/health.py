"""Find public health facilities and provide official routes for individual services."""
import re

from .education import _town
from .sports import BASE, rows
from .text import words

DIRECTORY = "https://catsalut.gencat.cat/ca/centres-sanitaris/cercador/"
ASSIGNMENT = "https://catsalut.gencat.cat/ca/centres-sanitaris/quin-cap-correspon-a-una-adreca/"
APPOINTMENT = "https://citasalut.gencat.cat/PPM/Access/Login"
APPOINTMENT_GUIDE = "https://tramits.gencat.cat/ca/tramits/tramits-temes/8420_-_Demanar_hora_al_metge"
PHARMACY = "https://catsalut.gencat.cat/ca/serveis-sanitaris/atencio-farmaceutica/index.html"
CUAP = "https://catsalut.gencat.cat/ca/serveis-sanitaris/urgencies-mediques/cuap/index.html"
DATASETS = {"centres": "8gmd-gz7i", "establiments": "nrmq-ytje", "dentals": "67jd-4x4g"}
PORTALS = {"centres": DIRECTORY, "establiments": PHARMACY, "dentals": DIRECTORY,
           "cap_assignat": ASSIGNMENT, "cita": APPOINTMENT, "guardia": PHARMACY, "cuap": CUAP}
CENTRE_TYPES = {"cap": 1, "atencio_continuada": 2, "hospital": 3, "atencio_intermedia": 4,
                "salut_mental": 5, "drogodependencies": 6, "intercanvi_xeringues": 7}
ESTABLISHMENT_TYPES = {"farmacia": "F", "optica": "V", "ortopedia": "P",
                       "audioprotesi": "A", "farmaciola": "R"}

CLASSIFIERS = (
    ("centres", "atencio_continuada", r"atencio continuada|atencion continuada"),
    ("centres", "atencio_intermedia", r"sociosanitar\w*|atencio intermedia|atencion intermedia"),
    ("centres", "salut_mental", r"salut mental|salud mental"),
    ("centres", "drogodependencies", r"drogodepend\w*"),
    ("centres", "intercanvi_xeringues", r"intercanvi de xeringues|intercambio de jeringas"),
    ("centres", "hospital", r"hospitals?|hospitales"),
    ("centres", "cap", r"cap|caps|ambulator\w*|consultor\w* locals?|atenci[o]n? primaria|primary care"),
    ("centres", None, r"centres? sanitaris?|centros? sanitarios?|health cent(?:er|re)s?"),
    ("establiments", "farmacia", r"farmaci(?:a|es|as)|pharmac(?:y|ies)"),
    ("establiments", "farmaciola", r"farmacioles?|farmaciolas?"),
    ("establiments", "optica", r"opti(?:ca|ques|cas)|opticians?"),
    ("establiments", "ortopedia", r"ortopedi(?:a|es|as)"),
    ("establiments", "audioprotesi", r"audioprotes\w*"),
    ("dentals", None, r"clini(?:ca|ques|cas) dental\w*|dentist\w*|dental clinics?"),
)


def chat_args(question):
    text = " ".join(words(question))
    if re.search(r"\bcap\b", text) and re.search(
        r"\b(?:correspon\w*|assigna\w*|asigna\w*|domicili\w*|em toca|me toca|assigned)\b", text
    ):
        return {"mode": "cap_assignat"}
    if re.search(r"\b(?:cita|demanar hora|pedir hora|appointment)\b", text) and re.search(
        r"\b(?:cap|metg\w*|medic\w*|pediat\w*|inferm\w*|doctor\w*|cita de salut)\b", text
    ):
        return {"mode": "cita"}
    if re.search(r"\b(?:farmaci\w*|pharmac\w*)\b", text) and re.search(
        r"\b(?:guardia|guardies|oberta|obertes|abierta|abiertas|open|on duty)\b", text
    ):
        return {"mode": "guardia"}
    if re.search(r"\b(?:ajuts?|subvenc\w*|denunci\w*|renov\w*|reclam\w*|canvi\w*|cambiar)\b", text):
        return None
    location = re.search(
        r"\b(?:on|donde|where|adreca|direccion|address|telefon\w*|phone|llista|directori\w*|"
        r"quin\w*|que|cuales|which|busc\w*|troba\w*|find|near|prop|cerca)\b|"
        r"\b(?:a|en|in|de|del)\s+\w+", text
    )
    if not location:
        return None
    if re.search(r"\bcuaps?\b|\bcentre d urgencies d atencio primaria\b", text):
        return {"mode": "cuap"}
    for mode, kind, pattern in CLASSIFIERS:
        if re.search(rf"\b(?:{pattern})\b", text):
            if kind == "cap" and not re.search(r"\bCAPS?\b", question):
                translated = r"\b(?:caps|el cap|un cap|ambulator\w*|consultor\w* locals?|atenci[o]n? primaria|primary care)\b"
                if not re.search(translated, text):
                    continue
            args = {"mode": mode, "municipi": question}
            if kind:
                args["tipus"] = kind
            if kind == "cap" and (name := re.search(r"\b(CAP [A-ZÀ-Ü][\w’'-]*(?: [A-ZÀ-Ü][\w’'-]*)*)[?!.]*$", question)):
                args.pop("municipi")
                args["q"] = name[1]
            return args
    return None


def handoff(mode):
    messages = {
        "cap_assignat": ("cerca_adreca_al_portal",
                         "Introdueix l’adreça al cercador oficial per consultar quin CAP correspon al domicili."),
        "cita": ("cal_identificador",
                 "Obre Cita de salut i introdueix-hi el CIP de la targeta sanitària. El portal indica el canal del teu CAP."),
        "guardia": ("torns_no_verificats",
                    "Obre la guia de CatSalut i tria la província per consultar les farmàcies de guàrdia."),
        "cuap": ("directori_cuap_no_verificat",
                 "Obre el llistat de CUAP i CAP amb atenció continuada de CatSalut per comprovar el centre i l’horari."),
    }
    status, message = messages[mode]
    return {"mode": mode, "estat": status, "avis": message,
            "font": APPOINTMENT_GUIDE if mode == "cita" else PORTALS[mode], "url": PORTALS[mode],
            "files": [], "seguent": None}


def lookup(mode, place, query, kind, offset, limit):
    dataset = DATASETS[mode]
    result = {"mode": mode, "font": "https://analisi.transparenciacatalunya.cat/d/" + dataset,
              "portal": PORTALS[mode], "files": [], "seguent": None,
              "horari_i_disponibilitat": "no_verificats"}
    options = _town(place)
    if place and len(options) != 1:
        return {**result, "estat": "cal_municipi", "opcions": [name for name, _ in options]}
    where = []
    filters = {}
    town, code = options[0] if options else (None, None)
    if town:
        result["municipi"] = town
    if query:
        filters["$q"] = query
    if mode == "centres":
        prefix = "Salut|Centres sanitaris|"
        where.append(f"categoria LIKE '%{prefix}{CENTRE_TYPES[kind]}. %'" if kind else f"categoria LIKE '%{prefix}%'")
        if code:
            where.append(f"codi_municipi in ('{code}', '{int(code)}')")
        columns = "idequipament,nom,categoria,via,cpostal,poblacio,telefon1,web,data_modificacio,latitud,longitud"
        order = "nom,idequipament"
    else:
        if code:
            filters["municipi_codi"] = code[:5]
        common = "telefon,tipus_via_nom,via_nom,numero_via,codi_postal,municipi_nom"
        if mode == "dentals":
            columns = "centre_codi,centre_nom," + common
            order = "centre_nom,centre_codi"
        else:
            columns = "establiment_codi,establiment_nom,tipus_establiment_nom," + common
            order = "establiment_nom,establiment_codi"
            if kind:
                filters["tipus_establiment_codi"] = ESTABLISHMENT_TYPES[kind]
    if where:
        filters["$where"] = " AND ".join(where)
    url, found = rows(BASE + dataset + ".json", **filters, **{"$select": columns, "$limit": limit + 1,
                      "$offset": offset, "$order": order + ",:id"})
    return {**result, "estat": "resultats_publicats" if found else "sense_resultats",
            "url_consulta": url, "files": found[:limit], "seguent": offset + limit if len(found) > limit else None}
