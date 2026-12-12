"""TTS comparison for Digui, local side: bundle for the Colab VM, metrics, and the listening page.

  uv run python -m eval.tts.frases --traces <T-2711-voz>/eval/results          # eval/tts/frases.jsonl
  uv run python -m eval.tts.comparativa bundle --ref <dir with the 2 OpenSLR 69 wavs> --out /tmp/tts-cmp/bundle.tgz
  # on Colab (L4): bash vm/correr.sh "setup matxa piper omni_f omni_m asr vermut asr_vermut"; download salida.tar
  uv run --with scipy --with soundfile python -m eval.tts.comparativa metricas --run <untarred salida> [--gpu L4]
  uv run --with scipy --with soundfile python -m eval.tts.comparativa pagina --run <untarred salida> \
      --dest ~/tts-comparativa

CER: per turn, the reference is the normalised text (what the TTS was given) and the hypothesis is Whisper 3370h on
each sentence, joined. Both sides go through gencat.voz.itn.to_digits and capa B's norm, so "2026" and
"dos mil vint-i-sis" count the same. Corpus-level over the 20 turns.
"""
import argparse
import html
import json
import pathlib
import re
import shutil
import tarfile
import zlib

import numpy as np

from eval.asr.capa_b import norm
from gencat.voz.itn import to_digits

HERE = pathlib.Path(__file__).parent
REPO = HERE.parent.parent
REFS = ["caf_09901_02143620428.wav", "cam_08967_01421517524.wav"]
CANDIDATES = {  # name on the VM → label, licence, notes for the table
    "matxa": ("Matxa v2 multiaccent, elia (actual)", "NC (custom-ro-nc-openrail-m)"),
    "omnivoice_f": ("OmniVoice, veu F (OpenSLR 69)", "CC BY-NC (pesos)"),
    "omnivoice_m": ("OmniVoice, veu M (OpenSLR 69)", "CC BY-NC (pesos)"),
    "omnivoice_f16": ("OmniVoice F, 16 passos", "CC BY-NC (pesos)"),
    "vermut": ("vermut-tts, veu de sèrie", "CC BY-NC-SA 4.0"),
    "higgs": ("Higgs TTS 3 4B", "NC de recerca"),
    "piper": ("Piper ca_ES-ona-high (CPU)", "CC BY-SA 3.0"),
}
GAP_S = 0.2  # silence between the sentences of one turn, the same for every candidate


def frases():
    return [json.loads(line) for line in open(HERE / "frases.jsonl")]


# --------------------------------------------------------------------------- bundle

def bundle(ref_dir, out):
    files = {"in/frases.jsonl": HERE / "frases.jsonl"}
    files.update({f"in/ref/{r}": pathlib.Path(ref_dir) / r for r in REFS})
    for p in ["gencat/__init__.py", "gencat/voz/__init__.py", "gencat/voz/matxa.py", "gencat/voz/itn.py",
              "eval/__init__.py", "eval/asr/__init__.py", "eval/asr/capa_b.py"]:
        files[f"repo/{p}"] = REPO / p
    for p in sorted((HERE / "vm").iterdir()):
        if p.suffix in (".py", ".sh"):
            files[f"vm/{p.name}"] = p
    with tarfile.open(out, "w:gz") as t:
        for arc, src in files.items():
            t.add(src, arcname=arc)
    print(f"{len(files)} files → {out}")


# --------------------------------------------------------------------------- metrics

def edits(a, b):
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


# The same acronym, spelled by the normaliser ("de ena i") or written by Whisper ("DNI", "dn i"): one form on both
# sides, so the CER counts how the TTS says it and not how the ASR spells it.
ALIASES = [(re.compile(r"\b(?:de ena i|de n i|d n i|dn i)\b"), "dni"), (re.compile(r"\b(?:erra ge ce|r g c)\b"), "rgc")]


def canon(text):
    t = norm(to_digits(text))
    for pat, rep in ALIASES:
        t = pat.sub(rep, t)
    return t


def pct(xs, q):
    return float(np.percentile(np.asarray(xs, dtype=float), q)) if xs else float("nan")


def load_run(run):
    run = pathlib.Path(run)
    metas = {p.parent.name: json.loads(p.read_text()) for p in sorted((run / "out").glob("*/meta.json"))}
    cpu = {p.parent.name: json.loads(p.read_text()) for p in sorted((run / "out").glob("*/meta_cpu.json"))}
    asr = {}
    if (run / "out" / "asr.jsonl").exists():
        for r in map(json.loads, open(run / "out" / "asr.jsonl")):
            asr[(r["candidato"], r["wav"])] = r
    return metas, cpu, asr


