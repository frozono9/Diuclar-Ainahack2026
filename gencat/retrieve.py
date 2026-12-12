"""Hybrid retrieval over the catalogue: BM25 + dense embeddings, fused with reciprocal rank fusion.

Each fitxa is indexed as two views (short: títol + modalitats + paraules clau; long: + què és /
a qui va dirigit). Synthetic citizen queries (data/build/queries.json, optional) are a third view.
"""
import json
import math
import os
import pathlib
import queue
import sys
import threading
import time
from collections import Counter, OrderedDict, defaultdict
from concurrent.futures import Future

import numpy as np

from .catalog import BUILD, build
from .text import terms

EMBEDDERS = {
    # name: (hf id, query prefix, passage prefix)
    "e5-small": ("intfloat/multilingual-e5-small", "query: ", "passage: "),
    "e5-base": ("intfloat/multilingual-e5-base", "query: ", "passage: "),
    "bge-m3": ("BAAI/bge-m3", "", ""),
    "st-nli-ca": ("projecte-aina/ST-NLI-ca_paraphrase-multilingual-mpnet-base", "", ""),
}
DEFAULT_EMBEDDER = os.environ.get("GENCAT_EMBEDDER", "bge-m3")


def embed_device():
    """cuda → mps → cpu. `GENCAT_EMBED_DEVICE` (or the older `GENCAT_DEVICE`) overrides it."""
    forced = os.environ.get("GENCAT_EMBED_DEVICE") or os.environ.get("GENCAT_DEVICE")
    if forced:
        return forced
    import torch
    if torch.cuda.is_available():
        return "cuda"
    if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
        return "mps"
    return "cpu"


class ClsEncoder:
    """bge-m3 with plain transformers: CLS token, L2-normalised (what its sentence-transformers config does).

    For containers that have torch and transformers but not sentence-transformers (vLLM on MN5).
    """

    def __init__(self, name, device):
        import torch
        from transformers import AutoModel, AutoTokenizer
        self.torch, self.device = torch, device
        self.tokenizer = AutoTokenizer.from_pretrained(name)
        self.model = AutoModel.from_pretrained(name).to(device).eval()

    def encode(self, texts, batch_size=64, normalize_embeddings=True, convert_to_numpy=True, show_progress_bar=False):
        torch, out = self.torch, []
        with torch.inference_mode():
            for i in range(0, len(texts), batch_size):
                batch = self.tokenizer(texts[i:i + batch_size], padding=True, truncation=True, max_length=8192,
                                       return_tensors="pt").to(self.device)
                cls = self.model(**batch).last_hidden_state[:, 0]
                if normalize_embeddings:
                    cls = torch.nn.functional.normalize(cls, dim=-1)
                out.append(cls.float().cpu().numpy())
        return np.concatenate(out)


def load_encoder(name, embedder, device):
    """sentence-transformers when installed; plain transformers for bge-m3 otherwise.

    `GENCAT_EMBED_BACKEND=sentence-transformers|transformers` forces one of them.
    """
    backend = os.environ.get("GENCAT_EMBED_BACKEND", "auto")
    if backend != "transformers":
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError:
            if backend == "sentence-transformers" or embedder != "bge-m3":
                raise
        else:
            return SentenceTransformer(name, device=device)
    if embedder != "bge-m3":
        raise ImportError(f"{embedder} needs sentence-transformers")
    return ClsEncoder(name, device)


class QueryEncoder:
    """Encode queries from many threads in one batch on one thread.

    Sixteen concurrent queries cost about 2.5 single encodes instead of 16, and the model is only
    touched by one thread. Repeated queries come from a small cache.
    """

    def __init__(self, model, prefix, cache_size=4096):
        self.model, self.prefix, self.cache_size = model, prefix, cache_size
        self.cache, self.cache_lock = OrderedDict(), threading.Lock()
        self.pending = queue.Queue()
        threading.Thread(target=self._run, name="gencat-query-encoder", daemon=True).start()

    def encode(self, text):
        with self.cache_lock:
            if text in self.cache:
                self.cache.move_to_end(text)
                return self.cache[text]
        future = Future()
        self.pending.put((text, future))
        vector = future.result()
        with self.cache_lock:
            self.cache[text] = vector
            while len(self.cache) > self.cache_size:
                self.cache.popitem(last=False)
        return vector

    def _run(self):
        while True:
            batch = [self.pending.get()]
            while len(batch) < 64:
                try:
                    batch.append(self.pending.get_nowait())
                except queue.Empty:
                    break
            try:
                vectors = self.model.encode([self.prefix + text for text, _ in batch], batch_size=64,
                                            normalize_embeddings=True, convert_to_numpy=True, show_progress_bar=False)
            except BaseException as exc:  # noqa: BLE001 — hand the failure to every waiting caller
                for _, future in batch:
                    future.set_exception(exc)
                continue
            for (_, future), vector in zip(batch, vectors):
                vector.setflags(write=False)
                future.set_result(vector)


def load_catalog():
    path = BUILD / "catalog.json"
    return json.loads(path.read_text()) if path.exists() else build()


def views(fitxa):
    mods = " · ".join(m["titol"] for m in fitxa["modalitats"] if m["titol"] != fitxa["titol"])
    short = " · ".join(x for x in (fitxa["titol"], mods, fitxa.get("paraules", "")) if x)
    long = " ".join(x for x in (short, fitxa.get("que_es", ""), fitxa.get("a_qui", "")) if x)
    return short, long[:1500]


