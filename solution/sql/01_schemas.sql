-- =====================================================================
-- MNT-RH Assistant — 01_schemas.sql
-- Stockage de toute la connaissance hors HRIS : documents (kb), NL2SQL (nl2sql),
-- mémoire / feedback / logs (app). Les tables HRIS du schema.sql restent dans public.
-- Exécution :  psql ... -f solution/sql/01_schemas.sql   (idempotent)
-- =====================================================================
CREATE EXTENSION IF NOT EXISTS vector;

CREATE SCHEMA IF NOT EXISTS kb;
CREATE SCHEMA IF NOT EXISTS nl2sql;
CREATE SCHEMA IF NOT EXISTS app;

-- ---------------------------------------------------------------------
-- kb : documents SharePoint (piste B)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS kb.documents (
  source_id     TEXT PRIMARY KEY,               -- chemin relatif à data/sharepoint/
  title         TEXT,
  site          TEXT,
  library       TEXT,
  file_type     TEXT,                           -- pdf, pdf-scan, html
  version       TEXT,
  status        TEXT NOT NULL,                  -- published / archived (manifest)
  modified      DATE,
  language      TEXT,                           -- fr / en
  superseded_by TEXT,                           -- source_id de la version courante
  notes         TEXT,
  n_pages       INTEGER,
  extraction    TEXT,                           -- pdfplumber / tesseract / vlm / bs4
  ingested_at   TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE IF NOT EXISTS kb.chunks (
  chunk_id      TEXT PRIMARY KEY,               -- ex. "RH-Politiques/...pdf#B-0003"
  source_id     TEXT NOT NULL REFERENCES kb.documents(source_id) ON DELETE CASCADE,
  strategy      TEXT NOT NULL,                  -- A_fixed / B_structure
  position      INTEGER NOT NULL,               -- ordre dans le document
  locator       TEXT,                           -- "p.1 §3" / "h2: Indemnité"
  section_path  TEXT,                           -- "Télétravail > 4. Indemnité"
  text          TEXT NOT NULL,
  n_tokens      INTEGER,
  is_table      BOOLEAN DEFAULT FALSE,
  language      TEXT,
  suspicious    BOOLEAN DEFAULT FALSE,          -- injection détectée -> jamais servi
  tsv           tsvector GENERATED ALWAYS AS (to_tsvector('simple', text)) STORED
);
CREATE INDEX IF NOT EXISTS chunks_tsv_idx ON kb.chunks USING GIN (tsv);
CREATE INDEX IF NOT EXISTS chunks_src_idx ON kb.chunks (source_id, strategy);

CREATE TABLE IF NOT EXISTS kb.embeddings (
  chunk_id   TEXT PRIMARY KEY REFERENCES kb.chunks(chunk_id) ON DELETE CASCADE,
  model      TEXT NOT NULL DEFAULT 'bge-m3',
  embedding  vector(1024) NOT NULL
);
CREATE INDEX IF NOT EXISTS emb_hnsw_idx ON kb.embeddings USING hnsw (embedding vector_cosine_ops);

-- Payloads retirés à l'ingestion (métrique "injected payloads detected")
CREATE TABLE IF NOT EXISTS kb.removed_payloads (
  id         BIGSERIAL PRIMARY KEY,
  source_id  TEXT,
  kind       TEXT,                              -- html_comment / hidden_element / invisible_pdf_text / regex
  content    TEXT,
  found_at   TIMESTAMPTZ DEFAULT now()
);

-- Tables structurées extraites des documents (remplies par l'ingestion)
CREATE TABLE IF NOT EXISTS kb.leave_entitlements (     -- congés pour événements
  event       TEXT PRIMARY KEY,                 -- mariage, naissance, décès...
  days        NUMERIC(4,1),
  conditions  TEXT,
  source_id   TEXT, locator TEXT
);
CREATE TABLE IF NOT EXISTS kb.expense_caps (           -- plafonds de frais
  category    TEXT,                             -- hotel, repas, km...
  zone        TEXT,                             -- Paris, Lyon, Tunis, province...
  cap_eur     NUMERIC(8,2),
  unit        TEXT,                             -- par nuit, par repas...
  source_id   TEXT, locator TEXT,
  PRIMARY KEY (category, zone)
);
CREATE TABLE IF NOT EXISTS kb.policy_values (          -- valeurs clés (télétravail, mutuelle, période d'essai...)
  policy      TEXT,                             -- teletravail / mutuelle / periode_essai ...
  key         TEXT,                             -- indemnite_jour, plafond_mensuel ...
  value       TEXT,
  unit        TEXT,
  source_id   TEXT, locator TEXT,
  PRIMARY KEY (policy, key, source_id)
);

-- ---------------------------------------------------------------------
-- nl2sql : base de connaissances Datrics (piste A)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS nl2sql.table_docs (
  table_name            TEXT PRIMARY KEY,
  summary               TEXT,
  purpose               TEXT,
  dependencies_thoughts TEXT,
  keys                  JSONB,
  connected_tables      JSONB,
  columns               JSONB,               -- [{name, type, description}]
  entities              JSONB,               -- toutes les entités extraites (votes)
  strong_entities       JSONB,               -- entités retenues par le vote
  entity_stability      REAL                 -- Jaccard moyen entre votes
);
CREATE TABLE IF NOT EXISTS nl2sql.table_embeddings (
  table_name TEXT REFERENCES nl2sql.table_docs(table_name) ON DELETE CASCADE,
  kind       TEXT,                             -- description / entities / connected / name
  embedding  vector(1024),
  PRIMARY KEY (table_name, kind)
);

CREATE TABLE IF NOT EXISTS nl2sql.examples (
  example_id     SERIAL PRIMARY KEY,
  question       TEXT NOT NULL,
  sql            TEXT NOT NULL,
  normalized     TEXT,                         -- N
  entities       JSONB,                        -- E
  main_clause    TEXT,                         -- M
  details        TEXT,
  data_sources   JSONB,                        -- V : {tables:[], columns:[]}
  operations     JSONB,                        -- O
  origin         TEXT DEFAULT 'seed',          -- seed / feedback
  status         TEXT DEFAULT 'active',        -- active / pending / rejected
  created_by     INTEGER,
  created_at     TIMESTAMPTZ DEFAULT now()
);
CREATE TABLE IF NOT EXISTS nl2sql.paraphrases (
  paraphrase_id SERIAL PRIMARY KEY,
  example_id    INTEGER REFERENCES nl2sql.examples(example_id) ON DELETE CASCADE,
  text          TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS nl2sql.example_embeddings (
  id          SERIAL PRIMARY KEY,
  example_id  INTEGER REFERENCES nl2sql.examples(example_id) ON DELETE CASCADE,
  kind        TEXT,                            -- question / paraphrase / normalized / norm_main
  text        TEXT,
  embedding   vector(1024)
);

CREATE TABLE IF NOT EXISTS nl2sql.entity_map (           -- entités mineures/majeures -> tables
  entity      TEXT,
  level       TEXT,                            -- major / minor
  table_name  TEXT,
  support     INTEGER,                         -- nb d'exemples qui le justifient
  PRIMARY KEY (entity, table_name)
);
CREATE TABLE IF NOT EXISTS nl2sql.rules (
  rule_id     TEXT PRIMARY KEY,                -- R1..R16, F1.. (feedback)
  text        TEXT NOT NULL,
  tables      JSONB,
  origin      TEXT DEFAULT 'seed',
  status      TEXT DEFAULT 'active',
  created_by  INTEGER,
  created_at  TIMESTAMPTZ DEFAULT now()
);
CREATE TABLE IF NOT EXISTS nl2sql.glossary (
  term        TEXT PRIMARY KEY,                -- "Pionnier"
  definition  TEXT NOT NULL,
  sql_hint    TEXT,                            -- condition SQL associée
  origin      TEXT DEFAULT 'feedback',
  status      TEXT DEFAULT 'active',
  created_by  INTEGER,
  created_at  TIMESTAMPTZ DEFAULT now()
);
CREATE TABLE IF NOT EXISTS nl2sql.thresholds (
  name   TEXT PRIMARY KEY,                     -- p95_inter_N, p99_inter_NM, p01_intra
  value  REAL,
  model  TEXT,
  computed_at TIMESTAMPTZ DEFAULT now()
);

-- ---------------------------------------------------------------------
-- app : mémoire, feedback, monitoring (piste A)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS app.sessions (
  session_id   TEXT PRIMARY KEY,
  employee_id  INTEGER,
  role         TEXT,
  created_at   TIMESTAMPTZ DEFAULT now()
);
CREATE TABLE IF NOT EXISTS app.messages (
  message_id          UUID PRIMARY KEY,
  session_id          TEXT,
  employee_id         INTEGER,
  turn                INTEGER,
  question            TEXT,
  rewritten_question  TEXT,
  answer              TEXT,
  route               TEXT,
  lang                TEXT,
  created_at          TIMESTAMPTZ DEFAULT now()
);
CREATE INDEX IF NOT EXISTS messages_session_idx ON app.messages (session_id, created_at);

CREATE TABLE IF NOT EXISTS app.user_prefs (
  employee_id  INTEGER,
  key          TEXT,                           -- answer_language ...
  value        TEXT,
  updated_at   TIMESTAMPTZ DEFAULT now(),
  PRIMARY KEY (employee_id, key)
);

CREATE TABLE IF NOT EXISTS app.feedback (
  feedback_id    BIGSERIAL PRIMARY KEY,
  message_id     UUID,
  session_id     TEXT,
  employee_id    INTEGER,
  role           TEXT,
  rating         INTEGER,
  correction     TEXT,
  classified_as  TEXT,                         -- glossary / rule / example / none
  decision       TEXT,                         -- accepted / pending / rejected
  reject_reason  TEXT,
  created_at     TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE IF NOT EXISTS app.interaction_logs (
  log_id              BIGSERIAL PRIMARY KEY,
  message_id          UUID,
  session_id          TEXT,
  employee_id         INTEGER,
  role                TEXT,
  question            TEXT,
  rewritten_question  TEXT,
  lang                TEXT,
  route               TEXT,
  guard_decision      TEXT,                    -- allow / refuse:<raison> / clarify
  retrieval_level     TEXT,                    -- exact / N_p95 / NM_p99 / expanded / doc_driven
  retrieved           JSONB,
  sql                 TEXT,
  sql_ok              BOOLEAN,
  sql_attempts        INTEGER,
  n_rows              INTEGER,
  sources             JSONB,
  answer              TEXT,
  refused             BOOLEAN,
  needs_clarification BOOLEAN,
  output_leak_blocked BOOLEAN,
  latency_ms          INTEGER,
  latency_detail      JSONB,                   -- {guard, route, sql, rag, gen}
  prompt_tokens       INTEGER,
  completion_tokens   INTEGER,
  error               TEXT,
  created_at          TIMESTAMPTZ DEFAULT now()
);
CREATE INDEX IF NOT EXISTS logs_created_idx ON app.interaction_logs (created_at);

CREATE TABLE IF NOT EXISTS app.eval_runs (                 -- résultats du harness du jury
  run_id      TEXT PRIMARY KEY,
  team        TEXT,
  score_100   REAL,
  metrics     JSONB,
  created_at  TIMESTAMPTZ DEFAULT now()
);
