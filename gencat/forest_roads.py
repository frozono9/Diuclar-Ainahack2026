"""Read the two kinds of drove roads in the published KMZ."""
from functools import lru_cache
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from bs4 import BeautifulSoup

from .discovery import _download
from .fishing import _distance, _projection
from .plant_health import _location_key, _page
from .text import words

SOURCE = "https://gencat.cat/agricultura/sig/bases/camram.kmz"
MAP = "https://analisi.transparenciacatalunya.cat/d/dvad-g4rw"
NS = {"k": "http://www.opengis.net/kml/2.2"}
KINDS = {"SDE_POT.eixos_principals": "eix_documentat", "SDE_POT.caminsRamaders": "classificat"}
FIELDS = {"CODI_INE": "codi_ine", "MUNICIPI": "municipi", "NOM_CAMI": "nom", "LONG_CLAS": "longitud_font",
          "AMPLADA": "amplada_font", "DOCUM_CLAS": "document_font", "DATA_CLAS": "data_classificacio_font",
          "DATA_PUBLI": "data_publicacio_font", "CODI_CAMI": "codi", "ESTAT": "estat_font"}


@lru_cache(maxsize=2)
def _features(hour):
    url, _, body = _download(SOURCE, max_bytes=8_000_000, timeout=20)
    with ZipFile(BytesIO(body)) as archive:
        info = archive.getinfo("doc.kml")
        if info.file_size > 16_000_000:
            raise ValueError("El mapa supera el límit de lectura.")
        with archive.open(info) as stream:
            data = stream.read(16_000_001)
    if len(data) > 16_000_000 or b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError("El document cartogràfic no té el format esperat.")
    root = ET.fromstring(data)
    result = []
    for folder in root.findall(".//k:Folder", NS):
        kind = KINDS.get(folder.findtext("k:name", namespaces=NS))
        if not kind:
            continue
        for feature in folder.findall("k:Placemark", NS):
            description = BeautifulSoup(feature.findtext("k:description", default="", namespaces=NS), "html.parser")
            fields = {}
            for row in description.select("tr"):
                cells = row.find_all("td", recursive=False)
                if len(cells) == 2 and (key := FIELDS.get(cells[0].get_text(" ", strip=True))):
                    fields[key] = cells[1].get_text(" ", strip=True)
            lines = []
            for coords in feature.findall(".//k:LineString/k:coordinates", NS):
                vertices = [tuple(map(float, pair.split(",")[:2])) for pair in (coords.text or "").split()]
                if len(vertices) >= 2:
                    lines.append(vertices)
            if not lines:
                continue
            xs, ys = zip(*(xy for line in lines for xy in line), strict=True)
            bounds = (min(xs), min(ys), max(xs), max(ys))
            result.append(({"id_font": feature.get("id"), "tipus": kind, **fields}, bounds, lines))
    if {fields["tipus"] for fields, _, _ in result} != set(KINDS.values()):
        raise ValueError("Falta una de les capes publicades de camins ramaders.")
    return url, result


def lookup(base, kind, query, code, town, point, radius, geometry, offset, limit, hour):
    source, features = _features(hour)
    terms = set(words(query or ""))
    if point:
        lat, lon = point
        projection = _projection()
        projected_point = projection.transform(lon, lat)
    rows = []
    for props, bounds, lines in features:
        if ((kind and props["tipus"] != kind) or (code and props.get("codi") != code)
                or (town and _location_key(props.get("municipi")) != _location_key(town))
                or not terms <= set(words(" ".join(str(v) for v in props.values())))):
            continue
        row = dict(props)
        if point:
            if not (bounds[0] - radius / 78000 <= lon <= bounds[2] + radius / 78000
                    and bounds[1] - radius / 110000 <= lat <= bounds[3] + radius / 110000):
                continue
            projected = []
            for line in lines:
                longitudes, latitudes = zip(*line, strict=True)
                projected.append(list(zip(*projection.transform(longitudes, latitudes), strict=True)))
            distance = _distance({"type": "MultiLineString", "coordinates": projected}, projected_point)
            if distance > radius:
                continue
            row["distancia_tram_m"] = round(distance, 1)
        if geometry:
            row["geometria"] = {"type": "MultiLineString", "coordinates": lines}
        rows.append(row)
    if point:
        rows.sort(key=lambda row: row["distancia_tram_m"])
    return _page({**base, "url_consulta": source, "visor": MAP, "radi_m": radius if point else None,
                  "eixos_sense_municipi": bool(town and kind != "classificat")}, rows, offset, limit)
