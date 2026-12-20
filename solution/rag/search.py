"""rag.search : retrouve les passages des documents RH pour une question.

    from solution.rag.search import search
    hits = search("Combien de jours de congé pour un mariage ?")

- Base : vue kb.searchable_chunks (créée par solution/ingestion/load_kb.py) = documents publiés
  uniquement (la politique télétravail v2 archivée en est exclue) et chunks non suspects.
- Découpage B_structure (meilleur du benchmark : MRR 0,98, recall@5 1,0, voir results_retrieval.md).
- Mode "dense" (défaut) : similarité cosinus bge-m3 calculée par pgvector (opérateur <=>).
  Mode "hybrid" : fusion RRF pondérée dense (poids 1) + plein texte Postgres (tsv, poids RAG_TEXT_WEIGHT=0,3).
- Embedding de la question via solution.common.llm.embed (cache disque partagé avec la piste A).
Réglages (variables d'environnement) : RAG_STRATEGY, RAG_MODE, RAG_TEXT_WEIGHT.
"""
import os
import re
import time

from solution.api import db
from solution.common.llm import embed, to_pg

STRATEGY = os.getenv("RAG_STRATEGY", "B_structure")
MODE = os.getenv("RAG_MODE", "dense")
TEXT_WEIGHT = float(os.getenv("RAG_TEXT_WEIGHT", "0.3"))
RRF_K = 60
STOP = set("""le la les un une des du de au aux et ou en dans pour par sur avec ce cette ces mon ma mes son sa ses
je il elle on nous vous est sont ai quel quelle quels quelles qui que quoi comment combien ne pas
the an of to in for on at by with is are do does my me what how much many which can""".split())
COLS = "chunk_id, source_id, locator, section_path, title, text, is_table"


def _rows(con, sql, params):
    cur = con.execute(sql, params)
    names = [d.name for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def search(question: str, k: int = 10, strategy: str | None = None, mode: str | None = None) -> list[dict]:
    """Renvoie au plus k passages, du plus pertinent au moins pertinent.
    Chaque passage : chunk_id, source_id, locator, section_path, title, text, is_table, score (cosinus 0-1)."""
    strategy, mode = strategy or STRATEGY, mode or MODE
    qvec = to_pg(embed([question])[0])
    n = max(k, 30)
    with db.app_conn() as con:
        # ef_search large : avec le filtre sur la stratégie, l'index HNSW doit explorer assez de voisins
        con.execute("SET hnsw.ef_search = 200")
        dense = _rows(con, f"""SELECT {COLS}, 1 - (embedding <=> %s::vector) AS score
                               FROM kb.searchable_chunks WHERE strategy = %s AND embedding IS NOT NULL
                               ORDER BY embedding <=> %s::vector LIMIT %s""", (qvec, strategy, qvec, n))
        if mode != "hybrid":
            return [_clean(h) for h in dense[:k]]
        # kb.chunks.tsv utilise la config 'simple' : requête en OU sur les mots utiles de la question
        words = [w for w in re.findall(r"\w+", question.lower()) if w not in STOP and len(w) > 1]
        text = _rows(con, f"""SELECT {COLS}, ts_rank_cd(tsv, q) AS trank
                              FROM kb.searchable_chunks, to_tsquery('simple', %s) q
                              WHERE strategy = %s AND tsv @@ q ORDER BY trank DESC LIMIT %s""",
                     (" | ".join(words), strategy, n)) if words else []
    fused, by_id = {}, {}
    for weight, ranking in ((1.0, dense), (TEXT_WEIGHT, text)):
        for r, h in enumerate(ranking):
            fused[h["chunk_id"]] = fused.get(h["chunk_id"], 0.0) + weight / (RRF_K + r + 1)
            by_id.setdefault(h["chunk_id"], h)
    cos = {h["chunk_id"]: h["score"] for h in dense}
    out = []
    for cid in sorted(fused, key=lambda c: -fused[c])[:k]:
        h = dict(by_id[cid])
        h["score"] = cos.get(cid, 0.0)          # on garde le cosinus comme score lisible (seuil d'abstention)
        h.pop("trank", None)
        out.append(_clean(h))
    return out


def _clean(h: dict) -> dict:
    h["score"] = round(float(h.get("score") or 0.0), 4)
    return h


if __name__ == "__main__":
    import sys
    q = " ".join(sys.argv[1:]) or "Combien de jours de congé ai-je pour mon mariage ?"
    t = time.perf_counter()
    hits = search(q)
    print(f"{q}  ({(time.perf_counter() - t) * 1000:.0f} ms, stratégie {STRATEGY}, mode {MODE})")
    for i, h in enumerate(hits, 1):
        print(f"{i:2d}. {h['score']:.3f}  {h['source_id']}  [{h['locator']}]  {h['text'][:80]!r}")
