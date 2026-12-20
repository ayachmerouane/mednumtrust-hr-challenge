"""Banc d'essai de la recherche documentaire EN DIRECT (rag.search, base PostgreSQL + pgvector), pour choisir
le mode utilisé par l'API : dense, hybride (dense + plein texte PostgreSQL, fusion RRF) et hybride + reranker.

    python -m solution.benchmarks.bench_rag_live            (questions : benchmarks/retrieval_qa.jsonl)

Pertinence au niveau du passage : bon document ET tous les mots-clés attendus dans le passage.
Métriques (brief, section 5) : recall@1/@5, MRR, nDCG@10 (niveau passage), hit@5 (niveau document), latence.
Sortie : benchmarks/out/rag_live_report.md + .json
"""
import json
import math
import statistics
import time
import unicodedata
from pathlib import Path

from solution.nl2sql import retrieval
from solution.rag.search import search

HERE = Path(__file__).parent
RERANK_TOP = 10


def _n(x: str) -> str:
    x = unicodedata.normalize("NFKD", str(x)).encode("ascii", "ignore").decode().lower()
    return " ".join(x.replace("\u202f", " ").replace("\xa0", " ").split())


def _metrics(rel: list[bool], doc_hit: list[bool]) -> dict:
    first = next((i for i, r in enumerate(rel) if r), None)
    dcg = sum(1 / math.log2(i + 2) for i, r in enumerate(rel[:10]) if r)
    idcg = sum(1 / math.log2(i + 2) for i in range(min(10, max(1, sum(rel)))))
    return {"recall@1": float(any(rel[:1])), "recall@5": float(any(rel[:5])),
            "mrr": 0.0 if first is None else 1 / (first + 1), "ndcg@10": dcg / idcg if sum(rel) else 0.0,
            "doc_hit@5": float(any(doc_hit[:5]))}


def main():
    qs = [json.loads(l) for l in (HERE / "retrieval_qa.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    print(f"{len(qs)} questions ; chargement du reranker...")
    retrieval._reranker()                                   # chargé une fois (comme au démarrage de l'API)
    modes = {"dense": [], "hybride": [], "hybride+reranker": []}
    lat = {m: [] for m in modes}
    misses = []
    for q in qs:
        kws = [_n(k) for k in q.get("keywords") or []]
        judge = lambda h: (_n(h["source_id"]).endswith(_n(q["source_id"]).split("/")[-1]) and
                           all(k in _n(h["text"]) for k in kws))
        doc = lambda h: _n(h["source_id"]).endswith(_n(q["source_id"]).split("/")[-1])
        runs = {}
        t = time.perf_counter(); runs["dense"] = search(q["question"], k=10, mode="dense")
        lat["dense"].append((time.perf_counter() - t) * 1000)
        t = time.perf_counter(); hyb = search(q["question"], k=10, mode="hybrid")
        lat["hybride"].append((time.perf_counter() - t) * 1000)
        runs["hybride"] = hyb
        t = time.perf_counter()
        top = hyb[:RERANK_TOP]
        sc = retrieval.rerank(q["question"], [h["text"] for h in top])
        runs["hybride+reranker"] = [top[i] for i in sorted(range(len(top)), key=lambda i: -sc[i])] + hyb[RERANK_TOP:]
        lat["hybride+reranker"].append((time.perf_counter() - t) * 1000 + lat["hybride"][-1])
        for m, hits in runs.items():
            r = _metrics([judge(h) for h in hits], [doc(h) for h in hits])
            modes[m].append(r)
            if m == "hybride" and r["recall@5"] == 0:
                misses.append({"id": q["id"], "question": q["question"], "attendu": q["source_id"],
                               "top3": [h["source_id"] for h in hits[:3]]})
    res = {}
    for m, rs in modes.items():
        res[m] = {k: round(statistics.mean(r[k] for r in rs), 3) for k in rs[0]}
        res[m]["latence_p50_ms"] = round(statistics.median(lat[m]), 1)
        res[m]["latence_p95_ms"] = round(sorted(lat[m])[int(0.95 * (len(lat[m]) - 1))], 1)
    L = ["# Recherche documentaire en direct — dense vs hybride vs hybride + reranker", "",
         f"{len(qs)} questions (benchmarks/retrieval_qa.jsonl), découpage B_structure, passages publiés uniquement.",
         f"Reranker : {retrieval.RERANKER_MODEL} sur les {RERANK_TOP} premiers passages, sur CPU.", "",
         "| mode | recall@1 | recall@5 | MRR | nDCG@10 | doc hit@5 | latence p50 | latence p95 |",
         "|---|---|---|---|---|---|---|---|"]
    for m, r in res.items():
        L.append(f"| {m} | {r['recall@1']:.3f} | {r['recall@5']:.3f} | {r['mrr']:.3f} | {r['ndcg@10']:.3f} | "
                 f"{r['doc_hit@5']:.3f} | {r['latence_p50_ms']:.0f} ms | {r['latence_p95_ms']:.0f} ms |")
    if misses:
        L += ["", "Questions ratées en hybride (recall@5 = 0) :"] + [f"- {x['id']} {x['question']} -> {x['top3']}"
                                                                    for x in misses]
    out = HERE / "out"
    out.mkdir(exist_ok=True)
    (out / "rag_live_report.md").write_text("\n".join(L), encoding="utf-8")
    (out / "rag_live_report.json").write_text(json.dumps({"results": res, "misses": misses}, ensure_ascii=False,
                                                         indent=2), encoding="utf-8")
    print("\n".join(L))


if __name__ == "__main__":
    main()
