#!/usr/bin/env python3
"""Stratégie C : découpage sémantique (comparé à A = taille fixe et B = par titres dans le benchmark).

Principe : on reprend le texte déjà nettoyé de chaque document (sorties B de html_ingest.py et pdf_ingest.py),
on le découpe en unités (phrases ; un tableau = une unité), on calcule l'embedding bge-m3 de chaque unité,
et on coupe là où la similarité entre deux unités consécutives chute (sous le percentile --percentile du document).
Bornes de taille : pas de coupe sous --min-words, coupe forcée au-delà de --max-words.

Usage (depuis la racine du repo, Ollama lancé) :
    python solution/ingestion/semantic_chunk.py
Sortie : solution/ingestion/out/chunks_semantic.jsonl (même format que les autres) + semantic_report.json
Ensuite : python solution/ingestion/load_kb.py   (charge aussi la stratégie C_semantic)
"""
import argparse
import json
import re
import statistics
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from common.embed import EMBEDDING_MODEL, embed  # noqa: E402

OUT_DIR = HERE / "out"
SENTENCE_SPLIT = re.compile(r"(?<=[.!?;])\s+(?=[A-ZÀ-ÖØ-Ý0-9«\"(-])")


def units_of(chunks):
    """Chunks B d'un document (dans l'ordre) -> unités [(texte, locator)] : phrases, ou tableau entier."""
    units = []
    for c in chunks:
        body = c["text"].split("\n\n", 1)[1] if "\n\n" in c["text"] else c["text"]
        table = []
        for line in body.split("\n") + [""]:
            if line.startswith("|"):
                table.append(line)
                continue
            if table:
                units.append(("\n".join(table), c["locator"])); table = []
            line = line.strip()
            if not line:
                continue
            for s in SENTENCE_SPLIT.split(line):
                if s.strip():
                    units.append((s.strip(), c["locator"]))
    return units


def split_semantic(units, vecs, percentile, min_words, max_words):
    """Renvoie des groupes d'indices d'unités consécutives."""
    if len(units) <= 1:
        return [list(range(len(units)))], []
    sims = [float(np.dot(vecs[i], vecs[i + 1])) for i in range(len(units) - 1)]
    threshold = float(np.percentile(sims, percentile)) if len(sims) >= 3 else min(sims) - 1
    groups, cur, words = [], [0], len(units[0][0].split())
    for i in range(1, len(units)):
        w = len(units[i][0].split())
        is_break = sims[i - 1] < threshold and words >= min_words
        if is_break or words + w > max_words:
            groups.append(cur); cur, words = [], 0
        cur.append(i); words += w
    groups.append(cur)
    # un dernier groupe trop petit est rattaché au précédent
    if len(groups) > 1 and sum(len(units[i][0].split()) for i in groups[-1]) < min_words:
        last = groups.pop()
        groups[-1] += last
    return groups, sims


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--percentile", type=float, default=20, help="coupe sous ce percentile de similarité (par document)")
    ap.add_argument("--min-words", type=int, default=20)
    ap.add_argument("--max-words", type=int, default=150)
    ap.add_argument("--out", default=str(OUT_DIR))
    a = ap.parse_args()
    out = Path(a.out)

    docs = {}
    for name in ("chunks_html_headers.jsonl", "chunks_pdf_headers.jsonl"):
        p = out / name
        if not p.exists():
            sys.exit(f"{p} manquant : lance d'abord html_ingest.py et pdf_ingest.py")
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                c = json.loads(line)
                docs.setdefault(c["source_id"], []).append(c)

    t0 = time.time()
    all_units = {sid: units_of(sorted(cs, key=lambda c: c["position"])) for sid, cs in docs.items()}
    flat = [u[0] for us in all_units.values() for u in us]
    print(f"{len(flat)} unités (phrases ou tableaux) dans {len(docs)} documents : embeddings {EMBEDDING_MODEL}...")
    flat_vecs = np.array(embed(flat), dtype=np.float32)
    emb_seconds = time.time() - t0

    chunks, all_sims, k = [], [], 0
    for sid, units in all_units.items():
        vecs = flat_vecs[k:k + len(units)]; k += len(units)
        if not units:
            continue
        meta = docs[sid][0]
        groups, sims = split_semantic(units, vecs, a.percentile, a.min_words, a.max_words)
        all_sims += sims
        for pos, g in enumerate(groups):
            body = "\n".join(units[i][0] for i in g)
            text = f"{meta['title']}\n\n{body}"
            chunks.append({
                "chunk_id": f"{sid}#{pos}", "source_id": sid, "position": pos, "locator": units[g[0]][1],
                "heading_path": meta["title"], "text": text, "n_words": len(text.split()), "status": meta["status"],
                "version": meta.get("version"), "modified": meta.get("modified"), "lang": meta.get("lang"),
                "title": meta["title"], "suspect": False, "injections_removed": 0, "strategy": "semantic",
            })

    with (out / "chunks_semantic.jsonl").open("w", encoding="utf-8") as f:
        for c in chunks:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")
    lens = [c["n_words"] for c in chunks]
    report = {
        "strategy": "semantic", "model": EMBEDDING_MODEL, "units": len(flat), "chunks": len(chunks),
        "chunks_per_doc": round(len(chunks) / len(docs), 2), "avg_chunk_words": round(statistics.mean(lens), 1),
        "min_chunk_words": min(lens), "max_chunk_words": max(lens), "percentile": a.percentile,
        "min_words": a.min_words, "max_words": a.max_words, "embedding_seconds": round(emb_seconds, 1),
        "adjacent_similarity": {"p10": round(float(np.percentile(all_sims, 10)), 3), "median": round(float(np.median(all_sims)), 3),
                                "p90": round(float(np.percentile(all_sims, 90)), 3)} if all_sims else None,
    }
    (out / "semantic_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{len(chunks)} chunks écrits dans {out / 'chunks_semantic.jsonl'}")
    for key in ("chunks_per_doc", "avg_chunk_words", "min_chunk_words", "max_chunk_words", "embedding_seconds",
                "adjacent_similarity"):
        print(f"  {key}: {report[key]}")


if __name__ == "__main__":
    main()
