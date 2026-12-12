"""Turn teacher output (data/build/synth.jsonl) into SFT examples in the engine's exact prompt format.

Prompts are built with the real retriever (without doc2query, so training sees realistic retrieval
noise) and the real Engine.prompt(). Targets are the decision JSON with labels known by construction.

  python -m gencat.build_sft            → data/build/sft/{train,dev}.jsonl
"""
import json
import random
import re
from collections import Counter

from .catalog import BUILD
from .engine import ACTIONS, Engine, Session, _numbers
from .llm import LLM
from .retrieve import Retriever
from .synth import evidence

NO_MATCH = "No he trobat cap tràmit de la Generalitat que hi encaixi. Si vols, et puc passar amb el 012, l'atenció ciutadana de la Generalitat."


def clean(text):
    text = (text or "").strip().strip('"').strip()
    if not text or "http" in text or "www." in text or "**" in text or "\n" in text.strip() or len(text) > 400 or "…" == text:
        return None
    return re.sub(r"\s+", " ", text)


def target(accio, label, modalitat, pas, resposta):
    assert accio in ACTIONS
    return json.dumps({"accio": accio, "fitxa": label, "modalitat": str(modalitat) if modalitat else "cap",
                       "pas": pas, "resposta": resposta}, ensure_ascii=False)


class Builder:
    def __init__(self, seed=13, k=5):
        self.rng = random.Random(seed)
        self.engine = Engine(retriever=Retriever(use_queries=False), llm=LLM(), k=k)
        self.by_id = self.engine.by_id
        self.k = k
        self.stats = Counter()

    def example(self, session, message, gold, accio, modalitat, pas, resposta, force_gold=True):
        ids, _ = self.engine.candidates(session, message)
        ids = ids[: self.k]
        if gold and gold not in ids:
            if not force_gold or self.rng.random() < 0.10:
                # Teach the model to say so when the right fitxa is not among the candidates.
                self.stats["no_match"] += 1
                accio, gold, modalitat, pas, resposta = "derivar", None, None, "informacio", NO_MATCH
            else:
                ids[self.rng.randrange(len(ids))] = gold
                self.stats["injected"] += 1
        elif not session.active and len(ids) > 1 and self.rng.random() < 0.5:
            # Break T1 position bias so smaller models read every candidate.
            self.rng.shuffle(ids)
        messages, _, labels = self.engine.prompt(session, message, ids)
        label = labels[ids.index(gold)] if gold else "cap"
        messages.append({"role": "assistant", "content": target(accio, label, modalitat, pas, resposta)})
        self.stats[accio] += 1
        return {"messages": messages, "gold": gold}

    def random_active(self):
        """A previous, unrelated tràmit in the conversation (teaches topic switches)."""
        f = self.rng.choice([f for f in self.engine.retriever.fitxes if f["kind"] == "tramit" and f["modalitats"]])
        return Session(active=f["id"], modalitat=1, history=[("user", f"Una consulta sobre {f['titol'].lower()}"),
                                                             ("assistant", f"D'acord, parlem de {f['titol'].lower()}.")])

    def from_tramit(self, rec):
        f = self.by_id[rec["id"]]
        items = {it["i"]: it for it in rec["meta"]["items"]}
        out = rec["out"]
        out["consultes"] = [c for c in out.get("consultes") or [] if isinstance(c, dict)]
        given = rec.get("answers", {})
        answers = {}
        for c in out.get("consultes", []):
            it = items.get(c.get("i"))
            q, a = clean(c.get("consulta")), clean(given.get(f"c{c.get('i')}"))
            if not it or not q or not a:
                self.stats["drop_empty"] += 1
                continue
            mn = int(it["modalitat"].split(")")[0])
            m = next(m for m in f["modalitats"] if m["n"] == mn)
            if _numbers(a) - _numbers(evidence(f, m, it["pas"]) + " " + f["titol"]) - {"012", "112"}:
                self.stats["drop_numbers"] += 1
                continue
            answers[it["i"]] = (q, a, mn, it["pas"])
            if self.rng.random() < 0.15:
                session = self.random_active()
                if self.rng.random() < 0.5:
                    prefix = self.rng.choice(["Gràcies. Una altra cosa: ", "D'acord, gràcies. També volia saber: ",
                                              "Moltes gràcies. Canviant de tema, "])
                    q_use = prefix + q[0].lower() + q[1:] if len(q) > 1 else q
                else:
                    q_use = q
            else:
                session, q_use = Session(), q
            yield self.example(session, q_use, f["id"], "respondre", mn, it["pas"], a)
        vaga = out.get("vaga") or {}
        q, a = clean(vaga.get("consulta")), clean(given.get("vaga"))
        if rec["meta"].get("multi") and q and a and a.endswith("?"):
            yield self.example(Session(), q, f["id"], "preguntar", None, "informacio", a)
        follow = rec["meta"].get("follow")
        seg = clean((out.get("seguiment") or {}).get("consulta_curta"))
        if follow and seg and follow["primer"] in answers and follow["segon"] in answers:
            q0, a0, m0, _ = answers[follow["primer"]]
            _, a1, m1, p1 = answers[follow["segon"]]
            session = Session(active=f["id"], modalitat=m0, history=[("user", q0), ("assistant", a0)])
            yield self.example(session, seg, f["id"], "respondre", m1, p1, a1)

    def from_card(self, rec):
        f = self.by_id[rec["id"]]
        accio = "derivar" if f["kind"] == "altra_admin" else "respondre"
        for i, c in enumerate(rec["out"].get("consultes", [])):
            q, a = clean(c.get("consulta")), clean(rec.get("answers", {}).get(f"c{i}"))
            if q and a:
                yield self.example(Session(), q, f["id"], accio, None, "informacio", a)

    def from_oos(self, rec):
        for i, m in enumerate(rec["out"].get("missatges", [])):
            q, a = clean(m.get("text")), clean(rec.get("answers", {}).get(f"m{i}"))
            if not q or not a:
                continue
            accio = "preguntar" if m.get("tipus") == "salutacio" else "derivar"
            yield self.example(Session(), q, None, accio, None, "informacio", a, force_gold=False)


