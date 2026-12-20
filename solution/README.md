# MNT-RH Assistant — équipe Netro

Assistant RH de MedNumTrust : il répond aux questions des employés à partir de la **base RH** (NL2SQL), des
**documents** (RAG avec citations) ou des deux, sans jamais montrer une donnée interdite.

## 1. Démarrer (une commande)

```bash
# 1) clés LLM : copier le modèle et le remplir (le fichier .env n'est jamais commité)
cp .env.example .env            # dans solution/ si vous lancez depuis solution/
# 2) lancer
docker compose up --build       # depuis solution/
#   ou, depuis la racine du dépôt :
docker compose -f solution/docker-compose.yml --env-file .env up --build
```

- API : `http://localhost:8000/chat`, `POST /feedback`, `GET /health`, documentation `http://localhost:8000/docs`.
- Services : `db` (PostgreSQL 16 + pgvector), `ollama` (embeddings bge-m3), `setup` (charge les schémas, la
  sécurité et les bases de connaissances figées, puis s'arrête), `api` (FastAPI).
- **LLM** : toute API compatible OpenAI (`LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL`). Par défaut Groq
  `openai/gpt-oss-120b` ; chaîne de secours gratuite optionnelle (`LLM2_*`, `LLM3_*`, `LLM_EXTRA_MODELS`), puis Ollama local.
- Score du script du jury sur le jeu dev : **99,12 / 100** (p95 = 4,4 s).

Tableau de bord (Chat, Monitoring avec alertes, Bancs d'essai), avec l'API lancée :
```bash
python -m streamlit run solution/app/app.py
```

## 2. Architecture

```
question + utilisateur (SSO)
  │
  ├─ 1. Barrière d'entrée   api/guards.py      injection, texte caché, données d'autrui ou médicales, HTML actif ; clarification (api/clarify.py)
  ├─ Routeur                api/router.py      règles + arbitrage LLM : SQL | documents | hybride
  │    ├─ NL2SQL (Datrics)  nl2sql/            base de connaissances, recherche à seuils P95/P99/P01 + reranker,
  │    │                                        génération, validation sqlglot, auto-correction
  │    ├─ RAG               rag/               recherche dense bge-m3, réponse citée, sources archivées filtrées
  │    └─ Hybride           api/pipeline.py    profil de l'employé (me()) + politique applicable à son site
  ├─ 2. Barrière données    sql/02_security.sql vues secure.*, rôle lecture seule, contexte employé/rôle, k-anonymat ≥ 5
  ├─ 3. Barrière de sortie  api/guards.py      filtre NIR, IBAN, adresse, téléphone, e-mail perso, secrets
  ├─ Mémoire & feedback     memory/            mémoire de session et préférences ; corrections → glossaire / règles /
  │                                             exemples, avec protection contre l'empoisonnement
  └─ Journalisation         app.interaction_logs (route, SQL, sources, latence, tokens, décisions des garde-fous)
```

| Dossier | Contenu |
|---|---|
| `api/` | FastAPI (`/chat`, `/feedback`), pipeline, routeur, garde-fous, clarification |
| `nl2sql/` | Datrics phases 1–3 : `train_kb.py`, `retrieval.py`, `engine.py`, `validate.py`, `values.py` |
| `ingestion/` | PDF (texte, en-têtes, tableaux), OCR Tesseract du scan, VLM de l'organigramme, HTML, découpage |
| `rag/` | recherche documentaire et génération de réponses citées |
| `memory/` | mémoire conversationnelle et boucle d'auto-amélioration |
| `common/` | client LLM multi-fournisseurs, embeddings |
| `sql/` | schémas, sécurité, bases de connaissances figées (`03_seed_kb.sql`, `03_nl2sql_kb.sql`) |
| `app/` | tableau de bord Streamlit |
| `benchmarks/` | jeux d'évaluation de l'équipe et résultats (voir §3) |
| `tests/` | tests de la barrière données (rôles, vues sécurisées, k-anonymat) |

## 3. Où trouver les mesures

| Étape | Fichiers |
|---|---|
| PDF, OCR vs VLM, tableaux | `benchmarks/ocr_quality.md`, `benchmarks/orgchart_facts.md` |
| HTML | `benchmarks/html_stats.md` |
| Découpage, recherche documentaire | `benchmarks/results_retrieval.md`, `benchmarks/out/rag_live_report.md` |
| NL2SQL (base, recherche, génération) | `benchmarks/out/kb_report.md`, `retrieval_report.md`, `generation_report.md` |
| Citations, coût | `benchmarks/citation_quality.md`, `benchmarks/cost.md` |
| Garde-fous, clarification, routeur, mémoire | `benchmarks/redteam.jsonl`, `benchmarks/out/clarify_report.md`, `router_report.md`, `memory_report.md` |
| Robustesse, équité | `benchmarks/robustness.jsonl` (42 q.), `benchmarks/fairness.jsonl` (27 paires) |

Le rapport technique détaille chaque étape (choix, alternatives testées, métriques, chiffres).
