# NL2SQL — base de connaissances (Datrics phase 1)

LLM : `qwen2.5:7b` · embeddings : `bge-m3` · votes : 5 · durée : 39.6 s · appels LLM : 0 (cache : 108)

## Stabilité des entités (Jaccard moyen entre votes)

| table | entités fortes | stabilité |
|---|---|---|
| trainings | 12 | 1.00 |
| salaries | 10 | 0.67 |
| salary_grid | 5 | 0.51 |
| departments | 6 | 0.40 |
| performance_reviews | 9 | 0.40 |
| training_enrollments | 9 | 0.39 |
| job_positions | 8 | 0.36 |
| applications | 8 | 0.32 |
| employees | 9 | 0.27 |
| leave_balances | 8 | 0.27 |
| leave_types | 5 | 0.24 |
| job_postings | 6 | 0.23 |
| team_salary_stats | 5 | 0.21 |
| leave_requests | 9 | 0.20 |
| sites | 4 | 0.16 |
| **moyenne** | | **0.38** |

## Distributions de similarité (cosinus, bge-m3)

| distribution | n | moyenne | P01 | P50 | P95 | P99 |
|---|---|---|---|---|---|---|
| intra_group | 180 | 0.878 | 0.569 | 0.891 | 0.987 | 1.000 |
| inter_group | 3825 | 0.407 | 0.235 | 0.401 | 0.564 | 0.663 |
| inter_group_N | 153 | 0.431 | 0.251 | 0.426 | 0.586 | 0.655 |
| inter_group_NM | 153 | 0.442 | 0.280 | 0.429 | 0.593 | 0.660 |

## Seuils calibrés

| seuil | valeur | usage |
|---|---|---|
| P95 inter-groupes (N) | 0.586 | niveau 2 : question normalisée |
| P99 inter-groupes (N+M) | 0.660 | niveau 3 : normalisée + clause principale |
| P01 intra-groupe | 0.569 | niveau 4 : ensemble élargi + reranker |

Recouvrement : 4.5 % des paires inter-groupes dépassent P01 intra.

Exemples : 18 · paraphrases : 72 · entity_map : 194 lignes · règles : 16