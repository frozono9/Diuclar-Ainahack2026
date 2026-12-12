"""Pick the procedures the reading tasks are written from, and check generated tasks against their fichas.

  python -m eval.bench.gen_pool pool --n 90 --out /tmp/bench-gen/pool.json
  python -m eval.bench.gen_pool check /tmp/bench-gen/lectura.jsonl     → drops tasks whose key facts are not in the ficha

A key fact (fets_clau alternative) must appear, accent- and case-insensitively, in the fields of the expected
modalitat (or anywhere in the ficha when no modalitat is given). That keeps the generator honest: the
scorer can only require what the ficha says.
"""
import argparse
import json
import pathlib
import random
import sys

from eval.bench.scorer import norm

CATALOG = pathlib.Path("data/build/catalog.json")
FIELDS = ("titol", "terminis", "taxes", "requisits", "documentacio", "passos", "canals", "presentacio", "resolucio")


def fitxes():
    return {str(f["id"]): f for f in json.loads(CATALOG.read_text())["fitxes"]}


def text_of(fitxa, modalitat=None):
    mods = fitxa.get("modalitats") or []
    if modalitat is not None:
        mods = [mods[modalitat - 1]] if 0 < modalitat <= len(mods) else []
    parts = [fitxa.get("titol", ""), fitxa.get("que_es", ""), fitxa.get("a_qui", ""), fitxa.get("organisme", "")]
    for m in mods:
        parts += [json.dumps(m.get(k, ""), ensure_ascii=False) for k in m]
    return norm(" ".join(parts))


def pool(n, seed, exclude=()):
    fs = [f for f in fitxes().values() if f.get("kind") == "tramit" and f.get("ambit") == "GENERALITAT"
          and "Ciutadania" in (f.get("perfils") or []) and any(m.get("documentacio") for m in f.get("modalitats") or [])]
    fs = [f for f in fs if f["id"] not in set(exclude)]
    must = [f for f in fs if f["id"] in ("21222", "21221", "8624", "8627", "8726")]
    rng = random.Random(seed)
    rest = rng.sample([f for f in fs if f not in must], min(n - len(must), len(fs) - len(must)))
    out = []
    for f in must + rest:
        out.append({"id": f["id"], "titol": f["titol"], "organisme": f.get("organisme"), "per_internet": f.get("per_internet"),
                    "modalitats": [{"n": i + 1, **{k: str(m.get(k, ""))[:700] for k in FIELDS if m.get(k)}}
                                   for i, m in enumerate((f.get("modalitats") or [])[:4])]})
    return out


def check(path):
    fx, kept, dropped = fitxes(), [], []
    for line in open(path):
        if not line.strip():
            continue
        t = json.loads(line)
        e = t.get("esperat", {})
        vt = e.get("ver_tramit")
        if vt:
            f = fx.get(str(vt["id"]))
            if not f:
                dropped.append((t["id"], f"unknown ficha {vt['id']}"))
                continue
            text = text_of(f, vt.get("modalitat"))
            bad = [g for g in e.get("fets_clau", []) if not any(norm(a) in text for a in g)]
            if bad:
                dropped.append((t["id"], f"facts not in ficha: {bad}"))
                continue
        kept.append(t)
    for tid, why in dropped:
        print(f"DROP {tid}: {why}", file=sys.stderr)
    return kept


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pool")
    p.add_argument("--n", type=int, default=90)
    p.add_argument("--seed", type=int, default=26)
    p.add_argument("--out", required=True)
    p.add_argument("--exclude", nargs="*", default=[], help="ficha ids to leave out (e.g. those used by dev and test)")
    c = sub.add_parser("check")
    c.add_argument("path")
    c.add_argument("--out")
    args = ap.parse_args(argv)
    if args.cmd == "pool":
        pathlib.Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(args.out).write_text(json.dumps(pool(args.n, args.seed, args.exclude), ensure_ascii=False, indent=1))
        print(f"wrote {args.out}")
    else:
        kept = check(args.path)
        out = open(args.out, "w") if args.out else sys.stdout
        for t in kept:
            out.write(json.dumps(t, ensure_ascii=False) + "\n")
        print(f"kept {len(kept)}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
