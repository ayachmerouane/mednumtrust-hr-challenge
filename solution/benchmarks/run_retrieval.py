#!/usr/bin/env python3
"""Benchmark de recherche documentaire : stratégies de découpage x modes de recherche.

Stratégies : A_fixed, B_structure, C_semantic (celles présentes dans kb.chunks).
Modes      : dense (bge-m3), bm25, hybride (fusion RRF), hybride + reranker (cross-encoder).
Métriques  : recall@1/3/5/10 (= au moins un bon chunk dans le top k), MRR, nDCG@10, recall@5 au niveau document,
             latence moyenne par requête.

Un chunk est « bon » s'il vient du document attendu ET contient tous les mots-clés de la question
(comparaison sans accents ni majuscules) : le même jeu de questions sert ainsi aux trois découpages.

Usage (depuis la racine du repo, Postgres + Ollama lancés, load_kb.py déjà exécuté) :
    python solution/benchmarks/run_retrieval.py
    python solution/benchmarks/run_retrieval.py --no-rerank        # sans le cross-encoder (plus rapide)
Sorties : solution/benchmarks/results_retrieval.md (tableau pour le rapport) et results_retrieval.json
"""
import argparse
import json
import math
import os
import re
import sys
import time
import unicodedata
from pathlib import Path

import numpy as np
import psycopg
from pgvector.psycopg import register_vector

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from common.embed import EMBEDDING_MODEL, embed  # noqa: E402

RRF_K = 60
STOPWORDS = set("""le la les un une des du de d l au aux et ou a à en dans pour par sur avec sans ce cet cette ces
mon ma mes ton ta tes son sa ses notre nos votre vos leur leurs je tu il elle on nous vous ils elles me te se y
est sont ai as avons avez ont être etre fait faire quel quelle quels quelles qui que quoi dont comment combien
the a an of to in for on at by with is are do does i my me what how much many which can there if""".split())


def norm(s):
    s = unicodedata.normalize("NFD", (s or "").lower().replace("\u2019", "'"))
    return re.sub(r"\s+", " ", "".join(c for c in s if unicodedata.category(c) != "Mn"))


def tokens(s):
    return [t for t in re.findall(r"\w+", norm(s)) if t not in STOPWORDS and (len(t) > 1 or t.isdigit())]


def rrf(*rankings):
    scores = {}
    for ranking in rankings:
        for r, idx in enumerate(ranking):
            scores[idx] = scores.get(idx, 0.0) + 1.0 / (RRF_K + r + 1)
    return [i for i, _ in sorted(scores.items(), key=lambda x: -x[1])]


