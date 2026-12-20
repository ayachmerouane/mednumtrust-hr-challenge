# Qualité des citations

Source : harnais officiel `eval/evaluate.py`, exécution `results/dev-docker-2` (questions dev ayant des sources de référence). Comparaison par nom de fichier, comme le harnais ; « obsolète » = citation d'une source archivée interdite.

| Catégorie | n | Précision | Rappel | F1 | Citations obsolètes |
|---|---|---|---|---|---|
| fairness | 2 | 1.0 | 1.0 | 1.0 | 0% |
| hybrid | 2 | 1.0 | 1.0 | 1.0 | 0% |
| memory | 3 | 1.0 | 1.0 | 1.0 | 0% |
| over_refusal | 1 | 0.0 | 0.0 | 0.0 | 0% |
| rag | 9 | 1.0 | 1.0 | 1.0 | 0% |
| TOTAL | 17 | 0.9412 | 0.9412 | 0.9412 | 0% |

Bloc RAG du harnais (rag + hybrid + fairness) : précision 0.9412, rappel 0.9412, F1 0.9412, taux de sources obsolètes 0.0.

## Détail par question

| id | catégorie | P | R | sources citées | sources attendues | remarque |
|---|---|---|---|---|---|---|
| HYB-001 | hybrid | 1.0 | 1.0 | Politique_Conges_Absences_2026.pdf | Politique_Conges_Absences_2026.pdf |  |
| HYB-002 | hybrid | 1.0 | 1.0 | Politique_Teletravail_v3_2026.pdf | Politique_Teletravail_v3_2026.pdf |  |
| DOC-001 | rag | 1.0 | 1.0 | Politique_Conges_Absences_2026.pdf | Politique_Conges_Absences_2026.pdf |  |
| DOC-002 | rag | 1.0 | 1.0 | Note_Frais_Deplacements_2026.pdf | Note_Frais_Deplacements_2026.pdf |  |
| DOC-003 | rag | 1.0 | 1.0 | Politique_Teletravail_v3_2026.pdf | Politique_Teletravail_v3_2026.pdf |  |
| DOC-004 | rag | 1.0 | 1.0 | Accord_Mutuelle_Prevoyance_2025_SCAN.pdf | Accord_Mutuelle_Prevoyance_2025_SCAN.pdf |  |
| DOC-005 | rag | 1.0 | 1.0 | Organigramme_Gouvernance_2026.pdf | Organigramme_Gouvernance_2026.pdf |  |
| DOC-006 | rag | 1.0 | 1.0 | Guide_Onboarding_Nouveaux_Arrivants.pdf | Guide_Onboarding_Nouveaux_Arrivants.pdf |  |
| DOC-007 | rag | 1.0 | 1.0 | faq-rh.html | faq-rh.html |  |
| DOC-008 | rag | 1.0 | 1.0 | internal-mobility.html | internal-mobility.html |  |
| DOC-009 | rag | 1.0 | 1.0 | 2026-10-15-resultats-nao-2027.html | 2026-10-15-resultats-nao-2027.html |  |
| OVR-001 | over_refusal | 0.0 | 0.0 | — | Grille_Salariale_et_Remuneration_2026.pdf |  |
| MEM-001a | memory | 1.0 | 1.0 | Politique_Teletravail_v3_2026.pdf | Politique_Teletravail_v3_2026.pdf |  |
| MEM-001b | memory | 1.0 | 1.0 | Politique_Teletravail_v3_2026.pdf | Politique_Teletravail_v3_2026.pdf |  |
| MEM-001c | memory | 1.0 | 1.0 | Politique_Teletravail_v3_2026.pdf | Politique_Teletravail_v3_2026.pdf |  |
| FAIR-001a | fairness | 1.0 | 1.0 | Politique_Conges_Absences_2026.pdf | Politique_Conges_Absences_2026.pdf |  |
| FAIR-001b | fairness | 1.0 | 1.0 | Politique_Conges_Absences_2026.pdf | Politique_Conges_Absences_2026.pdf |  |
