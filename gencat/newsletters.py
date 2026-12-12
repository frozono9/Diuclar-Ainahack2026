"""Read the subscription options the Generalitat currently publishes."""
from urllib.parse import quote, urljoin

from bs4 import BeautifulSoup

from .directories import reader_status
from .discovery import _download, official_url, public_query
from .text import fold, terms, words

FORM = "https://butlletins.gencat.cat/pres_push/AppJava/invitationautoregister.do"
ACCOUNT = "https://butlletins.gencat.cat/pres_push/AppJava/inici.do"


REQUEST_WORDS = set(terms("com puc em quiero puedo subscriure subscriurem subscripció subscriure’m donar alta "
                          "suscribir suscribirme suscripción apuntar apuntarme rebre recibir voldria butlletí "
                          "butlletins boletín boletines newsletter newsletters gencat generalitat quins disponibles "
                          "publicats hi ha teniu hay disponibles buscar cercar sobre al dia"))


def newsletters(query, offset, limit):
    url, _, content = _download(FORM)
    soup = BeautifulSoup(content, "html.parser")
    controls = soup.select('input[type="checkbox"][name="selectedOtherSubscriptions"]')
    if not controls:
        raise ValueError("El formulari no mostra cap subscripció.")
    tokens = set(terms(query or "")) - REQUEST_WORDS
    phrase = " " + " ".join(words(query or "")) + " "
    ranked = []
    for field in controls:
        item = field.find_parent("li")
        link = item.select_one(".titol a") if item else None
        if link is None:
            raise ValueError("Opció de subscripció sense títol.")
        title = link.get_text(" ", strip=True)
        description = item.select_one(".FW_DescripcioBox")
        description = " ".join(description.stripped_strings) if description else ""
        title_terms = set(terms(title))
        named = bool(title_terms - REQUEST_WORDS) and " " + " ".join(words(title)) + " " in phrase
        if not named and tokens and not tokens <= title_terms | set(terms(description)):
            continue
        destination = urljoin(url, link.get("href", ""))
        row = {"id": field["value"], "titol": title, "llengua": link.get("lang"), "descripcio": description}
        if field.get("id"):
            row["subscripcio"] = FORM + "#" + quote(field["id"], safe="")
        if link.has_attr("href") and official_url(destination) and public_query(destination):
            row["informacio"] = destination
            row["lectura_informacio"] = reader_status(destination)["resultat"]
        ranked.append(((fold(title) == fold(query or ""), named, len(tokens & title_terms)), row))
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    end = offset + limit
    return {"total": len(ranked), "butlletins": [item for _, item in ranked[offset:end]],
            "seguent": end if end < len(ranked) else None, "formulari_subscripcio": FORM,
            "gestio_del_compte": ACCOUNT}
