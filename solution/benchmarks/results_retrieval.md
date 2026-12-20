# Benchmark de recherche documentaire (30 questions, embeddings bge-m3)

| Stratégie | Mode | recall@1 | recall@3 | recall@5 | recall@10 | mrr | ndcg@10 | doc_recall@5 | latence_ms |
|---|---|---|---|---|---|---|---|---|---|
| A_fixed | dense | 0.9 | 1.0 | 1.0 | 1.0 | 0.939 | 0.948 | 1.0 | 453.3 |
| A_fixed | bm25 | 0.733 | 0.867 | 0.9 | 0.933 | 0.801 | 0.835 | 0.933 | 0.3 |
| A_fixed | hybride | 0.9 | 0.933 | 0.933 | 1.0 | 0.925 | 0.937 | 0.967 | 453.6 |
| B_structure | dense | 0.967 | 1.0 | 1.0 | 1.0 | 0.983 | 0.988 | 1.0 | 453.3 |
| B_structure | bm25 | 0.7 | 0.733 | 0.833 | 0.933 | 0.751 | 0.793 | 0.933 | 0.2 |
| B_structure | hybride | 0.867 | 0.967 | 0.967 | 0.967 | 0.917 | 0.93 | 0.967 | 453.5 |
| C_semantic | dense | 0.9 | 1.0 | 1.0 | 1.0 | 0.944 | 0.959 | 1.0 | 453.2 |
| C_semantic | bm25 | 0.7 | 0.833 | 0.867 | 0.9 | 0.757 | 0.791 | 0.9 | 0.1 |
| C_semantic | hybride | 0.8 | 0.9 | 0.9 | 0.967 | 0.858 | 0.883 | 0.933 | 453.3 |

**Meilleure configuration (MRR puis recall@5) : B_structure / dense** (MRR 0.983, recall@5 1.0)

Questions par stratégie et par chunks : voir results_retrieval.json. Latence dense = embedding de la question (453 ms en moyenne) + recherche.

## Échecs (bon chunk absent du top 5)

- **A_fixed / hybride** : R10, R12
- **B_structure / hybride** : R10
- **C_semantic / hybride** : R08, R10, R11
