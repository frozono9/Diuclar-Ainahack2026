"""Parse the advertised layers and fields of a public OGC WFS 2.0 service."""
import re
from xml.etree import ElementTree

WFS_NS = {"w": "http://www.opengis.net/wfs/2.0", "o": "http://www.opengis.net/ows/1.1"}
XSD_NS = {"x": "http://www.w3.org/2001/XMLSchema"}
CRS84 = "urn:ogc:def:crs:OGC:1.3:CRS84"
IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,95}")


def question_point(question):
    if point := re.search(r"(?<!\d)([+-]?\d{2}\.\d{3,})\s*[,;/]\s*([+-]?\d{1,2}\.\d{3,})(?!\d)", question):
        lat, lon = map(float, point.groups())
        if 40 <= lat <= 44 and -1 <= lon <= 4:
            return [lat, lon]
    return None


def layer_catalogue(raw, namespace):
    layers = {}
    parsed = ElementTree.fromstring(raw)
    for node in parsed.findall(".//w:FeatureType", WFS_NS):
        prefix, _, name = (node.findtext("w:Name", namespaces=WFS_NS) or "").partition(":")
        if prefix != namespace or not IDENTIFIER.fullmatch(name):
            continue
        corners = [node.findtext(f"o:WGS84BoundingBox/o:{label}Corner", namespaces=WFS_NS)
                   for label in ("Lower", "Upper")]
        layers[name] = {"capa": name, "titol_font": node.findtext("w:Title", namespaces=WFS_NS),
                        "descripcio_font": node.findtext("w:Abstract", namespaces=WFS_NS),
                        "crs_original": node.findtext("w:DefaultCRS", namespaces=WFS_NS),
                        "extensio_wgs84": [float(x) for corner in corners for x in corner.split()]
                        if all(corners) else None}
    if not layers:
        raise ValueError("El catàleg WFS és buit.")
    return layers


def layer_fields(raw):
    parsed = ElementTree.fromstring(raw)
    nodes = parsed.findall(".//x:sequence/x:element", XSD_NS)
    return {name: node.get("type", "") for node in nodes
            if (name := node.get("name")) and IDENTIFIER.fullmatch(name)}
