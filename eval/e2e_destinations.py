"""End-to-end destination test: where does the assistant actually send the citizen?

Each case is a first message plus the ideal destination (the page where the procedure is actually
done). The script asks the running server (/chat), takes the link the web UI shows first
(url_tramitar → url_estat → url → sources[0]), follows redirects, and grades it:

  direct    the final page is the ideal URL or an accepted alternative
  tramit    right tràmit (catalogue id) but a different page, e.g. the info sheet
  generic   a homepage, topic page or catalogue index
  wrong     a different procedure / administration
  none      no link at all

  python eval/e2e_destinations.py gold/*.jsonl --server http://127.0.0.1:8080 --name run1
"""
import argparse
import concurrent.futures as cf
import json
import pathlib
import re
import sys
import time
import urllib.request
from urllib.parse import parse_qs, urlparse

ROOT = pathlib.Path(__file__).resolve().parent.parent
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/605.1.15 (KHTML, like Gecko) Safari/605.1.15"
GENERIC_PATH = re.compile(r"^/?(ca|es|en)?/?(index\.html?)?$|/temes/|/tramits-i-gestions/?$|/ciutadania/?$|"
                          r"/tramits/?$|/inici|/home|/portada", re.I)
KEEP_QUERY = {"idServei", "reqCode", "p", "id", "codi", "tramit", "idTramit", "set-locale"}


def norm(url):
    if not url:
        return ""
    p = urlparse(url)
    q = parse_qs(p.query)
    kept = "&".join(f"{k}={q[k][0]}" for k in sorted(q) if k in KEEP_QUERY and k != "set-locale")
    return f"{p.netloc.lower().removeprefix('www.')}{p.path.rstrip('/')}" + (f"?{kept}" if kept else "")


def resolve(url, cache={}):
    if not url:
        return None, None
    if url in cache:
        return cache[url]
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=20) as r:
            out = (r.status, r.geturl())
    except urllib.error.HTTPError as e:
        out = (e.code, e.geturl() if hasattr(e, "geturl") else url)
    except Exception as e:  # noqa: BLE001 - network failures are recorded, not fatal
        out = (f"ERR {type(e).__name__}", url)
    cache[url] = out
    return out


def ask(server, q, sid):
    body = json.dumps({"session": sid, "message": q}).encode()
    req = urllib.request.Request(f"{server}/chat", body, {"Content-Type": "application/json"})
    t = time.time()
    with urllib.request.urlopen(req, timeout=180) as r:
        d = json.load(r)
    d["_ms"] = round((time.time() - t) * 1000)
    return d


def shown_link(card):
    if not card:
        return None
    for k in ("url_tramitar", "url_estat", "url"):
        if card.get(k):
            return card[k]
    src = card.get("sources") or []
    return src[0] if src else None


def grade(case, d, final):
    ideal = {norm(u) for u in [case.get("ideal_url"), *(case.get("alt_urls") or [])] if u}
    card = d.get("card") or {}
    links = ([card.get(k) for k in ("url_tramitar", "url_estat", "url")] + list(card.get("sources") or [])
             + [a.get("url") for a in card.get("alternatives") or []])
    if not final:
        return "none"
    if norm(final) in ideal or any(norm(u) in ideal for u in [shown_link(card)] if u):
        return "direct"
    if any(norm(u) in ideal for u in links if u):
        return "direct_secondary"
    p = urlparse(final)
    if case.get("tramit_id") and str(d.get("fitxa")) == str(case["tramit_id"]):
        return "tramit"
    if GENERIC_PATH.search(p.path or "/") or p.path in ("", "/"):
        return "generic"
    return "wrong"


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("files", nargs="+")
    ap.add_argument("--server", default="http://127.0.0.1:8080")
    ap.add_argument("--name", default="e2e")
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()
    cases = []
    for f in args.files:
        for line in open(f):
            if line.strip():
                c = json.loads(line)
                c["_file"] = pathlib.Path(f).stem
                cases.append(c)

    def run(i_case):
        i, c = i_case
        try:
            d = ask(args.server, c["q"], f"e2e-{args.name}-{i}")
        except Exception as e:  # noqa: BLE001
            return {**c, "error": repr(e)}
        link = shown_link(d.get("card"))
        status, final = resolve(link)
        return {"q": c["q"], "file": c["_file"], "ideal_url": c.get("ideal_url"), "tramit_id": c.get("tramit_id"),
                "route": d.get("route"), "accio": d.get("accio"), "fitxa": d.get("fitxa"), "pas": d.get("pas"),
                "text": d.get("text"), "shown": link, "final": final, "status": status, "ms": d["_ms"],
                "card_title": (d.get("card") or {}).get("titol"), "grade": grade(c, d, final)}

    rows = []
    with cf.ThreadPoolExecutor(args.workers) as pool:
        for r in pool.map(run, enumerate(cases)):
            rows.append(r)
            print(f"{r.get('grade', 'ERROR'):<16} {r.get('route', '-'):<8} {str(r.get('fitxa')):<10} {r['q'][:60]:<60} → {str(r.get('final'))[:90]}",
                  flush=True)
    counts = {}
    for r in rows:
        counts[r.get("grade", "error")] = counts.get(r.get("grade", "error"), 0) + 1
    out = ROOT / "eval" / "results" / f"e2e-{args.name}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({"counts": counts, "rows": rows}, ensure_ascii=False, indent=1))
    n = len(rows)
    print("\n" + "  ".join(f"{k}: {v} ({v / n:.0%})" for k, v in sorted(counts.items(), key=lambda x: -x[1])))
    print(f"→ {out}")


if __name__ == "__main__":
    sys.exit(main())