class BM25:
    def __init__(self, docs, k1=1.2, b=0.75):
        self.k1, self.b = k1, b
        self.tfs = [Counter(d) for d in docs]
        self.lens = np.array([len(d) for d in docs], dtype=float)
        self.avg = self.lens.mean()
        df = Counter(t for tf in self.tfs for t in tf)
        n = len(docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self.post = defaultdict(list)
        for i, tf in enumerate(self.tfs):
            for t in tf:
                self.post[t].append(i)

    def scores(self, query):
        out = np.zeros(len(self.tfs))
        for t in set(query):
            idf = self.idf.get(t)
            if idf is None:
                continue
            for i in self.post[t]:
                f = self.tfs[i][t]
                out[i] += idf * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * self.lens[i] / self.avg))
        return out


class Retriever:
    def __init__(self, embedder=DEFAULT_EMBEDDER, use_queries=True, *, catalogue=None):
        cat = load_catalog() if catalogue is None else catalogue
        self.snapshot = cat["snapshot"]
        self.fitxes = cat["fitxes"]
        self.by_id = {f["id"]: f for f in self.fitxes}
        texts = [views(f) for f in self.fitxes]
        lex = []
        for f, (short, long) in zip(self.fitxes, texts):
            cats = " ".join(f.get("categories", []))
            lex.append(terms(short) * 3 + terms(long) + terms(cats))
        # Optional synthetic citizen queries: extra text per fitxa (doc2query).
        self.queries = {}
        qpath = BUILD / "queries.json"
        if use_queries and qpath.exists():
            self.queries = json.loads(qpath.read_text())
            for i, f in enumerate(self.fitxes):
                lex[i] += terms(" ".join(self.queries.get(f["id"], [])))
        self.bm25 = BM25(lex)
        self.embedder = embedder
        self.model = None
        if embedder:
            self._load_dense(texts)

    def _load_dense(self, texts):
        hf, self.qprefix, pprefix = EMBEDDERS[self.embedder]
        # GENCAT_EMBED_PATH points at a local copy of the model (offline nodes such as MN5).
        self.device = embed_device()
        name = os.environ.get("GENCAT_EMBED_PATH") or hf
        try:
            self.model = load_encoder(name, self.embedder, self.device)
        except RuntimeError as exc:  # torch.OutOfMemoryError: the GPU is busy (vLLM, another server)
            if self.device != "cuda" or "out of memory" not in str(exc).lower() or os.environ.get("GENCAT_EMBED_DEVICE"):
                raise
            import torch
            torch.cuda.empty_cache()
            print(f"{self.embedder}: not enough GPU memory, loading it on the CPU", file=sys.stderr)
            self.device = "cpu"
            self.model = load_encoder(name, self.embedder, self.device)
        rows, owners = [], []
        for i, (short, long) in enumerate(texts):
            rows += [short, long]
            owners += [i, i]
            for q in self.queries.get(self.fitxes[i]["id"], []):
                rows.append(q)
                owners.append(i)
        key = f"{self.embedder}-{len(rows)}-{self.snapshot}"
        cache = BUILD / f"emb-{key}.npy"
        if cache.exists():
            emb = np.load(cache)
        else:
            t = time.time()
            emb = self.model.encode([pprefix + r for r in rows], batch_size=64, normalize_embeddings=True,
                                    show_progress_bar=False, convert_to_numpy=True).astype(np.float32)
            np.save(cache, emb)
            print(f"embedded {len(rows)} passages with {self.embedder} in {time.time() - t:.0f}s",
                  file=sys.stderr)
        self.emb, self.owners = emb, np.array(owners)
        self.encoder = QueryEncoder(self.model, self.qprefix)

    def dense_scores(self, query):
        q = self.encoder.encode(query)
        sims = self.emb @ q
        best = np.full(len(self.fitxes), -1.0)
        np.maximum.at(best, self.owners, sims)
        return best

    def search(self, query, k=5, rrf_k=20):
        lex = self.bm25.scores(terms(query))
        l_ord = np.argsort(-lex)[:200]
        l_ord = l_ord[lex[l_ord] > 0]
        ranks = [l_ord]
        dense = None
        if self.model is not None:
            dense = self.dense_scores(query)
            ranks.append(np.argsort(-dense)[:200])
        fused = np.zeros(len(self.fitxes))
        for order in ranks:
            if len(order):
                fused[order] += 1.0 / (rrf_k + np.arange(1, len(order) + 1))
        for i, f in enumerate(self.fitxes):
            if fused[i] == 0:
                continue
            if "Ciutadania" in f.get("perfils", []) or f["kind"] != "tramit":
                fused[i] *= 1.15
            if f["termini"].get("obert") is False and not f["termini"].get("proper_inici"):
                fused[i] *= 0.85
        top = np.argsort(-fused)[:k]
        best = fused[top[0]] if len(top) else 1
        return [{"id": self.fitxes[i]["id"], "score": float(fused[i] / best) if best else 0.0,
                 "bm25": float(lex[i]), "dense": float(dense[i]) if dense is not None else None}
                for i in top if fused[i] > 0]


if __name__ == "__main__":
    import sys
    r = Retriever()
    for q in sys.argv[1:] or ["no tinc ingressos i no puc pagar el lloguer"]:
        t = time.time()
        hits = r.search(q, 5)
        print(f"\n{q}  ({(time.time() - t) * 1000:.0f} ms)")
        for h in hits:
            print(f"  {h['id']:>8} {h['score']:.2f}  {r.by_id[h['id']]['titol'][:100]}")
