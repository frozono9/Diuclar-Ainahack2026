"""Public non-food product notifications in Spain's RAPNA portal."""
import base64
import json
import ssl

import httpx
import truststore

from .discovery import _download, _pdf_content

PORTAL = "https://servicios.consumo.gob.es/rapnaPublic/#/public/"
API = "https://servicios.consumo.gob.es/rapnaBEPublic/listadoPublico/"
ROUTES = {
    "rapna": PORTAL + "nuevas", "rapna_arxiu": PORTAL + "antiguas",
    "rapna_filtres": PORTAL + "nuevas", "rapna_document": PORTAL + "antiguas",
}
CURRENT_COLUMNS = {
    "identificador": "referencia", "nombrePublicacionWeb": "titol", "categoria.nombre": "categoria",
    "organoActuante.descripcion": "organ_notificador", "fechaPublicadaWeb": "data_publicacio",
    "peligroPublicacionWeb": "tipus_risc", "textoPublicacionWeb": "risc_publicat",
    "medidasPublicacionWeb": "mesures_publicades",
}
HISTORICAL_FIELDS = {
    "identificador": "referencia", "nombre": "titol", "categoria": "categoria",
    "organoActuante": "organ_notificador", "fechaAlta": "data_alta", "documento": "document_publicat",
}


def _client():
    return httpx.Client(verify=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT), timeout=15,
                        headers={"User-Agent": "Gencat-MCP/0.1 (public search)"})


def _post(client, endpoint, payload, max_bytes=2_000_000):
    with client.stream("POST", endpoint, json=payload) as response:
        response.raise_for_status()
        if "application/json" not in response.headers.get("content-type", ""):
            raise ValueError("RAPNA no ha retornat les dades JSON esperades.")
        body = bytearray()
        for chunk in response.iter_bytes():
            body.extend(chunk)
            if len(body) > max_bytes:
                raise ValueError("La pàgina de RAPNA supera el límit de lectura.")
    return json.loads(body)


def _read_page(client, endpoint, page, size, filters):
    data = _post(client, endpoint, {**filters, "pageNumber": page, "pageSize": size})
    if (not isinstance(data, dict) or data.get("number") != page or data.get("size") != size
            or not isinstance(data.get("content"), list) or not isinstance(data.get("totalElements"), int)):
        raise ValueError("El cercador de RAPNA no ha retornat la pàgina esperada.")
    return data


def _current_row(row):
    # RAPNA prepends six metadata columns when ordered by published web date.
    if not isinstance(row, list) or len(row) != len(CURRENT_COLUMNS) + 6 or not isinstance(row[0], int):
        raise ValueError("L’estructura de la notificació RAPNA ha canviat.")
    item = {field: value for field, value in zip(CURRENT_COLUMNS.values(), row[6:]) if value}
    return {**item, "url": PORTAL + f"notificacion/{row[0]}"}


def _historical_row(row):
    if not isinstance(row, dict) or row.get("publicada") is not True:
        raise ValueError("RAPNA ha retornat una fila antiga sense estat públic verificat.")
    item = {label: row[field] for field, label in HISTORICAL_FIELDS.items() if row.get(field)}
    return {**item, "url": ROUTES["rapna_arxiu"]}


def filters_catalogue(offset, limit):
    records = []
    sources = []
    for kind, route in (("categoria", "categoria"), ("organ", "organoActuante")):
        source, _, body = _download(API + route, timeout=15)
        data = json.loads(body)
        if not isinstance(data, list):
            raise ValueError("RAPNA no ha retornat el catàleg esperat.")
        sources.append(source)
        for row in data:
            if row.get("borrado") or not row.get("nombre"):
                continue
            if kind == "organ" and row.get("tipo") == "CE":
                continue
            records.append({"classe": kind, "codi": row["id"], "titol": row["nombre"],
                            "descripcio": row.get("descripcion"), "url": source})
    end = offset + limit
    return {"estat": "filtres_publicats", "tipus": "rapna_filtres", "font": ROUTES["rapna_filtres"],
            "fonts_filtres": sources, "files": records[offset:end], "total": len(records),
            "seguent": end if end < len(records) else None}


def search(kind, query, year, reference, risk, start, end, category, agency, offset, limit):
    old = kind == "rapna_arxiu"
    if old:
        fields = {"nombreAntigua": query, "anoAntigua": year, "identificadorAntigua": reference,
                  "fechaAltaAntiguaInicio": start, "fechaAltaAntiguaFin": end}
    else:
        fields = {"productoPublico": query, "anoPublico": year, "identificadorPublico": reference,
                  "riesgoPublico": risk, "fechaPublicadaWebInicioPublico": start,
                  "fechaPublicadaWebFinPublico": end, "categoriaPublico": [category] if category else None,
                  "organoPublico": [agency] if agency else None}
    criteria = {key: value for key, value in fields.items() if value is not None}
    criteria.update(sortBy="fechaAlta" if old else "fechaPublicadaWeb", sortOrder="desc")
    if not old:
        criteria["columnas"] = "".join(", T0." + column for column in CURRENT_COLUMNS)
    endpoint = API + ("notificacionAntigua" if old else "notificacion")
    page, skip = divmod(offset, limit)
    with _client() as client:
        first = _read_page(client, endpoint, page, limit, criteria)
        total = first["totalElements"]
        rows = first["content"][skip:]
        if skip and first.get("hasNext") is True:
            second = _read_page(client, endpoint, page + 1, limit, criteria)
            if second["totalElements"] != total:
                raise ValueError("El llistat de RAPNA ha canviat durant la consulta.")
            rows.extend(second["content"][:limit - len(rows)])
    parse = _historical_row if old else _current_row
    return {"estat": "avisos_publicats" if rows else "sense_coincidencies", "tipus": kind,
            "font": ROUTES[kind], "font_dades": endpoint, "files": [parse(row) for row in rows], "total": total,
            "seguent": offset + limit if offset + limit < total else None,
            "idioma_font": "es", "camp_data": "alta" if old else "publicacio_web",
            "abast": "arxiu_anterior_al_2022_03_31" if old else "registre_actual_de_notificacions_publiques"}



def historical_document(reference, page):
    base = {"tipus": "rapna_document", "font": ROUTES["rapna_document"], "files": [], "seguent": None,
            "referencia": reference}
    with _client() as client:
        result = _read_page(client, API + "notificacionAntigua", 0, 10,
                            {"identificadorAntigua": reference, "sortBy": "fechaAlta", "sortOrder": "desc"})
        rows = [row for row in result["content"] if row.get("identificador") == reference and row.get("publicada") is True]
        if len(rows) != 1 or result["totalElements"] > 10:
            return {**base, "estat": "referencia_no_identificada"}
        row = rows[0]
        base.update(files=[_historical_row(row)], pagina=page)
        if not row.get("documento"):
            return {**base, "estat": "sense_document_publicat"}
        # Use the identifier and filename from the matching public catalogue record.
        data = _post(client, API + "fichero", {"document": row["documento"], "notificacion": row["id"],
                                             "type": "DOC", "antigua": True}, max_bytes=12_000_000)
    if not isinstance(data, dict) or data.get("code") not in (0, "0") or not isinstance(data.get("data"), str):
        return {**base, "estat": "document_no_disponible"}
    try:
        content = base64.b64decode(data["data"], validate=True)
    except ValueError:
        return {**base, "estat": "document_no_disponible"}
    if not content.startswith(b"%PDF-"):
        return {**base, "estat": "document_no_disponible"}
    result = _pdf_content(content, None, page_number=page)
    return {**base, **result, "pagina_seguent": page + 1 if page < result.get("total_pagines", 0) else None}
