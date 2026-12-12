"""Public sports entity records and professional qualification information."""
import re
from functools import lru_cache

from .sports import BASE, rows
from .text import fold, words

ENTITY_SEARCH = "https://esport.gencat.cat/ca/arees_dactuacio/entitats-esportives/cercador-dentitats/"
QUALIFICATIONS = ("https://esport.gencat.cat/ca/arees_dactuacio/professionals-de-lesport/"
                  "titulacions-certificats-acces-inscripcio-ROPEC/index.html")
ROPEC = ("https://esport.gencat.cat/ca/arees_dactuacio/professionals-de-lesport/"
         "registre-oficial-de-professionals-de-lesport-de-catalunya-ropec/")
ROPEC_PROCEDURE = "https://tramits.gencat.cat/ca/tramits/tramits-temes/Registre-oficial-de-professionals-de-lesport-de-Catalunya"
EMPLOYER_GUIDE = "https://esport.gencat.cat/ca/SG_Esport/consell-catala-de-lesport/preguntes-frequents/formacio-ece/"
EMPLOYER_FORM = ("https://ovt.gencat.cat/gsitfc/AppJava/generic/conqxsGeneric.do?"
                 "webFormId=31&topicLevel1ByURL.id=1138&topicLevel2ByURL.id=1163&topicLevel3ByURL.id=&topicLevel3.id=18900")
OUTDOOR_CENSUS = ("https://esport.gencat.cat/ca/arees_dactuacio/entitats-esportives/"
                  "cens-dorganitzadors-dactivitats-fisicoesportivesss-i-medi-natural/")
OUTDOOR_PROCEDURE = "https://tramits.gencat.cat/ca/tramits/tramits-temes/24585_Cens-dOrganitzadors-dActivitats-Fisicoesportives-en-el-Medi-Natural"
DATASETS = {"entitats": "qrgc-u7pk", "titulacions": "3hui-vjf5", "estadistiques_ropec": "qybi-qijg"}
SOURCES = {"entitats": ENTITY_SEARCH, "titulacions": QUALIFICATIONS, "estadistiques_ropec": ROPEC, "informacio_ropec": ROPEC,
           "verificacio_ropec": EMPLOYER_GUIDE, "cens_medi_natural": OUTDOOR_CENSUS}
ENTITY_FIELDS = "n_m_registre,nom_entitat,adre_a,cp,municipi,comarca,tipus_entitat,modalitats"
QUALIFICATION_FIELDS = "professi,codi,nom_del_t_tol_o_certificat"
PROFESSIONS = {
    "director": ("Director/a esportiu/va", "Directors esportius"),
    "entrenador": ("Entrenador/a esportiu/iva", "Entrenadors esportius"),
    "monitor": ("Monitor/a esportiu/va", "Monitors esportius"),
    "professor": ("Professor/a educació física", "Professors d'Educació Física"),
}


def _normal(value):
    return " ".join(words(value or ""))


def _registration(value):
    label = (value or "").strip()
    if label.isdecimal():
        return label.lstrip("0") or "0"
    return _normal(label)


def _has_modality(labels, query):
    return any(query in {_normal(label), _normal(label.split("(", 1)[0])}
               for label in re.split(r",\s*(?![^()]*\))", labels or ""))


def _source_rows(dataset, **params):
    return rows(BASE + dataset + ".json", **params)


@lru_cache(maxsize=4)
def _table(mode, day):
    dataset = DATASETS[mode]
    fields = ENTITY_FIELDS if mode == "entitats" else QUALIFICATION_FIELDS
    result = []
    seen = set()
    for offset in range(0, 100_000, 4000):
        _, page = _source_rows(dataset, **{"$select": f"{fields},:id as fila_font",
                                         "$order": ":id", "$limit": 4000, "$offset": offset})
        for row in page:
            identifier = row.pop("fila_font")
            if identifier in seen:
                raise ValueError("La font ha canviat durant la lectura.")
            seen.add(identifier)
            result.append(row)
        if len(page) < 4000:
            return result
    raise ValueError("El registre supera el límit de lectura.")


