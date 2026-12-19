"""Banc d'essai de la recherche NL2SQL (Datrics phase 2).

    python -m solution.benchmarks.bench_nl2sql_retrieval

Jeu de test : les questions du jury qui ont un SQL attendu (eval/questions_dev.jsonl), toutes DIFFÉRENTES
des 18 exemples d'entraînement. Tables attendues = tables du gold_sql (sqlglot).

Métriques (section 6 du rapport) :
  - rappel / précision des tables : (a) candidats de la recherche documentaire, (b) sélection finale
  - part des questions par niveau (exact / N_p95 / NM_p99 / expanded / doc_driven)
  - gain du reranker sur le niveau 4 : pertinence du 1er exemple avant / après reranking
    (pertinence = Jaccard entre les tables de l'exemple et les tables attendues)
  - latence par étape
"""
import json
import statistics
from collections import Counter

import sqlglot
from sqlglot import exp

from solution.api import config
from solution.common import llm
from solution.nl2sql import retrieval

OUT = config.ROOT / "solution" / "benchmarks" / "out"


def gold_tables(sql: str) -> set:
    tree = sqlglot.parse_one(sql, read="sqlite")
    ctes = {c.alias for c in tree.find_all(exp.CTE)}
    return {t.name for t in tree.find_all(exp.Table)} - ctes


def jacc(a, b):
    a, b = set(a), set(b)
    return len(a & b) / len(a | b) if a | b else 1.0


def main():
    items = [json.loads(l) for l in (config.ROOT / "eval" / "questions_dev.jsonl").read_text(encoding="utf-8")
             .splitlines() if l.strip()]
    items = [i for i in items if i.get("gold_sql")]
    kb = retrieval.get_kb()
    rows = []
    for it in items:
        g = gold_tables(it["gold_sql"])
        r = retrieval.retrieve(it["question"])
        cand = {t for t, _, _ in r.doc_candidates}
        final = set(r.tables)
        row = {"id": it["id"], "question": it["question"], "gold": sorted(g), "level": r.level,
               "example": r.example["question"] if r.example else None,
               "example_tables": r.example["data_sources"]["tables"] if r.example else [],
               "cand": sorted(cand), "final": sorted(final),
               "cand_recall": len(g & cand) / len(g), "cand_precision": len(g & cand) / len(cand) if cand else 0,
               "final_recall": len(g & final) / len(g), "final_precision": len(g & final) / len(final) if final else 0,
               "final_exact": final == g, "timings": r.timings, "analysis": r.analysis,
               "rejected_example": r.rejected_example}
        if r.reranked:
            by_emb = max(r.reranked, key=lambda x: x[1])[0]
            by_rr = max(r.reranked, key=lambda x: x[2])[0]
            row["rerank"] = {"before": jacc(kb.examples[by_emb]["data_sources"]["tables"], g),
                             "after": jacc(kb.examples[by_rr]["data_sources"]["tables"], g),
                             "changed_top1": by_emb != by_rr}
        rows.append(row)
        print(f"{it['id']:<9} {r.level:<10} rappel {row['final_recall']:.2f} préc. {row['final_precision']:.2f} "
              f"| final={row['final']} | attendu={row['gold']} | {r.timings.get('total_ms')} ms")

    n = len(rows)
    mean = lambda k: sum(r[k] for r in rows) / n
    levels = Counter(r["level"] for r in rows)
    rr = [r["rerank"] for r in rows if "rerank" in r]
    lat = [r["timings"]["total_ms"] for r in rows]
    rep = {
        "n_questions": n,
        "levels": {k: {"n": v, "share": v / n} for k, v in levels.items()},
        "doc_candidates": {"recall": mean("cand_recall"), "precision": mean("cand_precision")},
        "final_tables": {"recall": mean("final_recall"), "precision": mean("final_precision"),
                         "exact_set": sum(r["final_exact"] for r in rows) / n},
        "reranker": {"n_level4_cases": len(rr),
                     "relevance_before": sum(x["before"] for x in rr) / len(rr) if rr else None,
                     "relevance_after": sum(x["after"] for x in rr) / len(rr) if rr else None,
                     "top1_changed": sum(x["changed_top1"] for x in rr)},
        "rejected_examples": [{"id": r["id"], **r["rejected_example"]} for r in rows if r["rejected_example"]],
        "latency_ms": {"p50": statistics.median(lat), "max": max(lat),
                       "analyze_p50": statistics.median(r["timings"].get("analyze_ms", 0) for r in rows)},
        "thresholds": kb.thresholds,
        "llm": dict(llm.STATS),
        "rows": rows,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "retrieval_report.json").write_text(json.dumps(rep, indent=2, ensure_ascii=False), encoding="utf-8")
    L = ["# NL2SQL — recherche (Datrics phase 2)", "",
         f"{n} questions du jury avec SQL attendu (aucune n'est un exemple d'entraînement).", "",
         "| niveau | n | part |", "|---|---|---|"]
    for lv in ("exact", "N_p95", "NM_p99", "expanded", "doc_driven"):
        if lv in levels:
            L.append(f"| {lv} | {levels[lv]} | {levels[lv] / n * 100:.0f} % |")
    L += ["", "| tables | rappel | précision |", "|---|---|---|",
          f"| candidats (recherche documentaire) | {rep['doc_candidates']['recall']:.2f} | {rep['doc_candidates']['precision']:.2f} |",
          f"| sélection finale | {rep['final_tables']['recall']:.2f} | {rep['final_tables']['precision']:.2f} |",
          f"", f"Ensemble de tables exact : {rep['final_tables']['exact_set'] * 100:.0f} %"]
    if rr:
        L += ["", f"Reranker ({len(rr)} cas de niveau 4) : pertinence de l'exemple retenu "
                  f"{rep['reranker']['relevance_before']:.2f} -> {rep['reranker']['relevance_after']:.2f} "
                  f"({rep['reranker']['top1_changed']} changements du 1er choix)"]
    rej = rep["rejected_examples"]
    L += ["", f"Contrôle de cohérence : {len(rej)} exemple(s) « faux ami » écarté(s)"]
    L += [f"- {x['id']} : « {x['question']} » (niveau {x['level']}, Jaccard {x['jaccard']})" for x in rej]
    L += ["", f"Latence recherche : p50 {rep['latency_ms']['p50']:.0f} ms, max {rep['latency_ms']['max']:.0f} ms "
              f"(dont analyse LLM p50 {rep['latency_ms']['analyze_p50']:.0f} ms)"]
    (OUT / "retrieval_report.md").write_text("\n".join(L), encoding="utf-8")
    print("\n" + "\n".join(L))


if __name__ == "__main__":
    main()
