"""Tables for docs/carga.md from the ladder results: per GPU and config, the capacity, latencies by stage, and cost.

    uv run python -m eval.carga.informe eval/results/carga/<run>/ [...] --chars-per-s 14.2

Reads <label>.steps.jsonl (eval/carga/gen.py) and status.json (servir.py) from each directory.
"""
import argparse
import json
import pathlib

from eval.carga import perfil, stats

EUR_USD = 1.0957  # ECB reference rate, 27/11/2026
# on-demand USD/h, smallest instance with the GPU, read on 28/11/2026 (sources in docs/carga.md)
PRICES = {
    "l4": {"AWS g6.xlarge": 0.805, "GCP g2-standard-8": 0.8536, "RunPod": 0.69},
    "a100": {"GCP a2-highgpu-1g": 3.6734, "AWS p4d ÷ 8": 21.957642 / 8, "Lambda": 1.99},
    "h100": {"AWS p5.4xlarge": 6.88, "GCP a3-highgpu-1g": 11.0612, "Lambda PCIe": 3.79},
    "t4": {"AWS g4dn.xlarge": 0.526},
}


def ms(d, key="p95"):
    v = (d or {}).get(key)
    return "—" if v is None else f"{v:,.0f}".replace(",", ".")


def load(dirs):
    steps, status = {}, {}
    for d in map(pathlib.Path, dirs):
        if (d / "status.json").exists():
            st = json.loads((d / "status.json").read_text())
            status[st["gpu"]] = st
        for f in sorted(d.glob("*.steps.jsonl")):
            label = f.name[:-len(".steps.jsonl")]
            steps[label] = [json.loads(x) for x in f.read_text().splitlines() if x.strip()]
    return steps, status


def ladder_capacity(ladder):
    """Capacity with the bound the ladder was run with (1.2 s without a TTS, 1.5 s with Matxa)."""
    return stats.capacity(ladder, p95_ms=ladder[0].get("slo_p95_ms") or stats.SLO_P95_MS)


def call_seconds(profiles, chars_per_s, e2e_p50_ms):
    """Mean call length: the citizen's speech, Digui's voice at Matxa's rate, and the wait before each answer."""
    s = perfil.summary(profiles, chars_per_s)
    turns = s["turns_per_call"]["mean"]
    return s["call_s_estimate"]["mean"] + turns * e2e_p50_ms / 1000, s


def ladder_table(steps):
    rows = ["| Config | N | Turnos | Errores | Total p50 | **Total p95** | Respuesta p95 | ASR p95 | TTFT p95 | "
            "1.ª frase p95 | TTS p95 | tok/s | KV máx | GPU máx (GiB) | Pasa |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for label, ss in steps.items():
        for s in ss:
            if s.get("soak"):
                continue
            kv = s.get("kv_cache_usage_perc_max", s.get("gpu_cache_usage_perc_max"))
            rows.append(f"| {label} | {s['n']} | {s['turns']} | {s['errors']} | {ms(s['e2e_ms'], 'p50')} | "
                        f"**{ms(s['e2e_ms'])}** | {ms(s['first_answer_ms'])} | {ms(s['asr_ms'])} | "
                        f"{ms(s['llm_ttft_ms'])} | {ms(s['llm_first_sentence_ms'])} | {ms(s['tts_ttfa_ms'])} | "
                        f"{s['out_tok_s']:.0f} | {'—' if kv is None else f'{100 * kv:.0f} %'} | "
                        f"{s.get('gpu_mem_max_gib', 0):.1f} | {'sí' if s['pass'] else 'no: ' + s['why']} |")
    return "\n".join(rows)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("dirs", nargs="+")
    ap.add_argument("--chars-per-s", type=float, required=True, help="Matxa's rate (clips.npz meta)")
    ap.add_argument("--profiles", default="eval/results/carga/inputs/profiles.jsonl.gz")
    args = ap.parse_args(argv)
    from eval.carga.gen import load_profiles
    profiles = load_profiles(args.profiles)
    steps, status = load(args.dirs)
    print(ladder_table(steps))
    print()
    print("| GPU | Config | Capacidad | Duración media (s) | Llamadas/h | Proveedor | €/h | € por llamada | € por minuto |")
    print("|---|---|---:|---:|---:|---|---:|---:|---:|")
    for label, ss in steps.items():
        ladder = [s for s in ss if not s.get("soak")]
        if not ladder:
            continue
        gpu = label.split("-")[0]
        cap, _ = ladder_capacity(ladder)
        at = next((s for s in ladder if s["n"] == cap), ladder[0])
        call_s, _ = call_seconds(profiles, args.chars_per_s, at["e2e_ms"]["p50"] or 0)
        for prov, usd in PRICES.get(gpu, {}).items():
            eur = usd / EUR_USD
            c = stats.cost(eur, cap, call_s)
            cpc = "—" if c["eur_per_call"] is None else f"{c['eur_per_call']:.4f}"
            cpm = "—" if c["eur_per_min"] is None else f"{c['eur_per_min']:.4f}"
            print(f"| {gpu} | {label} | {cap} | {call_s:.0f} | {c['calls_per_h']:.0f} | {prov} | {eur:.2f} | "
                  f"{cpc} | {cpm} |")
    for label, ss in steps.items():
        for s in ss:
            if s.get("soak"):
                print(f"\nAguante {label}: N={s['n']}, {s['turns']} turnos, {s['errors']} errores, p95 "
                      f"{ms(s['e2e_ms'])} ms, {'pasa' if s['pass'] else 'no pasa'} ({s['why']}); por minuto: "
                      + ", ".join(f"{b['p95']:.0f}" for b in s["bins"] if b["p95"] is not None))
    print("\n" + json.dumps({g: {k: v for k, v in st.items() if k != "configs"} for g, st in status.items()},
                            indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