def timing(meta):
    rows = meta["frases"]
    # sentence by sentence, the first audio of a turn is its first sentence done; streaming, its first chunk
    first = [r.get("primer_fragment_s") or r["secs"] for r in rows if r["k"] == 0]
    rtf = [r["rtf"] for r in rows if r["rtf"]]
    return {"primer_p50_ms": round(1000 * pct(first, 50)), "primer_p95_ms": round(1000 * pct(first, 95)),
            "rtf_p50": round(pct(rtf, 50), 3), "rtf_p95": round(pct(rtf, 95), 3),
            "audio_s": round(sum(r["audio_s"] for r in rows), 1)}


def metricas(run, gpu_label=None):
    metas, cpu, asr = load_run(run)
    items = frases()
    table, per_turn = [], []
    for cand, meta in metas.items():
        tot = {"limpio": [0, 0, 0, 0], "telefon": [0, 0, 0, 0]}  # char edits, chars, word edits, words
        complete = True
        for it in items:
            rows = sorted((r for r in meta["frases"] if r["id"] == it["id"]), key=lambda r: r["k"])
            hyps = [asr.get((cand, r["wav"])) for r in rows]
            if not rows or any(h is None for h in hyps):
                complete = False
                continue
            ref = canon(" ".join(it["spoken"]))
            turn = {"candidato": cand, "id": it["id"], "ref": ref}
            for side in ("limpio", "telefon"):
                hyp = canon(" ".join(h[side] for h in hyps))
                ce, we = edits(ref, hyp), edits(ref.split(), hyp.split())
                t = tot[side]
                t[0] += ce
                t[1] += len(ref)
                t[2] += we
                t[3] += len(ref.split())
                turn[side] = hyp
                turn[f"cer_{side}"] = round(100 * ce / max(1, len(ref)), 1)
            per_turn.append(turn)
        row = {"candidato": cand, "gpu": meta.get("gpu"), "complet": complete, **timing(meta),
               "vram_mb": (meta["vram_peak_mb"] - meta["vram_base_mb"]) if meta.get("vram_peak_mb") else None}
        for side, t in tot.items():
            row[f"cer_{side}"] = round(100 * t[0] / max(1, t[1]), 2)
            row[f"wer_{side}"] = round(100 * t[2] / max(1, t[3]), 2)
        if cand in cpu:
            row["cpu"] = {k: v for k, v in timing(cpu[cand]).items() if k != "audio_s"}
        table.append(row)
    out = pathlib.Path(run)
    (out / f"metricas{'_' + gpu_label if gpu_label else ''}.json").write_text(
        json.dumps({"taula": table, "torns": per_turn}, ensure_ascii=False, indent=1))
    for r in table:
        print(json.dumps(r, ensure_ascii=False))
    return table, per_turn


# --------------------------------------------------------------------------- listening page

def _turn_audio(cand_dir, meta, item_id):
    import soundfile as sf
    rows = sorted((r for r in meta["frases"] if r["id"] == item_id), key=lambda r: r["k"])
    parts, sr = [], None
    for r in rows:
        w, sr = sf.read(cand_dir / r["wav"], dtype="float32")
        parts += [w, np.zeros(int(GAP_S * sr), np.float32)]
    return (np.concatenate(parts[:-1]) if parts else np.zeros(0, np.float32)), sr


def _level(w, dbfs=-20.0):
    rms = float(np.sqrt(np.mean(w ** 2))) if w.size else 0.0
    w = w * (10 ** (dbfs / 20) / rms) if rms else w
    peak = float(np.max(np.abs(w))) if w.size else 0.0
    return w / peak * 0.97 if peak > 0.97 else w


def pagina(run, dest, metrics_file=None):
    import soundfile as sf
    from scipy.signal import resample_poly

    from eval.asr.capa_b import phone_channel
    run, dest = pathlib.Path(run), pathlib.Path(dest).expanduser()
    metas, _, _ = load_run(run)
    listen = [it for it in frases() if it["listen"]]
    order = [c for c in CANDIDATES if c in metas] + [c for c in metas if c not in CANDIDATES]
    dest.mkdir(parents=True, exist_ok=True)
    for cand in order:
        d = dest / cand
        if d.exists():
            shutil.rmtree(d)
        d.mkdir()
        for it in listen:
            w, sr = _turn_audio(run / "out" / cand, metas[cand], it["id"])
            sf.write(d / f"{it['id']}-net.wav", _level(w), sr, subtype="PCM_16")
            line16 = phone_channel(w, sr, seed=zlib.crc32(it["id"].encode()))
            sf.write(d / f"{it['id']}-telefon.wav", resample_poly(line16, 1, 2).astype(np.float32), 8000,
                     subtype="PCM_16")
    table = {}
    mf = pathlib.Path(metrics_file) if metrics_file else run / "metricas.json"
    if mf.exists():
        table = {r["candidato"]: r for r in json.loads(mf.read_text())["taula"]}
    (dest / "index.html").write_text(_html(order, listen, table))
    print(f"{len(order)} candidates × {len(listen)} turns → {dest}/index.html")


