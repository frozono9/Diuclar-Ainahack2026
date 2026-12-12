"""Turn the flat mpt8-vn6c snapshot (one row per tràmit × modalitat × pas) into clean records.

Output: data/build/catalog.json, a list of fitxes. Each fitxa is a tràmit (or a curated card)
with its modalitats and their passos, every pas tagged with a canonical action type.
"""
import datetime as dt
import json
import pathlib
import re
from collections import defaultdict

from .text import clip, fold, repair

ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
BUILD = DATA / "build"

# Canonical step types the assistant reasons about (order = precedence when matching).
STEP_TYPES = [
    ("estat", r"estat|seguiment"),
    ("resposta", r"resposta|resolucio|notificacio"),
    ("recurs", r"recurs|reclama|allegac"),
    ("pagament", r"pagament|paga|taxa|abona"),
    ("aportar", r"aport|adjunt|esmen|requeriment|complement"),
    ("justificar", r"justific"),
    ("comunicar", r"comunic|modific|baixa|renunci|canvi"),
    ("cita", r"\bcita\b"),
    ("sollicitar", r"sollicit|demana|present|inscri|obte|tramita|renova|declara|registra"),
]


def step_type(title, n):
    folded = fold(title or "")
    for name, pattern in STEP_TYPES:
        if re.search(pattern, folded):
            return name
    return "sollicitar" if n == 1 else "altre"


def date(value):
    return value[:10] if value else None


def latest_snapshot():
    snaps = sorted(DATA.glob("snapshot-*/manifest.json"))
    if not snaps:
        raise SystemExit("No snapshot: run `python -m gencat.snapshot` first.")
    return snaps[-1].parent


def channels(row):
    out = {}
    url = row.get("canal_internet_platcorp_url") or row.get("canal_internet_platdep_url")
    if isinstance(url, dict):
        url = url.get("url")
    if row.get("canal_internet_descripcio") or url:
        out["internet"] = {"text": clip(repair(row.get("canal_internet_descripcio")), 400), "url": url}
    for key, name in (("canal_presencial_descripcio", "presencial"), ("canal_telefonic_descripcio", "telefon"),
                      ("canal_videoatencio_descripcio", "videoatencio"), ("canal_correu_postal_descripcio", "correu")):
        if row.get(key):
            out[name] = {"text": clip(repair(row[key]), 400)}
    return out


def build_tramit(rows, today):
    first = rows[0]
    url = (first.get("urls") or {}).get("url", "").split("|")[0] or None
    mods = {}
    for row in rows:
        title = repair(row.get("modalitat_titol")) or repair(first.get("t_tol"))
        mod = mods.setdefault(title, {
            "titol": title,
            "terminis": clip(repair(row.get("modalitat_terminis")), 300),
            "taxes": clip(repair(row.get("modalitat_taxes")), 300),
            "requisits": clip(repair(row.get("modalitat_requisits")), 1200),
            "documentacio": clip(repair(row.get("modalitat_documentacio")), 1500),
            "passos": {},
        })
        n = int(row.get("pas_id") or 1)
        if n in mod["passos"]:
            continue
        window = [(date(row.get(f"pas_termini{i}_inici")), date(row.get(f"pas_termini{i}_fi"))) for i in range(1, 5)]
        window = [w for w in window if w[0] or w[1]]
        mod["passos"][n] = {
            "n": n,
            "titol": repair(row.get("pas_titol")) or ("Sol·licitar" if n == 1 else f"Pas {n}"),
            "tipus": step_type(row.get("pas_titol"), n),
            "descripcio": clip(repair(row.get("pas_descripcio")), 700),
            "avis": clip(repair(row.get("pas_avis")), 300),
            "canals": channels(row),
            "terminis": [{"inici": a, "fi": b} for a, b in window],
        }
    modalitats = []
    for i, mod in enumerate(mods.values(), 1):
        mod["n"] = i
        mod["passos"] = [mod["passos"][k] for k in sorted(mod["passos"])]
        modalitats.append(mod)
    windows = [w for m in modalitats for p in m["passos"] for w in p["terminis"]]
    if windows:
        is_open = any((w["inici"] or "0000") <= today <= (w["fi"] or "9999") for w in windows)
        upcoming = sorted(w["inici"] for w in windows if w["inici"] and w["inici"] > today)
        termini = {"obert": is_open, "proper_inici": upcoming[0] if upcoming else None,
                   "darrer_fi": max((w["fi"] for w in windows if w["fi"]), default=None)}
    else:
        termini = {"obert": None}  # no window = can be requested any time (per modalitat_terminis)
    return {
        "id": first["id"],
        "kind": "tramit",
        "titol": repair(first.get("t_tol")),
        "que_es": clip(repair(first.get("que_es")), 600),
        "a_qui": clip(repair(first.get("a_qui_va_dirigit")), 300),
        "tipus": first.get("tipus"),
        "perfils": [p.strip() for p in (first.get("perfils") or "").split("|") if p.strip() and p != "null"],
        "categories": [c for c in (first.get("categories") or "").split("|") if c and c != "Per temes"],
        "ambit": first.get("ambit_competencial"),
        "organisme": first.get("organisme_promotor_nom"),
        "per_internet": first.get("per_internet") == "S",
        "url": url,
        "termini": termini,
        "modalitats": modalitats,
    }


def build(snapshot=None, today=None):
    snapshot = pathlib.Path(snapshot) if snapshot else latest_snapshot()
    today = today or dt.date.today().isoformat()
    rows = json.loads((snapshot / "mpt8-vn6c.json").read_text())
    groups, titles = defaultdict(list), defaultdict(dict)
    for row in rows:
        lang = row.get("idioma")
        if lang == "ca":
            groups[row["id"]].append(row)
        elif lang in ("es", "oc", "en") and row.get("t_tol"):
            titles[row["id"]].setdefault(lang, row["t_tol"])
    # Keep the source order of modalitats (the official page order); passos are ordered by pas_id later.
    fitxes = []
    for tid, rs in groups.items():
        fitxa = build_tramit(rs, today)
        fitxa["altres_idiomes"] = titles.get(tid, {})
        fitxes.append(fitxa)
    for card in json.loads((DATA / "cards.json").read_text())["cards"]:
        fitxes.append({**card, "modalitats": [], "termini": {"obert": None}, "altres_idiomes": {}})
    manifest = json.loads((snapshot / "manifest.json").read_text())
    out = {"snapshot": manifest["date"], "built": today, "fitxes": fitxes}
    BUILD.mkdir(parents=True, exist_ok=True)
    (BUILD / "catalog.json").write_text(json.dumps(out, ensure_ascii=False))
    return out


if __name__ == "__main__":
    out = build()
    kinds = defaultdict(int)
    for f in out["fitxes"]:
        kinds[f["kind"]] += 1
    print(f"snapshot {out['snapshot']}: {dict(kinds)} → {BUILD / 'catalog.json'}")
