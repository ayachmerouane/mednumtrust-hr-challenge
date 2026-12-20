"""Coût LLM par 100 questions, à partir des tokens journalisés dans app.interaction_logs.

Chaque interaction enregistre latency_detail.llm = {models: {modèle: [prompt, completion]}, llm_calls, cache_hits}.
On somme les tokens réels d'une exécution (filtre --since sur created_at), puis on extrapole le cas « sans cache »
(les réponses servies par le cache LLM ne consomment rien) avec le nombre moyen de tokens par appel.

    python solution/benchmarks/cost.py --since "2026-12-20 06:34:00+00" [--url postgresql://postgres:postgres@localhost:5433/mednumtrust]

Prix Groq (USD par million de tokens, entrée / sortie) : à mettre à jour, voir PRICES ci-dessous.
Sorties : solution/benchmarks/cost.json et cost.md
"""
import argparse
import json
from collections import defaultdict
from pathlib import Path

import psycopg

HERE = Path(__file__).parent

# Prix publics Groq on-demand (USD / 1M tokens). Deux grilles : celle relevée au 1er décembre 2026 (hausse
# rapportée par pricingsaas.com) et la précédente (blog Groq / docs GroqCloud, octobre 2026). À vérifier sur groq.com/pricing.
PRICES = {
    "dec-2026": {"openai/gpt-oss-120b": (0.33, 0.71), "openai/gpt-oss-20b": (0.17, 0.36)},
    "oct-2026": {"openai/gpt-oss-120b": (0.15, 0.60), "openai/gpt-oss-20b": (0.075, 0.30)},
}
MODELS_USED = [
    ("LLM génération / NL2SQL / routeur", "openai/gpt-oss-120b, repli openai/gpt-oss-20b (Groq, API compatible OpenAI)"),
    ("Embeddings", "bge-m3 (Ollama, local, CPU) : gratuit"),
    ("Reranker NL2SQL (niveau 4)", "BAAI/bge-reranker-v2-m3 (sentence-transformers, local) : gratuit"),
    ("OCR (accord scanné)", "Tesseract 5, langue fra (local) : gratuit"),
    ("VLM (organigramme)", "qwen2.5vl:7b (Ollama, local), appelé une fois puis lu depuis le cache : gratuit"),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", required=True, help="début de l'exécution, ex. '2026-12-20 06:34:00+00'")
    ap.add_argument("--until", default="infinity")
    ap.add_argument("--url", default="postgresql://postgres:postgres@localhost:5433/mednumtrust")
    a = ap.parse_args()

    with psycopg.connect(a.url) as con:
        rows = con.execute("""SELECT latency_detail -> 'llm', latency_ms FROM app.interaction_logs
                              WHERE created_at >= %s::timestamptz AND created_at < %s::timestamptz""",
                           (a.since, a.until)).fetchall()
    n = len(rows)
    if not n:
        raise SystemExit("aucune interaction dans cette fenêtre")
    tok = defaultdict(lambda: [0, 0])
    calls = hits = 0
    for llm, _ in rows:
        llm = llm or {}
        calls += llm.get("llm_calls", 0)
        hits += llm.get("cache_hits", 0)
        for m, (p, c) in (llm.get("models") or {}).items():
            tok[m][0] += p
            tok[m][1] += c

    def cost(grid, factor=1.0):
        return sum(factor * (p * grid.get(m, (0, 0))[0] + c * grid.get(m, (0, 0))[1]) / 1e6 for m, (p, c) in tok.items())

    nocache = (calls + hits) / calls if calls else 1.0       # extrapolation : les hits du cache auraient coûté autant
    res = {"interactions": n, "llm_calls": calls, "cache_hits": hits, "tokens_by_model": dict(tok),
           "prompt_tokens": sum(p for p, _ in tok.values()), "completion_tokens": sum(c for _, c in tok.values()),
           "cost_usd_per_100": {g: {"measured": round(cost(P) * 100 / n, 4),
                                    "without_cache": round(cost(P, nocache) * 100 / n, 4)} for g, P in PRICES.items()},
           "prices": PRICES}
    (HERE / "cost.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")

    L = ["# Coût LLM par 100 questions", "",
         f"Mesuré sur {n} interactions (`app.interaction_logs`, depuis {a.since}) : {calls} appels LLM, "
         f"{hits} réponses servies par le cache LLM.", "",
         "| Modèle | Tokens entrée | Tokens sortie |", "|---|---|---|"]
    L += [f"| {m} | {p} | {c} |" for m, (p, c) in tok.items()]
    L += [f"| **total** | {res['prompt_tokens']} | {res['completion_tokens']} |", "",
          "| Grille de prix Groq | Coût / 100 questions (mesuré) | Sans cache (extrapolé) |", "|---|---|---|"]
    for g, v in res["cost_usd_per_100"].items():
        pr = ", ".join(f"{m.split('/')[-1]} {i}/{o} $" for m, (i, o) in PRICES[g].items())
        L.append(f"| {g} ({pr} par M tokens entrée/sortie) | {v['measured']:.4f} $ | {v['without_cache']:.4f} $ |")
    L += ["", "Avec l'offre gratuite de Groq (utilisée pendant le hackathon), le coût réel est 0 $, dans la limite des quotas.", "",
          "## Modèles utilisés", "", "| Rôle | Modèle |", "|---|---|"]
    L += [f"| {r} | {m} |" for r, m in MODELS_USED]
    (HERE / "cost.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L))


if __name__ == "__main__":
    main()
