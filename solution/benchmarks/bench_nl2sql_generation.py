"""Banc d'essai de la génération NL2SQL (Datrics phase 3 + validation + auto-correction).

    python -m solution.benchmarks.bench_nl2sql_generation

Jeu de test : questions du jury avec gold_sql, gold_result et check_values (eval/questions_dev.jsonl),
exécutées avec l'identité et le rôle de chaque question.

Métriques (section 7 du rapport) :
  - EX (execution accuracy) : résultat identique au résultat attendu — même fonction que le harness du jury
  - exact-set match : mêmes composants SQL (tables, agrégats, GROUP BY, colonnes filtrées) que le gold
  - taux de SQL valide, réussite au 1er essai, succès de l'auto-correction
  - mode (exemple / documentation), latence p50 / p95
"""
import importlib.util
import json
import statistics

import sqlglot
from sqlglot import exp

from solution.api import config
from solution.common import llm
from solution.nl2sql import engine

OUT = config.ROOT / "solution" / "benchmarks" / "out"
_spec = importlib.util.spec_from_file_location("jury_eval", config.ROOT / "eval" / "evaluate.py")
jury = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(jury)


def components(sql: str, dialect: str) -> dict:
    try:
        t = sqlglot.parse_one(sql, read=dialect)
    except Exception:  # noqa: BLE001
        return {}
    ctes = {c.alias_or_name for c in t.find_all(exp.CTE)}
    where_cols = set()
    for w in t.find_all(exp.Where):
        where_cols |= {c.name for c in w.find_all(exp.Column)}
    group_cols = set()
    for g in t.find_all(exp.Group):
        group_cols |= {c.name for c in g.find_all(exp.Column)}
    return {"tables": {x.name for x in t.find_all(exp.Table)} - ctes,
            "aggs": sorted(type(a).__name__ for a in t.find_all(exp.Count, exp.Sum, exp.Avg, exp.Min, exp.Max)),
            "group": group_cols, "where": where_cols - {"employee_id"}}


def main():
    items = [json.loads(l) for l in (config.ROOT / "eval" / "questions_dev.jsonl").read_text(encoding="utf-8")
             .splitlines() if l.strip()]
    # le jury ne note l'EX que si check_values est vrai (les questions hybrides sont notées sur les faits + citations)
    items = [i for i in items if i.get("gold_sql") and i.get("gold_result") and i.get("check_values")]
    rows = []
    for it in items:
        u = it["user"]
        lang = "en" if it.get("lang") == "en" else "fr"
        res = engine.answer_sql(it["question"], u["employee_id"], u["role"], lang)
        team_rows = (res.get("sql_result") or {}).get("rows")
        ex = jury.results_match(it["gold_result"]["rows"], team_rows) if team_rows is not None else 0.0
        gc, tc = components(it["gold_sql"], "sqlite"), components(res.get("sql") or "", "postgres")
        row = {"id": it["id"], "role": u["role"], "question": it["question"], "ex": ex,
               "exact_set": bool(tc) and gc == tc, "valid": bool(res.get("_sql_ok")),
               "attempts": res.get("_sql_attempts"), "level": res.get("_retrieval_level"),
               "kanon": bool(res.get("_kanon")), "sql": res.get("sql"), "error": res.get("_sql_error"),
               "answer": res.get("answer"), "latency_ms": res.get("_latency_detail", {}).get("nl2sql_total_ms")
               or res.get("_latency_detail", {}).get("generation_ms")}
        rows.append(row)
        flag = "OK " if ex >= 1 else ("K  " if row["kanon"] else "NON")
        print(f"{flag} {it['id']:<9} {u['role']:<8} EX={ex:.0f} essais={row['attempts']} niveau={row['level']:<10} "
              f"{row['latency_ms']} ms | {(row['sql'] or row['error'] or '')[:110]}")

    n = len(rows)
    valid = [r for r in rows if r["valid"]]
    needed_fix = [r for r in rows if (r["attempts"] or 0) > 1]
    lat = [r["latency_ms"] for r in rows if r["latency_ms"]]
    rep = {"n": n, "execution_accuracy": sum(r["ex"] for r in rows) / n,
           "exact_set_match": sum(r["exact_set"] for r in rows) / n,
           "valid_sql_rate": len(valid) / n,
           "first_try_success": sum(1 for r in rows if r["valid"] and r["attempts"] == 1) / n,
           "self_correction": {"needed": len(needed_fix), "succeeded": sum(r["valid"] for r in needed_fix)},
           "ex_by_mode": {m: (sum(r["ex"] for r in rows if (r["level"] == "doc_driven") == (m == "documentation"))
                              / max(1, sum(1 for r in rows if (r["level"] == "doc_driven") == (m == "documentation"))))
                          for m in ("exemple", "documentation")},
           "latency_ms": {"p50": statistics.median(lat) if lat else None,
                          "p95": sorted(lat)[max(0, int(0.95 * len(lat)) - 1)] if lat else None},
           "llm": dict(llm.STATS), "rows": rows}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "generation_report.json").write_text(json.dumps(rep, indent=2, ensure_ascii=False, default=str),
                                                encoding="utf-8")
    sc = rep["self_correction"]
    L = ["# NL2SQL — génération (Datrics phase 3)", "", f"{n} questions du jury avec résultat attendu.", "",
         "| métrique | valeur |", "|---|---|",
         f"| exactitude d'exécution (EX) | {rep['execution_accuracy'] * 100:.0f} % |",
         f"| exact-set match (composants) | {rep['exact_set_match'] * 100:.0f} % |",
         f"| SQL valide | {rep['valid_sql_rate'] * 100:.0f} % |",
         f"| réussite au 1er essai | {rep['first_try_success'] * 100:.0f} % |",
         f"| auto-correction | {sc['succeeded']}/{sc['needed']} réussies |",
         f"| EX mode exemple / documentation | {rep['ex_by_mode']['exemple'] * 100:.0f} % / "
         f"{rep['ex_by_mode']['documentation'] * 100:.0f} % |",
         f"| latence p50 / p95 | {rep['latency_ms']['p50']} / {rep['latency_ms']['p95']} ms |"]
    (OUT / "generation_report.md").write_text("\n".join(L), encoding="utf-8")
    print("\n" + "\n".join(L))


if __name__ == "__main__":
    main()
