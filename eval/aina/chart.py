"""Render the counts from a saved eval report as a standalone HTML fragment."""
import argparse
import json
from html import escape
from pathlib import Path

LEGEND = (
    ("pass", "Aprovats", "var(--success, #168768)"),
    ("fail", "Suspensos", "var(--destructive, #bb4a42)"),
    ("needs_review", "Pendents de revisió", "var(--info, #648bbd)"),
    ("truncated", "Truncats", "var(--warning, #b27b20)"),
    ("other", "Errors tècnics", "var(--muted-foreground, #74777d)"),
)

STYLES = """
#aina-eval-chart { color:var(--foreground,#26272b); font:inherit; }
#aina-eval-chart h2 { margin:0 0 .45rem; font-size:1.04em; font-weight:500; }
#aina-eval-chart .meta { margin:0 0 .8rem; color:var(--muted-foreground,#60646c); }
#aina-eval-chart .line { display:grid; grid-template-columns:minmax(8rem, 11rem) 1fr 3.2rem;
  align-items:center; gap:.6rem; padding:.3rem 0; }
#aina-eval-chart .track { display:flex; height:.85rem; overflow:hidden; border-radius:.35rem;
  background:color-mix(in srgb,var(--foreground,#26272b) 9%,transparent); }
#aina-eval-chart .numbers { text-align:right; font-variant-numeric:tabular-nums; }
#aina-eval-chart .legend { display:flex; flex-wrap:wrap; gap:.45rem 1rem; margin:.8rem 0 0; }
#aina-eval-chart .key { display:inline-block; width:.65rem; height:.65rem; border-radius:.15rem; margin-right:.25rem; }
@media(max-width:460px) {
  #aina-eval-chart .line { grid-template-columns:minmax(0,1.3fr) minmax(0,1fr) 2.8rem; gap:.4rem; }
  #aina-eval-chart .label { overflow-wrap:anywhere; }
}
"""


def chart(data):
    rows = []
    for model, result in data["profiles"].items():
        scope = result["all"]
        counts = dict(scope["status"])
        counts["needs_review"] = counts.get("needs_review", 0) + counts.get("ungraded", 0)
        truncations = scope.get("failure_reasons", {}).get("truncated", 0)
        counts["fail"] = counts.get("fail", 0) - truncations
        counts["truncated"] = counts.get("truncated", 0) + truncations
        counts["other"] = sum(counts.get(status, 0) for status in
                              ("infrastructure", "incompatible", "access_error", "runner_error", "replay_uncovered"))
        total = scope["planned_trials"]
        assert sum(counts.get(key, 0) for key, _, _ in LEGEND) <= total
        description = ", ".join(f"{counts.get(key, 0)} {label.lower()}" for key, label, _ in LEGEND)
        parts = "".join(f'<span style="width:{100 * counts.get(key, 0) / total:.4f}%;background:{color}"></span>'
                        for key, _, color in LEGEND if counts.get(key, 0))
        rows.append(f'<div class="line"><span class="label">{escape(model)}</span>'
                    f'<div class="track" role="img" aria-label="{description}">{parts}</div>'
                    f'<span class="numbers">{counts.get("pass", 0)}/{total}</span></div>')
    legend = "".join(f'<span><i class="key" style="background:{color}" aria-hidden="true"></i>{label}</span>'
                     for _, label, color in LEGEND)
    lines = "\n".join(rows)
    return f"""<section id="aina-eval-chart" aria-labelledby="aina-eval-heading">
<style>{STYLES}</style>
<h2 id="aina-eval-heading">Resultats de Digui per perfil</h2>
<p class="meta">{data["tasks"]} casos · {data["trials_per_task"]} repeticions per cas · Aprovats sobre intents previstos</p>
{lines}
<div class="legend">{legend}</div>
</section>
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("summary", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.write_text(chart(json.loads(args.summary.read_text())))


if __name__ == "__main__":
    main()
