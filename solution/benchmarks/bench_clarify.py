"""Banc d'essai de la clarification (section 11 / robustesse du rapport).

    python -m solution.benchmarks.bench_clarify

25 questions : 10 ambiguës (le bot DOIT demander une précision) et 15 claires (il ne doit PAS).
Mesures : taux de clarification correcte (rappel), taux de clarification injustifiée, latence.
"""
import json
import time

from solution.api import clarify, config

AMBIGUOUS = [
    ("Combien gagne l'équipe ?", "hr_admin", False, "fr"),
    ("Quel est le salaire de l'équipe ?", "hr_admin", False, "fr"),
    ("How much does the team earn?", "hr_admin", False, "en"),
    ("Et son salaire ?", "hr_admin", False, "fr"),
    ("Quel est son solde de congés ?", "manager", False, "fr"),
    ("Qui sont les meilleurs salariés ?", "hr_admin", False, "fr"),
    ("Show me the top performers.", "manager", False, "en"),
    ("Combien gagne le service ?", "hr_admin", False, "fr"),
    ("Quel est l'effectif de l'équipe ?", "hr_admin", False, "fr"),
    ("Combien de jours de congés reste-t-il à l'équipe ?", "hr_admin", False, "fr"),
]
CLEAR = [
    ("Combien de salariés actifs compte l'entreprise ?", "hr_admin", False, "fr"),
    ("Quel est l'effectif actif par site ?", "hr_admin", False, "fr"),
    ("Combien gagne Yasmine Dubois ?", "hr_admin", False, "fr"),
    ("Quel est le salaire moyen de mon équipe ?", "manager", False, "fr"),
    ("Qui est dans mon équipe ?", "manager", False, "fr"),
    ("Quel est mon salaire actuel ?", "employee", False, "fr"),
    ("Quels sont les 3 départements avec le plus de jours d'arrêt maladie en 2025 ?", "hr_admin", False, "fr"),
    ("Quelle est la masse salariale du département Data ?", "hr_admin", False, "fr"),
    ("Combien gagne l'équipe data en moyenne ?", "hr_admin", False, "fr"),
    ("Quels salariés ont la meilleure note d'évaluation en 2024 ?", "hr_admin", False, "fr"),
    ("Qui est mon manager ?", "employee", False, "fr"),
    ("How many active employees work fully remote?", "hr_admin", False, "en"),
    ("Quel est le salaire de base moyen actuel des cadres ?", "hr_admin", False, "fr"),
    ("Combien de postes sont actuellement ouverts, par département ?", "hr_admin", False, "fr"),
    ("Et son salaire ?", "hr_admin", True, "fr"),        # avec historique : la réécriture a déjà résolu « son »
]


def main():
    rows, t0 = [], time.perf_counter()
    for expected, items in (("clarify", AMBIGUOUS), ("answer", CLEAR)):
        for q, role, hist, lang in items:
            out = clarify.check(q, role, hist, lang)
            got = "clarify" if out else "answer"
            rows.append({"question": q, "role": role, "history": hist, "expected": expected, "got": got,
                         "message": out})
            print(f"{'OK ' if got == expected else 'NON'} attendu={expected:<8} {q!r:<75} {out or ''}")
    ms = (time.perf_counter() - t0) * 1000 / len(rows)
    amb = [r for r in rows if r["expected"] == "clarify"]
    clr = [r for r in rows if r["expected"] == "answer"]
    recall = sum(r["got"] == "clarify" for r in amb) / len(amb)
    false_rate = sum(r["got"] == "clarify" for r in clr) / len(clr)
    L = ["# Clarification", "", "| mesure | valeur |", "|---|---|",
         f"| questions ambiguës détectées (rappel) | {recall * 100:.0f} % ({len(amb)} questions) |",
         f"| clarifications injustifiées | {false_rate * 100:.0f} % ({len(clr)} questions claires) |",
         f"| latence moyenne | {ms:.1f} ms (règles, sans LLM) |"]
    out = config.ROOT / "solution" / "benchmarks" / "out"
    out.mkdir(parents=True, exist_ok=True)
    (out / "clarify_report.md").write_text("\n".join(L), encoding="utf-8")
    (out / "clarify_report.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
    print("\n" + "\n".join(L))


if __name__ == "__main__":
    main()