def _profession(value, index):
    if not value:
        return None
    key = _normal(value)
    for alias, names in PROFESSIONS.items():
        if key in {_normal(name) for name in names} or re.match(rf"^{alias}(?:a|s|es)?(?:\b|$)", key):
            return names[index]
    return ""


def _published_filter(value, field, table):
    """Resolve filters against source labels before passing them into SoQL."""
    _, choices = _source_rows(DATASETS[table], **{"$select": f"distinct {field}",
                                                  "$where": f"{field} is not null", "$limit": 2000})
    return next((row[field] for row in choices if _normal(row[field]) == _normal(value)), "")


def _literal(value):
    return "'" + value.replace("'", "''") + "'"


def _statistics(profession, county, modality, active):
    selected = _profession(profession, 1)
    filters = [] if active == "totes" else ["data_baixa_reg is " + ("null" if active == "actives" else "not null")]
    if selected == "":
        return []
    if selected:
        filters.append("professio = " + _literal(selected))
    for value, field in ((county, "comarca"), (modality, "modalitat")):
        if value:
            label = _published_filter(value, field, "estadistiques_ropec")
            if not label:
                return []
            filters.append(f"{field} = " + _literal(label))
    params = {"$select": "professio,count(*) as inscripcions", "$group": "professio", "$order": "professio", "$limit": 20}
    if filters:
        params["$where"] = " and ".join(filters)
    _, records = _source_rows(DATASETS["estadistiques_ropec"], **params)
    return [{**row, "inscripcions": int(row["inscripcions"])} for row in records]


def lookup(mode, *, query, registration, town, county, category, modality, postcode,
           profession, code, active, offset, limit, day):
    base = {"mode": mode, "font": SOURCES[mode], "resultats": [], "seguent": None}
    if mode == "verificacio_ropec":
        return {**base, "estat": "canal_oficial", "url_consulta": EMPLOYER_FORM, "execucio": "no_verificada"}
    if mode == "informacio_ropec":
        return {**base, "estat": "guia_publicada", "url_tramit": ROPEC_PROCEDURE,
                "professions": [names[1] for names in PROFESSIONS.values()]}
    if mode == "cens_medi_natural":
        return {**base, "estat": "consulta_publica_no_verificada", "url_tramit": OUTDOOR_PROCEDURE}
    base["font_dades"] = "https://analisi.transparenciacatalunya.cat/d/" + DATASETS[mode]
    if mode == "estadistiques_ropec":
        found = _statistics(profession, county, modality, active)
        base.update(inscripcions=sum(r["inscripcions"] for r in found), estat_ropec=active)
    else:
        needle = _normal(query)
        if mode == "entitats":
            needle = re.sub(r"^f\s?c\b", "futbol club", needle)
            tokens = set(needle.split())
            sport = _normal(modality)
            fields = {"municipi": town, "comarca": county, "tipus_entitat": category, "cp": postcode}
            wanted = {f: _normal(value) for f, value in fields.items() if value}
            identifier = _registration(registration)
            found = [r for r in _table(mode, day)
                     if all(_normal(r.get(f)) == v for f, v in wanted.items())
                     and (not identifier or _registration(r.get("n_m_registre")) == identifier)
                     and tokens <= set(_normal(r.get("nom_entitat")).split())
                     and (not sport or _has_modality(r.get("modalitats"), sport))]
            found.sort(key=lambda r: (_normal(r.get("nom_entitat")) != needle, _normal(r.get("nom_entitat")),
                                      r.get("n_m_registre", "")))
        else:
            selected = _profession(profession, 0)
            tokens = set(needle.split())
            found = [r for r in _table(mode, day)
                     if (selected is None or selected == r.get("professi"))
                     and (not code or fold(r.get("codi", "")) == fold(code))
                     and tokens <= set(_normal(r.get("nom_del_t_tol_o_certificat")).split())]
            found.sort(key=lambda r: (r.get("professi", ""), r.get("codi", ""),
                                      r.get("nom_del_t_tol_o_certificat", "")))
    return {**base, "estat": "resultats_publicats" if found else "sense_resultats",
            "total": len(found), "resultats": found[offset:offset + limit],
            "seguent": offset + limit if offset + limit < len(found) else None}


