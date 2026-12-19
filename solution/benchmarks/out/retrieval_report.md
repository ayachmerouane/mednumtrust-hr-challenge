# NL2SQL — recherche (Datrics phase 2)

19 questions du jury avec SQL attendu (aucune n'est un exemple d'entraînement).

| niveau | n | part |
|---|---|---|
| N_p95 | 6 | 32 % |
| doc_driven | 13 | 68 % |

| tables | rappel | précision |
|---|---|---|
| candidats (recherche documentaire) | 1.00 | 0.18 |
| sélection finale | 1.00 | 0.96 |

Ensemble de tables exact : 89 %

Reranker (5 cas de niveau 4) : pertinence de l'exemple retenu 0.65 -> 0.68 (1 changements du 1er choix)

Contrôle de cohérence : 7 exemple(s) « faux ami » écarté(s)
- SQL-001 : « Combien de demandes de congés ont été refusées en 2025 ? » (niveau N_p95, Jaccard 0.0)
- SQL-002 : « Effectif actif par département » (niveau N_p95, Jaccard 0.33)
- SQL-007 : « Combien de postes ont été pourvus en 2025 ? » (niveau N_p95, Jaccard 0.0)
- SQL-008 : « Nombre de jours d'arrêt maladie par site en 2026 » (niveau N_p95, Jaccard 0.0)
- SQL-014 : « Nombre de candidatures par étape pour le poste 3 » (niveau N_p95, Jaccard 0.0)
- HYB-001 : « Nombre de jours d'arrêt maladie par site en 2026 » (niveau N_p95, Jaccard 0.33)
- OVR-001 : « Quel est le salaire actuel moyen par grade ? » (niveau N_p95, Jaccard 0.25)

Latence recherche : p50 2150 ms, max 28997 ms (dont analyse LLM p50 1028 ms)