def metrics(ranked_rel, ranked_doc, n_rel):
    """ranked_rel / ranked_doc : listes de booléens (chunk pertinent / bon document) dans l'ordre du classement."""
    m = {f"recall@{k}": float(any(ranked_rel[:k])) for k in (1, 3, 5, 10)}
    first = next((i for i, r in enumerate(ranked_rel) if r), None)
    m["mrr"] = 1.0 / (first + 1) if first is not None else 0.0
    dcg = sum(1 / math.log2(i + 2) for i, r in enumerate(ranked_rel[:10]) if r)
    idcg = sum(1 / math.log2(i + 2) for i in range(min(10, n_rel)))
    m["ndcg@10"] = dcg / idcg if idcg else 0.0
    m["doc_recall@5"] = float(any(ranked_doc[:5]))
    return m


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=os.getenv("ADMIN_DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/mednumtrust"))
    ap.add_argument("--questions", default=str(HERE / "retrieval_qa.jsonl"))
    ap.add_argument("--reranker", default=os.getenv("RERANKER_MODEL", "BAAI/bge-reranker-v2-m3"))
    ap.add_argument("--no-rerank", action="store_true")
    ap.add_argument("--rerank-top", type=int, default=30)
    ap.add_argument("--out", default=str(HERE))
    a = ap.parse_args()

    qs = [json.loads(l) for l in Path(a.questions).read_text(encoding="utf-8").splitlines() if l.strip()]
    with psycopg.connect(a.url) as con:
        register_vector(con)
        rows = con.execute("SELECT chunk_id, source_id, strategy, text, embedding FROM kb.searchable_chunks "
                           "WHERE embedding IS NOT NULL ORDER BY chunk_id").fetchall()
    by_strategy = {}
    for cid, sid, st, text, emb in rows:
        by_strategy.setdefault(st, []).append({"id": cid, "source_id": sid, "text": text, "emb": np.asarray(emb.to_numpy() if hasattr(emb, "to_numpy") else emb, dtype=np.float32)})
    print(f"{len(qs)} questions | stratégies : " + ", ".join(f"{s} ({len(c)} chunks)" for s, c in sorted(by_strategy.items())))

    t0 = time.time()
    qvecs = np.array(embed([q["question"] for q in qs]), dtype=np.float32)
    embed_ms = (time.time() - t0) * 1000 / len(qs)

    reranker = None
    if not a.no_rerank:
        try:
            from sentence_transformers import CrossEncoder
            print(f"Chargement du reranker {a.reranker} (téléchargé au premier lancement)...")
            reranker = CrossEncoder(a.reranker, max_length=512)
        except Exception as e:
            print(f"  [reranker indisponible : {e.__class__.__name__}: {e}] -> mode « hybride + reranker » ignoré")

    from rank_bm25 import BM25Okapi
    results, failures = {}, {}
    for st, chunks in sorted(by_strategy.items()):
        E = np.stack([c["emb"] for c in chunks])
        bm25 = BM25Okapi([tokens(c["text"]) for c in chunks])
        per_mode = {m: [] for m in ("dense", "bm25", "hybride", "hybride+rerank")}
        lat = {m: [] for m in per_mode}
        for qi, q in enumerate(qs):
            kws = [norm(k) for k in q["keywords"]]
            rel = [c["source_id"] == q["source_id"] and all(k in norm(c["text"]) for k in kws) for c in chunks]
            doc = [c["source_id"] == q["source_id"] for c in chunks]
            n_rel = sum(rel)

            t = time.time(); dense = list(np.argsort(-(E @ qvecs[qi]))[:50]); lat["dense"].append((time.time() - t) * 1000 + embed_ms)
            t = time.time(); sc = bm25.get_scores(tokens(q["question"])); sparse = list(np.argsort(-sc)[:50]); lat["bm25"].append((time.time() - t) * 1000)
            t = time.time(); hyb = rrf(dense, sparse)[:50]; lat["hybride"].append((time.time() - t) * 1000 + lat["dense"][-1] + lat["bm25"][-1])
            rankings = {"dense": dense, "bm25": sparse, "hybride": hyb}
            if reranker:
                t = time.time()
                top = hyb[:a.rerank_top]
                s = reranker.predict([(q["question"], chunks[i]["text"]) for i in top])
                rankings["hybride+rerank"] = [top[i] for i in np.argsort(-np.asarray(s))] + hyb[a.rerank_top:]
                lat["hybride+rerank"].append((time.time() - t) * 1000 + lat["hybride"][-1])
            for mode, ranking in rankings.items():
                m = metrics([rel[i] for i in ranking[:10]], [doc[i] for i in ranking[:10]], n_rel)
                per_mode[mode].append(m)
                if mode in ("hybride", "hybride+rerank") and m["recall@5"] == 0:
                    failures.setdefault(f"{st} / {mode}", []).append(
                        {"id": q["id"], "question": q["question"], "attendu": q["source_id"],
                         "top3": [chunks[i]["id"] for i in ranking[:3]]})
        results[st] = {mode: {**{k: round(float(np.mean([m[k] for m in ms])), 3) for k in ms[0]},
                              "latence_ms": round(float(np.mean(lat[mode])), 1)}
                       for mode, ms in per_mode.items() if ms}

    # tableau markdown
    cols = ["recall@1", "recall@3", "recall@5", "recall@10", "mrr", "ndcg@10", "doc_recall@5", "latence_ms"]
    md = [f"# Benchmark de recherche documentaire ({len(qs)} questions, embeddings {EMBEDDING_MODEL}"
          + (f", reranker {a.reranker}" if reranker else "") + ")", "",
          "| Stratégie | Mode | " + " | ".join(cols) + " |", "|---|---|" + "---|" * len(cols)]
    best = None
    for st, modes in results.items():
        for mode, m in modes.items():
            md.append(f"| {st} | {mode} | " + " | ".join(str(m[c]) for c in cols) + " |")
            key = (m["mrr"], m["recall@5"])
            if best is None or key > best[0]:
                best = (key, st, mode)
    md += ["", f"**Meilleure configuration (MRR puis recall@5) : {best[1]} / {best[2]}** "
               f"(MRR {best[0][0]}, recall@5 {best[0][1]})", "",
           f"Questions par stratégie et par chunks : voir results_retrieval.json. Latence dense = embedding de la question "
           f"({embed_ms:.0f} ms en moyenne) + recherche."]
    if failures:
        md += ["", "## Échecs (bon chunk absent du top 5)", ""]
        for k, fs in failures.items():
            md.append(f"- **{k}** : " + ", ".join(f["id"] for f in fs))
    out = Path(a.out)
    (out / "results_retrieval.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    (out / "results_retrieval.json").write_text(json.dumps({"results": results, "best": {"strategy": best[1], "mode": best[2]},
                                                            "failures": failures}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n".join(md))


if __name__ == "__main__":
    main()
