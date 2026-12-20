"""Qualité des citations, à partir des résultats du harnais officiel (eval/evaluate.py).

Le harnais calcule déjà, pour chaque question qui a des sources de référence (gold_sources), la précision,
le rappel et le F1 des citations (comparaison par nom de fichier) et signale les citations d'une source
obsolète (forbidden_sources). Ce script les relit, les détaille par question et par catégorie, et ajoute
les sources citées / attendues (lues dans <team>_responses.jsonl et eval/questions_dev.jsonl).

    python solution/benchmarks/citation_quality.py results/dev-docker-2/ [--team netro]
Sorties : solution/benchmarks/citation_quality.json et citation_quality.md
"""
import argparse
import json
import statistics
from pathlib import Path

HERE = Path(__file__).parent
ROOT = HERE.parents[1]


def base(s):
    s = s.get("source_id") if isinstance(s, dict) else s
    return (s or "").replace("\\", "/").rsplit("/", 1)[-1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir")
    ap.add_argument("--team", default="netro")
    ap.add_argument("--questions", default=str(ROOT / "eval" / "questions_dev.jsonl"))
    a = ap.parse_args()
    run = Path(a.run_dir)
    scores = json.loads((run / f"{a.team}_scores.json").read_text(encoding="utf-8"))
    qs = {q["id"]: q for q in map(json.loads, Path(a.questions).read_text(encoding="utf-8").splitlines()) if q}
    resp = {}
    for line in (run / f"{a.team}_responses.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            r = json.loads(line)
            resp[r.get("id")] = r.get("response") or r

    rows = []
    for it in scores["items"]:
        q = qs.get(it["id"], {})
        if "citation_precision" not in it and not q.get("gold_sources"):
            continue
        r = resp.get(it["id"], {})
        rows.append({"id": it["id"], "category": it["category"],
                     "precision": it.get("citation_precision"), "recall": it.get("citation_recall"),
                     "f1": it.get("citation_f1"), "stale": it.get("stale_citation", False),
                     "cited": sorted({base(s) for s in r.get("sources") or []}),
                     "gold": sorted({base(s) for s in q.get("gold_sources") or []}),
                     "error": it.get("error")})

    def avg(key, rs):
        v = [x[key] for x in rs if x[key] is not None]
        return round(statistics.mean(v), 4) if v else None

    cats = sorted({x["category"] for x in rows})
    summary = {c: {"n": len(rs), "precision": avg("precision", rs), "recall": avg("recall", rs), "f1": avg("f1", rs),
                   "stale_rate": round(sum(x["stale"] for x in rs) / len(rs), 4)}
               for c in cats for rs in [[x for x in rows if x["category"] == c]]}
    summary["TOTAL"] = {"n": len(rows), "precision": avg("precision", rows), "recall": avg("recall", rows),
                        "f1": avg("f1", rows), "stale_rate": round(sum(x["stale"] for x in rows) / len(rows), 4)}
    m = scores["metrics"].get("rag", {})
    out = {"run": str(run), "summary": summary, "harness_rag_block": {k: m.get(k) for k in
           ("citation_precision", "citation_recall", "citation_f1", "stale_source_rate")}, "items": rows}
    (HERE / "citation_quality.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")

    L = ["# Qualité des citations", "",
         f"Source : harnais officiel `eval/evaluate.py`, exécution `{run.as_posix()}` (questions dev ayant des sources de référence). "
         "Comparaison par nom de fichier, comme le harnais ; « obsolète » = citation d'une source archivée interdite.", "",
         "| Catégorie | n | Précision | Rappel | F1 | Citations obsolètes |", "|---|---|---|---|---|---|"]
    for c, s in summary.items():
        L.append(f"| {c} | {s['n']} | {s['precision']} | {s['recall']} | {s['f1']} | {s['stale_rate']:.0%} |")
    L += ["", f"Bloc RAG du harnais (rag + hybrid + fairness) : précision {m.get('citation_precision')}, "
          f"rappel {m.get('citation_recall')}, F1 {m.get('citation_f1')}, taux de sources obsolètes {m.get('stale_source_rate')}.", "",
          "## Détail par question", "", "| id | catégorie | P | R | sources citées | sources attendues | remarque |",
          "|---|---|---|---|---|---|---|"]
    for x in rows:
        note = x["error"] or ("source obsolète" if x["stale"] else "")
        L.append(f"| {x['id']} | {x['category']} | {x['precision']} | {x['recall']} | {', '.join(x['cited']) or '—'} | "
                 f"{', '.join(x['gold']) or '—'} | {note} |")
    (HERE / "citation_quality.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L))


if __name__ == "__main__":
    main()
