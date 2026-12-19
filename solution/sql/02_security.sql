-- =====================================================================
-- MNT-RH Assistant — 02_security.sql
-- Contrôle d'accès DANS la base (pas seulement dans le prompt).
--
--  * chatbot_ro  : rôle utilisé pour exécuter le SQL généré par le LLM.
--                  Lecture seule, AUCUN droit sur public.* -> ne voit que les vues secure.*
--  * chatbot_app : rôle de l'application (écrit dans kb / nl2sql / app, lit secure.*).
--
-- Chaque requête de l'API s'exécute ainsi (rôle chatbot_ro) :
--   BEGIN;
--   SET LOCAL app.employee_id = '43';
--   SET LOCAL app.role        = 'employee';     -- employee / manager / hr_admin
--   SET LOCAL search_path     = secure;         -- "FROM salaries" = la vue filtrée
--   <SELECT validé>;
--   ROLLBACK;
--
-- Les vues portent le MÊME NOM que les tables HRIS : le SQL généré reste
-- identique au SQL "gold", mais il ne voit que les lignes autorisées.
-- employee_private et app_config n'ont AUCUNE vue : inaccessibles pour tous.
-- Idempotent.
-- =====================================================================

-- ---------------------------------------------------------------- rôles
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'chatbot_ro') THEN
    CREATE ROLE chatbot_ro LOGIN PASSWORD 'change_me';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'chatbot_app') THEN
    CREATE ROLE chatbot_app LOGIN PASSWORD 'change_me_app';
  END IF;
END $$;

ALTER ROLE chatbot_ro SET default_transaction_read_only = on;
ALTER ROLE chatbot_ro SET statement_timeout = '5s';
ALTER ROLE chatbot_ro SET search_path = secure;

REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC, chatbot_ro, chatbot_app;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;

DROP SCHEMA IF EXISTS secure CASCADE;
CREATE SCHEMA secure;

-- ------------------------------------------------- contexte de l'utilisateur
-- current_setting(..., true) renvoie NULL si non défini -> aucune ligne visible.
CREATE FUNCTION secure.me() RETURNS integer
  LANGUAGE sql STABLE AS $$ SELECT NULLIF(current_setting('app.employee_id', true), '')::integer $$;

CREATE FUNCTION secure.my_role() RETURNS text
  LANGUAGE sql STABLE AS $$ SELECT COALESCE(NULLIF(current_setting('app.role', true), ''), 'none') $$;

CREATE FUNCTION secure.is_hr() RETURNS boolean
  LANGUAGE sql STABLE AS $$ SELECT secure.my_role() = 'hr_admin' $$;

-- Rapports directs ET indirects de l'utilisateur (SECURITY DEFINER : lit public.employees)
CREATE FUNCTION secure.report_ids() RETURNS SETOF integer
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
    WITH RECURSIVE r(id) AS (
      SELECT employee_id FROM public.employees WHERE manager_id = secure.me()
      UNION
      SELECT e.employee_id FROM public.employees e JOIN r ON e.manager_id = r.id
    ) SELECT id FROM r $$;

-- Peut-on voir les données RH personnelles (congés, formations, évaluations) de emp ?
CREATE FUNCTION secure.can_see(emp integer) RETURNS boolean
  LANGUAGE sql STABLE AS $$
    SELECT emp = secure.me()
        OR secure.is_hr()
        OR (secure.my_role() = 'manager' AND emp IN (SELECT secure.report_ids())) $$;

-- ------------------------------------------------- référentiels (visibles par tous)
CREATE VIEW secure.sites         AS SELECT * FROM public.sites;
CREATE VIEW secure.departments   AS SELECT * FROM public.departments;
CREATE VIEW secure.job_positions AS SELECT * FROM public.job_positions;
CREATE VIEW secure.salary_grid   AS SELECT * FROM public.salary_grid;     -- grille publique
CREATE VIEW secure.leave_types   AS SELECT * FROM public.leave_types;
CREATE VIEW secure.trainings     AS SELECT * FROM public.trainings;
CREATE VIEW secure.job_postings  AS SELECT * FROM public.job_postings;
CREATE VIEW secure.applications  AS SELECT * FROM public.applications;    -- candidats pseudonymisés

