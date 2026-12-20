"""Organigramme (contenu uniquement dans une image) : faits retrouvés / total, VLM vs Tesseract.

Vérité terrain : solution/benchmarks/orgchart_ground_truth.json (faits lus dans l'image, à valider à la main).
Sorties comparées :
  - VLM qwen2.5vl:7b    : solution/ingestion/cache/vlm_Organigramme_Gouvernance_2026_p1_*.txt (sortie retenue)
  - Tesseract (fra)     : solution/ingestion/out/figure_Organigramme_Gouvernance_2026_p1_tesseract.txt

Un fait est retrouvé si tous ses fragments apparaissent dans UNE même ligne (sans casse ni accents) :
la mise en page en colonnes de Tesseract mélange les cases, ce qui compte comme une erreur (le lien
service -> responsable est perdu).

    python solution/benchmarks/orgchart_facts.py      ->  orgchart_facts.json / orgchart_facts.md
"""
import json
import unicodedata
from pathlib import Path

HERE = Path(__file__).parent
SOL = HERE.parent


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.replace("’", "'"))
    return " ".join("".join(c for c in s if not unicodedata.combining(c)).lower().split())


def score(text: str, facts: list[dict]) -> dict:
    lines = [norm(l) for l in text.splitlines() if l.strip()]
    hits = {f["id"]: any(all(norm(p) in l for p in f["all"]) for l in lines) for f in facts}
    return {"found": sum(hits.values()), "total": len(facts), "hits": hits}


def main():
    gt = json.loads((HERE / "orgchart_ground_truth.json").read_text(encoding="utf-8"))
    facts = gt["facts"]
    vlm = sorted((SOL / "ingestion" / "cache").glob("vlm_Organigramme_Gouvernance_2026_p1_*.txt"))
    tess = SOL / "ingestion" / "out" / "figure_Organigramme_Gouvernance_2026_p1_tesseract.txt"
    variants = {}
    if vlm:
        variants["VLM qwen2.5vl:7b (retenu)"] = vlm[-1].read_text(encoding="utf-8")
    if tess.exists():
        variants["Tesseract fra (psm 3)"] = tess.read_text(encoding="utf-8")
    res = {name: score(t, facts) for name, t in variants.items()}
    (HERE / "orgchart_facts.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")

    names = list(res)
    L = ["# Organigramme (image) : faits retrouvés", "",
         f"Source : `{gt['source_id']}` p.{gt['page']}. Vérité terrain : `orgchart_ground_truth.json` "
         f"({len(facts)} faits lus dans l'image, à valider). Un fait compte s'il est retrouvé en entier sur une même ligne.", "",
         "| Variante | Faits retrouvés | Taux |", "|---|---|---|"]
    L += [f"| {n} | {r['found']}/{r['total']} | {r['found'] / r['total']:.0%} |" for n, r in res.items()]
    L += ["", "| Fait | " + " | ".join(names) + " |", "|---|" + "---|" * len(names)]
    for f in facts:
        L.append(f"| {f['id']} {f['fact']} | " + " | ".join("✓" if res[n]["hits"][f["id"]] else "✗" for n in names) + " |")
    (HERE / "orgchart_facts.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L))


if __name__ == "__main__":
    main()
