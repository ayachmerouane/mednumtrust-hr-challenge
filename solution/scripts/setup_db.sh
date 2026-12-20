#!/usr/bin/env bash
# Initialisation de la base (service « setup » de solution/docker-compose.yml). S'exécute une fois puis s'arrête.
#   SETUP_MODE=seed (défaut) : données RH + schémas + bases de connaissances figées (03_seed_kb.sql + 03_nl2sql_kb.sql) + sécurité.
#                              Rapide, sans LLM, exactement la base testée par l'équipe.
#   SETUP_MODE=full          : reconstruit tout depuis les documents (ingestion, chunking, embeddings,
#                              entraînement NL2SQL). Long, et appelle le LLM (LLM_API_KEY) pour train_kb.
#   SETUP_FORCE=1            : refait l'initialisation même si la base est déjà prête.
set -euo pipefail
cd /app
ADMIN="${ADMIN_DATABASE_URL:-postgresql://postgres:postgres@db:5432/mednumtrust}"
MODE="${SETUP_MODE:-seed}"
psqlf() { psql "$ADMIN" -v ON_ERROR_STOP=1 -q -f "$1"; }
# dumps pg_dump récents : lignes \restrict / \unrestrict inconnues des psql plus anciens -> retirées au chargement
psql_dump() { sed -e '/^\\restrict /d' -e '/^\\unrestrict /d' "$1" | psql "$ADMIN" -v ON_ERROR_STOP=1 -q; }

ready=$(psql "$ADMIN" -tAc "SELECT CASE WHEN to_regclass('kb.chunks') IS NULL OR to_regclass('nl2sql.examples') IS NULL THEN 'f'
                                       WHEN EXISTS (SELECT 1 FROM kb.chunks) AND EXISTS (SELECT 1 FROM nl2sql.examples) THEN 't' ELSE 'f' END" || echo f)
if [ "$ready" = "t" ] && [ "${SETUP_FORCE:-0}" != "1" ]; then
  echo "[setup] base déjà initialisée : rien à faire (SETUP_FORCE=1 pour tout refaire)"
  exit 0
fi

echo "[setup] 1/4 données RH (schema.sql + CSV)"
python scripts/load_postgres.py --url "$ADMIN"

echo "[setup] 2/4 schémas kb / nl2sql / app"
psqlf solution/sql/01_schemas.sql

if [ "$MODE" = "full" ]; then
  echo "[setup] 3/4 reconstruction complète (ingestion, chunking, embeddings, NL2SQL)"
  psqlf solution/sql/02_security.sql                 # rôles nécessaires à train_kb (chatbot_app)
  for s in headers fixed; do
    python solution/ingestion/html_ingest.py --strategy "$s"
    python solution/ingestion/pdf_ingest.py --strategy "$s"   # organigramme lu depuis le cache VLM commité
  done
  python solution/ingestion/semantic_chunk.py
  python solution/ingestion/load_kb.py --url "$ADMIN" --test ""
  python -m solution.nl2sql.train_kb
else
  echo "[setup] 3/4 bases de connaissances figées (03_seed_kb.sql : documents, 03_nl2sql_kb.sql : NL2SQL)"
  for f in solution/sql/03_seed_kb.sql solution/sql/03_nl2sql_kb.sql; do
    if [ ! -s "$f" ]; then
      echo "[setup] ERREUR : $f absent (le générer avec pg_dump, voir l'en-tête de solution/docker-compose.yml) ou lancer SETUP_MODE=full" >&2
      exit 1
    fi
  done
  # tables vides et propres (relance avec SETUP_FORCE=1 comprise)
  psql "$ADMIN" -v ON_ERROR_STOP=1 -q -c "DROP SCHEMA IF EXISTS kb CASCADE; DROP SCHEMA IF EXISTS nl2sql CASCADE;"
  psqlf solution/sql/01_schemas.sql
  # kb : dump complet (tables + vue searchable_chunks + index HNSW + données)
  psql "$ADMIN" -v ON_ERROR_STOP=1 -q -c "DROP SCHEMA kb CASCADE;"
  psql_dump solution/sql/03_seed_kb.sql
  # nl2sql : données seules, dans les tables créées par 01_schemas.sql
  psql_dump solution/sql/03_nl2sql_kb.sql
fi

echo "[setup] 4/4 sécurité (rôles chatbot_ro / chatbot_app, vues secure.*, droits)"
psqlf solution/sql/02_security.sql

psql "$ADMIN" -tAc "SELECT '[setup] terminé : ' || (SELECT count(*) FROM kb.chunks) || ' chunks, '
                    || (SELECT count(*) FROM nl2sql.examples) || ' exemples NL2SQL, '
                    || (SELECT count(*) FROM public.employees) || ' salariés'"