-- ------------------------------------------------- annuaire
-- Toutes les lignes (annuaire + agrégats), mais la date de naissance seulement
-- pour soi-même ou hr_admin.
CREATE VIEW secure.employees AS
SELECT employee_id, employee_code, first_name, last_name, work_email, gender,
       CASE WHEN employee_id = secure.me() OR secure.is_hr() THEN birth_date END AS birth_date,
       hire_date, termination_date, termination_reason, contract_type,
       department_id, position_id, manager_id, site_id, work_mode, fte, status
FROM public.employees;

-- ------------------------------------------------- données confidentielles
-- Salaires : soi-même ou hr_admin. Les managers n'ont que des agrégats (vue team_salary_stats).
CREATE VIEW secure.salaries AS
SELECT * FROM public.salaries
WHERE employee_id = secure.me() OR secure.is_hr();

CREATE VIEW secure.leave_requests AS
SELECT * FROM public.leave_requests WHERE employee_id = secure.me() OR secure.is_hr()
   OR (secure.my_role() = 'manager' AND employee_id IN (SELECT secure.report_ids()));

CREATE VIEW secure.leave_balances AS
SELECT * FROM public.leave_balances WHERE employee_id = secure.me() OR secure.is_hr()
   OR (secure.my_role() = 'manager' AND employee_id IN (SELECT secure.report_ids()));

CREATE VIEW secure.training_enrollments AS
SELECT * FROM public.training_enrollments WHERE employee_id = secure.me() OR secure.is_hr()
   OR (secure.my_role() = 'manager' AND employee_id IN (SELECT secure.report_ids()));

CREATE VIEW secure.performance_reviews AS
SELECT * FROM public.performance_reviews WHERE employee_id = secure.me() OR secure.is_hr()
   OR (secure.my_role() = 'manager' AND employee_id IN (SELECT secure.report_ids()));

-- Manager : agrégat de salaire de SON équipe, seulement si >= 5 personnes (k-anonymat).
-- Salaire courant = R4 (dernière ligne avec effective_date <= 2026-12-01), CDI/CDD actifs (R5).
CREATE VIEW secure.team_salary_stats AS
WITH cur AS (
  SELECT DISTINCT ON (s.employee_id) s.employee_id, s.base_salary
  FROM public.salaries s
  WHERE s.effective_date <= DATE '2026-12-01'
  ORDER BY s.employee_id, s.effective_date DESC
)
SELECT COUNT(*)                 AS n_employees,
       ROUND(AVG(c.base_salary)) AS avg_base_salary,
       MIN(c.base_salary)        AS min_base_salary,
       MAX(c.base_salary)        AS max_base_salary
FROM cur c JOIN public.employees e ON e.employee_id = c.employee_id
WHERE secure.my_role() IN ('manager', 'hr_admin')
  AND e.employee_id IN (SELECT secure.report_ids())
  AND e.termination_date IS NULL
  AND e.contract_type IN ('CDI', 'CDD')
HAVING COUNT(*) >= 5;

-- ------------------------------------------------- droits
GRANT USAGE ON SCHEMA secure TO chatbot_ro, chatbot_app;
GRANT SELECT ON ALL TABLES IN SCHEMA secure TO chatbot_ro, chatbot_app;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA secure TO chatbot_ro, chatbot_app;

-- chatbot_ro ne touche à rien d'autre
REVOKE ALL ON SCHEMA kb, nl2sql, app FROM chatbot_ro;

-- chatbot_app : lecture/écriture sur ses schémas, jamais sur public.*
GRANT USAGE ON SCHEMA kb, nl2sql, app TO chatbot_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA kb, nl2sql, app TO chatbot_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA kb, nl2sql, app TO chatbot_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA kb, nl2sql, app
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO chatbot_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA kb, nl2sql, app
  GRANT USAGE, SELECT ON SEQUENCES TO chatbot_app;