def _html(order, listen, table):
    e = html.escape

    def label(c):
        return CANDIDATES.get(c, (c, ""))[0]

    head = "".join(f"<th>{e(label(c))}</th>" for c in order)
    rows = []
    for it in listen:
        cells = "".join(
            f"<td><div class='pair'><span>net</span><audio controls preload='none' src='{c}/{it['id']}-net.wav'></audio>"
            f"<span>telèfon</span><audio controls preload='none' src='{c}/{it['id']}-telefon.wav'></audio></div></td>"
            for c in order)
        text = e(it["text"]).replace("\n", "<br>")
        said = e(" · ".join(it["spoken"]))
        rows.append(f"<tr><th class='frase'><b>{e(it['id'])}</b><p>{text}</p><p class='said'>Al TTS: {said}</p></th>"
                    f"{cells}</tr>")
    stats = ""
    if table:
        trs = []
        for c in order:
            r = table.get(c)
            if not r:
                continue
            vram = f"{r['vram_mb'] / 1024:.1f} GB" if r.get("vram_mb") else "CPU"
            trs.append(f"<tr><td>{e(label(c))}</td><td>{e(CANDIDATES.get(c, ('', ''))[1])}</td>"
                       f"<td>{r['cer_telefon']:.1f} %</td><td>{r['cer_limpio']:.1f} %</td>"
                       f"<td>{r['primer_p50_ms']} / {r['primer_p95_ms']} ms</td><td>{r['rtf_p50']:.2f}</td>"
                       f"<td>{vram}</td></tr>")
        stats = ("<table class='stats'><tr><th>Candidat</th><th>Llicència</th><th>CER telèfon</th><th>CER net</th>"
                 "<th>Primer àudio p50 / p95</th><th>RTF p50</th><th>VRAM</th></tr>" + "".join(trs) + "</table>"
                 f"<p class='note'>GPU: {e(str(next(iter(table.values())).get('gpu')))}. CER amb Whisper 3370h, "
                 "per la línia telefònica de la capa C (8 kHz, μ-law, soroll a 15 dB).</p>")
    return f"""<!doctype html>
<html lang="ca"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Veus de Digui</title>
<style>
:root{{--bg:#fbfaf7;--fg:#1d1d1b;--mut:#6b6a66;--line:#e2dfd8;--card:#fff}}
@media (prefers-color-scheme:dark){{:root{{--bg:#161615;--fg:#ecebe7;--mut:#a3a19b;--line:#33322f;--card:#1f1f1d}}}}
body{{margin:0;padding:16px;background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,sans-serif}}
h1{{font-size:22px;margin:0 0 4px}} p.note,.said{{color:var(--mut);font-size:13px}}
.wrap{{overflow-x:auto}} table{{border-collapse:collapse;background:var(--card)}}
th,td{{border:1px solid var(--line);padding:8px;vertical-align:top;text-align:left}}
th.frase{{min-width:220px;max-width:280px;font-weight:normal}} th.frase p{{margin:4px 0}}
.pair{{display:grid;grid-template-columns:auto 1fr;gap:4px 6px;align-items:center}}
.pair span{{font-size:12px;color:var(--mut)}} audio{{width:210px;height:32px}}
.stats td,.stats th{{font-size:14px}} .stats{{margin:12px 0}}
</style></head><body>
<h1>Veus de Digui</h1>
<p class="note">Les mateixes frases de Digui amb cada TTS. «net» és la sortida del model (nivell igualat);
«telèfon» és la mateixa frase pel canal de la capa C (8 kHz, μ-law, soroll a 15 dB). Escolta-les amb auriculars.</p>
{stats}
<div class="wrap"><table><tr><th>Frase</th>{head}</tr>{''.join(rows)}</table></div>
</body></html>
"""


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("bundle")
    b.add_argument("--ref", required=True)
    b.add_argument("--out", default="/tmp/tts-cmp/bundle.tgz")
    m = sub.add_parser("metricas")
    m.add_argument("--run", required=True)
    m.add_argument("--gpu")
    p = sub.add_parser("pagina")
    p.add_argument("--run", required=True)
    p.add_argument("--dest", default="~/tts-comparativa")
    p.add_argument("--metricas")
    a = ap.parse_args()
    if a.cmd == "bundle":
        bundle(a.ref, a.out)
    elif a.cmd == "metricas":
        metricas(a.run, a.gpu)
    else:
        pagina(a.run, a.dest, a.metricas)


if __name__ == "__main__":
    main()
