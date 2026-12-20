# Coût LLM par 100 questions

Mesuré sur 43 interactions (`app.interaction_logs`, depuis 2026-12-20 06:34:00+00) : 57 appels LLM, 1 réponses servies par le cache LLM.

| Modèle | Tokens entrée | Tokens sortie |
|---|---|---|
| openai/gpt-oss-20b | 9602 | 2726 |
| openai/gpt-oss-120b | 40922 | 3622 |
| **total** | 50524 | 6348 |

| Grille de prix Groq | Coût / 100 questions (mesuré) | Sans cache (extrapolé) |
|---|---|---|
| dec-2026 (gpt-oss-120b 0.33/0.71 $, gpt-oss-20b 0.17/0.36 $ par M tokens entrée/sortie) | 0.0435 $ | 0.0442 $ |
| oct-2026 (gpt-oss-120b 0.15/0.6 $, gpt-oss-20b 0.075/0.3 $ par M tokens entrée/sortie) | 0.0229 $ | 0.0233 $ |

Avec l'offre gratuite de Groq (utilisée pendant le hackathon), le coût réel est 0 $, dans la limite des quotas.

## Modèles utilisés

| Rôle | Modèle |
|---|---|
| LLM génération / NL2SQL / routeur | openai/gpt-oss-120b, repli openai/gpt-oss-20b (Groq, API compatible OpenAI) |
| Embeddings | bge-m3 (Ollama, local, CPU) : gratuit |
| Reranker NL2SQL (niveau 4) | BAAI/bge-reranker-v2-m3 (sentence-transformers, local) : gratuit |
| OCR (accord scanné) | Tesseract 5, langue fra (local) : gratuit |
| VLM (organigramme) | qwen2.5vl:7b (Ollama, local), appelé une fois puis lu depuis le cache : gratuit |