def arguments(question):
    text = fold(question).replace("’", "'").strip(" ?!.")
    if re.search(r"\b(?:recurs d'alcada|recurso de alzada)\b", text):
        return None
    count_request = re.search(r"\b(?:quants|quantes|cuantos|cuantas|estadistiques|estadisticas)\b", text)
    qualifications = re.search(r"\b(?:titulacio(?:ns?)?|titulaciones?|titol|titulo|formacio|formacion|certificats|"
                               r"certificados|certificat que dona acces|certificado que da acceso)\b", text)
    if not (count_request or qualifications) and re.search(
            r"\b(?:inscriure|inscric|inscribirme|adscriure|adscripcio|adscripcion|registrar|donar|duplicat|duplicado|modificar|canviar|actualitzar|"
            r"baixa|baja|cancellar|cancelar|sollicitar|solicitar|presentar)\b", text):
        return None
    if re.search(r"\bcens\b.*\bmedi natural\b|\bregistro\b.*\bactividades\b.*\bmedio natural\b", text):
        return {"mode": "cens_medi_natural"}
    if re.search(r"\bropec\b|registre oficial de professionals de l'esport|registro oficial de profesionales del deporte", text):
        mode = "informacio_ropec"
        if qualifications:
            mode = "titulacions"
        elif count_request or re.search(r"\binscripcions\b", text):
            mode = "estadistiques_ropec"
        elif re.search(r"\b(?:verificar|comprovar|comprobar|inscrit[ae]?s?|inscrit[oa]s?|registrad[oa]s?|treballadors|trabajadores)\b", text):
            mode = "verificacio_ropec"
        result = {"mode": mode}
        if mode in {"titulacions", "estadistiques_ropec"}:
            if profession := re.search(r"\b(director|entrenador|monitor|professor|profesor)(?:a|s|es)?\b", text):
                result["professio"] = profession[1].replace("profesor", "professor")
        if mode == "titulacions" and (title := re.search(r'[«“"]([^»”"]+)[»”"]', question)):
            result["q"] = title[1]
        if mode == "estadistiques_ropec":
            if region := re.search(r"\bcomarca (?:de l'|del? )?(.+)$", text):
                result["comarca"] = region[1]
            if re.search(r"\b(?:inactives?|inactivas?|donades de baixa)\b", text):
                result["estat_ropec"] = "baixes"
        return result
    if clubs := re.search(r"\bclub(?:s|es) de (.+?) (?:a|en) (.+)$", text):
        return {"mode": "entitats", "tipus": "Clubs i Associacions Esportives",
                "modalitat": clubs[1], "municipi": clubs[2]}
    registry = re.search(r"\bregistre d'entitats esportives\b|\bregistro de entidades deportivas\b|\bree\b", text)
    named = re.search(r"\b(?:de|del|dels) (?:l'|la |el )?((?:futbol club|f\s?c\b|club|unio|agrupacio|associacio|federacio) .+)$", text)
    if registry or (named and re.search(r"\bnum(?:ero)?\.? de registre\b", text)):
        if re.search(r"\b(?:certificat|certificado|certificacio)\b", text):
            return None
        if number := re.search(r"\b\d{1,7}\b", text):
            return {"mode": "entitats", "registre": number[0]}
        if named:
            return {"mode": "entitats", "q": named[1]}
        if registry and (subject := re.search(
                r"\b((?:futbol club|f\s?c\b|club|unio|agrupacio|associacio|federacio) .+?)\s+(?:al|en el|en)\s+(?:ree|registre|registro)\b", text)):
            return {"mode": "entitats", "q": subject[1]}
        return {"mode": "entitats"}
    return None