def main():
    builder = Builder()
    records = [json.loads(l) for l in (BUILD / "synth_answers.jsonl").read_text().splitlines() if l.strip()]
    records = [r for r in records if "out" in r]
    tramit_ids = sorted({r["id"] for r in records if r["kind"] == "tramit"})
    rng = random.Random(5)
    dev_ids = set(rng.sample(tramit_ids, max(1, len(tramit_ids) // 10)))
    train, dev = [], []
    for rec in records:
        gen = {"tramit": builder.from_tramit, "card": builder.from_card, "oos": builder.from_oos}[rec["kind"]]
        try:
            examples = list(gen(rec))
        except (KeyError, ValueError, StopIteration, TypeError, AttributeError) as e:
            builder.stats[f"bad_record:{type(e).__name__}"] += 1
            continue
        (dev if rec["id"] in dev_ids else train).extend(examples)
    rng.shuffle(train)
    out = BUILD / "sft"
    out.mkdir(exist_ok=True)
    for name, rows in (("train", train), ("dev", dev)):
        with (out / f"{name}.jsonl").open("w") as fh:
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    # Synthetic queries also enrich the search index (doc2query), train split only.
    queries = {}
    for rec in records:
        if rec["kind"] == "tramit" and rec["id"] not in dev_ids:
            qs = [clean(c.get("consulta")) for c in rec["out"].get("consultes", [])]
            qs.append(clean((rec["out"].get("vaga") or {}).get("consulta")))
            queries[rec["id"]] = [q for q in qs if q]
        elif rec["kind"] == "card":
            queries[rec["id"]] = [q for q in (clean(c.get("consulta")) for c in rec["out"].get("consultes", [])) if q]
    (BUILD / "queries.json").write_text(json.dumps(queries, ensure_ascii=False))
    print(f"train {len(train)}  dev {len(dev)}  stats {dict(builder.stats)}")


if __name__ == "__main__":
    main()
