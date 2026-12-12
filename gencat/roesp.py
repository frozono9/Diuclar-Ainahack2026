"""Read the Generalitat's public pesticide establishments search form."""
import re
import ssl

import httpx
import truststore
from bs4 import BeautifulSoup

from .text import fold, words

SOURCE = "https://aplicacions.agricultura.gencat.cat/darp_roesp/"
FORM = SOURCE + "Forms/PublicacioREGISTRE.aspx"
FIELDS = {"demarcacio": "Cmb_Demarcacions", "activitat": "Cmb_ActivitatsTitular",
          "branca": "Cmb_BranquesActivitat", "tipus_registre": "Cmb_TipusRegistres",
          "tipus_establiment": "Cmb_TipusEstabliments", "tipus_tractament": "Cmb_TipusTractaments",
          "classe_tractament": "Cmb_ClassesTractaments"}
CODE = r"[A-Z]{1,3}-[0-9]{2,6}-[A-Z]{1,3}"
EVENT = re.compile(r"javascript:__doPostBack\('(DataGrid1\$_ctl1\$_ctl\d{1,2})',''\)")


def _load(client, data=None):
    with client.stream("GET" if data is None else "POST", FORM, data=data) as response:
        response.raise_for_status()
        content = bytearray()
        for chunk in response.iter_bytes():
            content.extend(chunk)
            if len(content) > 750_000:
                raise ValueError("La resposta pública del ROESP supera el límit de lectura.")
        encoding = response.encoding or "utf-8"
    return BeautifulSoup(content.decode(encoding), "html.parser")


def _form(soup):
    form = soup.select_one("form[method='post']")
    if form is None:
        raise ValueError("El ROESP no ha retornat el formulari de consulta.")
    data = {node["name"]: node.get("value", "") for node in form.select("input[type='hidden'][name]")
            if node["name"] in {"__VIEWSTATE", "__VIEWSTATEGENERATOR", "__EVENTVALIDATION"}}
    if not all(data.get(key) for key in ("__VIEWSTATE", "__EVENTVALIDATION")):
        raise ValueError("El formulari no publica els camps esperats.")
    options = {}
    for key, field in FIELDS.items():
        select = form.find("select", attrs={"name": field})
        if select is None:
            raise ValueError("El formulari ha canviat els camps de cerca.")
        options[key] = {o.get_text(" ", strip=True): o["value"] for o in select.select("option[value]")}
    return data, options


def _read_results(soup):
    grid = soup.select_one("#DataGrid1")
    if grid is None:
        raise ValueError("El ROESP no ha publicat la taula esperada.")
    rows = grid.find_all("tr", recursive=False)
    if len(rows) < 3:
        raise ValueError("La taula del ROESP és incompleta.")
    page = rows[0].select_one("span")
    if page is None or not page.get_text(strip=True).isdigit():
        raise ValueError("La taula no publica la pàgina actual.")
    current = int(page.get_text(strip=True))
    available = []
    for anchor in rows[0].select("a[href]"):
        if event := EVENT.fullmatch(anchor["href"]):
            available.append((anchor.get_text(strip=True), event[1]))
    records = []
    for row in rows[2:-1]:
        cells = [cell.get_text(" ", strip=True) for cell in row.find_all("td", recursive=False)]
        if len(cells) >= 5 and all(cells[1:5]):
            records.append(dict(zip(("comarca", "municipi", "registre", "empresa"), cells[1:5], strict=True)))
    return current, available, records


def lookup(mode, name, code, filters, page):
    base = {"mode": mode, "font": SOURCE, "url_consulta": FORM}
    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    with httpx.Client(verify=context, timeout=13) as client:
        data, options = _form(_load(client))
        if mode == "opcions":
            return {**base, "estat": "opcions_publicades", "opcions": {k: list(v) for k, v in options.items()}}
        selected = {}
        for key, values in options.items():
            value = filters.get(key, "Tots")
            normalization = " ".join(words(value))
            option = next((v for label, v in values.items() if " ".join(words(label)) == normalization), None)
            if option is None:
                return {**base, "estat": "filtre_no_publicat", "camp": key, "opcions": list(values), "resultats": []}
            selected[FIELDS[key]] = option
        selected.update(tbEMPR_DES_EMPR=name or "", tbINSC_MAT_INSC=(code or "").upper())
        soup = _load(client, {**data, **selected, "Button_Cercar": "Cercar"})
        for _ in range(13):
            current, choices, rows = _read_results(soup)
            numbers = [int(label) for label, _ in choices if label.isdigit()]
            more = any(number > current for number in numbers) or bool(choices and choices[-1][0] == "..."
                       and (not numbers or max(numbers) <= ((current - 1) // 10 + 1) * 10)
                       and choices[-1] != choices[0])
            if current == page:
                return {**base, "estat": "resultats_publicats" if rows else "sense_resultats", "pagina": current,
                        "pagina_seguent": current + 1 if more else None, "resultats": rows}
            event = next((event for label, event in choices if label == str(page)), None)
            if event is None and numbers and page > max(numbers) and choices[-1][0] == "...":
                event = choices[-1][1]
            if event is None:
                return {**base, "estat": "pagina_no_publicada", "pagina": page, "resultats": []}
            data, _ = _form(soup)
            soup = _load(client, {**data, **selected, "__EVENTTARGET": event, "__EVENTARGUMENT": ""})
    return {**base, "estat": "pagina_no_verificada", "pagina": page, "resultats": []}


def arguments(question):
    text = fold(question)
    if "roesp" not in text or re.search(r"\b(?:alta|baixa|inscri\w*|tramitar|modifica\w*)\b", text):
        return None
    if code := re.search(rf"\b{CODE}\b", question, re.I):
        return {"registre": code[0].upper()}
    if name := re.search(r"\b(?:cerca|cercar|buscar|consulta|consultar)\s+(.+?)\s+(?:al|en el)\s+ROESP\b", question, re.I):
        if fold(name[1]) not in {"un establiment", "els establiments", "una empresa", "el registre"}:
            return {"q": name[1]}
    if re.search(r"\b(?:opcions|filtres|criteris)\b", text):
        return {"mode": "opcions"}
    return None
