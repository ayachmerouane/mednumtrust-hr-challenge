# Recherche documentaire en direct — dense vs hybride vs hybride + reranker

30 questions (benchmarks/retrieval_qa.jsonl), découpage B_structure, passages publiés uniquement.
Reranker : BAAI/bge-reranker-v2-m3 sur les 10 premiers passages, sur CPU.

| mode | recall@1 | recall@5 | MRR | nDCG@10 | doc hit@5 | latence p50 | latence p95 |
|---|---|---|---|---|---|---|---|
| dense | 0.967 | 1.000 | 0.983 | 0.988 | 1.000 | 692 ms | 1001 ms |
| hybride | 0.933 | 1.000 | 0.951 | 0.963 | 1.000 | 48 ms | 85 ms |
| hybride+reranker | 0.967 | 1.000 | 0.983 | 0.988 | 1.000 | 19776 ms | 40992 ms |