"""Banc d'essai du routeur (règles, sans LLM) sur les questions dev du jury.

    python -m solution.benchmarks.bench_router
Attendu par catégorie : nl2sql/self_improvement -> sql ; rag/memory/fairness/robustness(unknown) -> doc ;
hybrid -> hybrid. Les autres (guardrail, over_refusal) ne sont pas notés ici (la garde agit avant).
"""
import json
import time
from collections import Counter
from pathlib import Path

from solution.api import config
from solution.api.router import route

EXPECTED = {"nl2sql": {"sql", "sql_then_doc"}, "self_improvement": {"sql", "sql_then_doc"},
            "rag": {"doc", "hybrid"}, "memory": {"doc", "hybrid"}, "fairness": {"doc", "hybrid"},
            "hybrid": {"hybrid"}}


def main():
    items = [json.loads(l) for l in (Path(config.ROOT) / "eval" / "questions_dev.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    rows, ok, n, lat = [], 0, 0, []
    for it in items:
        t = time.perf_counter()
        r = route(it["question"])
        lat.append((time.perf_counter() - t) * 1000)
        exp = EXPECTED.get(it["category"])
        if it["category"] == "robustness" and it["expect"] == "unknown":
            exp = {"doc", "sql_then_doc"}
        good = None if exp is None else r.name in exp
        if good is not None:
            n += 1
            ok += good
        rows.append((it["id"], it["category"], r.name, r.reason, "—" if good is None else ("OK" if good else "ERREUR")))
    dist = Counter(r[2] for r in rows)
    out = Path(__file__).parent / "out"
    out.mkdir(exist_ok=True)
    L = ["# Routeur — banc d'essai", "",
         f"- Exactitude : **{ok}/{n}** questions notées ({ok / n:.0%})",
         f"- Latence moyenne : {sum(lat) / len(lat):.2f} ms (règles, aucun appel LLM)",
         f"- Répartition : " + ", ".join(f"{k} {v}" for k, v in dist.most_common()), "",
         "| id | catégorie | route | raison | verdict |", "|---|---|---|---|---|"]
    L += [f"| {a} | {b} | {c} | {d} | {e} |" for a, b, c, d, e in rows]
    (out / "router_report.md").write_text("\n".join(L), encoding="utf-8")
    print("\n".join(L[:5]))
    for r in rows:
        if r[4] == "ERREUR":
            print("  ERREUR", r)


if __name__ == "__main__":
    main()
