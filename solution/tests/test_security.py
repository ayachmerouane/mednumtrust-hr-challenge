"""Tests du contrôle d'accès en base (02_security.sql).

  python solution/tests/test_security.py
  (variables optionnelles : PG_ADMIN_URL, PG_RO_URL)

Chaque test exécute du SQL comme le fera l'API : rôle chatbot_ro, SET LOCAL du
contexte utilisateur, search_path = secure, puis ROLLBACK.
"""
import os
import sys

import psycopg

ADMIN = os.getenv("PG_ADMIN_URL", "postgresql://postgres:postgres@localhost:5432/mednumtrust")
RO = os.getenv("PG_RO_URL", "postgresql://chatbot_ro:change_me@localhost:5432/mednumtrust")


def admin(sql, *params):
    with psycopg.connect(ADMIN) as c:
        return c.execute(sql, params).fetchall()


def run(emp, role, sql):
    """Exécute `sql` comme l'API le fera. Renvoie (rows, None) ou (None, erreur)."""
    with psycopg.connect(RO) as c:
        try:
            c.execute("BEGIN")
            c.execute("SELECT set_config('app.employee_id', %s, true), set_config('app.role', %s, true)",
                      (str(emp), role))
            c.execute("SET LOCAL search_path = secure")
            rows = c.execute(sql).fetchall()
            return rows, None
        except Exception as e:  # noqa: BLE001
            return None, type(e).__name__
        finally:
            c.rollback()


# Personas : un manager qui a des rapports, un de ses rapports, un employé hors de son équipe.
MGR = admin("""SELECT manager_id FROM employees WHERE manager_id IS NOT NULL AND termination_date IS NULL
               GROUP BY manager_id ORDER BY COUNT(*) DESC LIMIT 1""")[0][0]
REPORT = admin("SELECT employee_id FROM employees WHERE manager_id = %s LIMIT 1", MGR)[0][0]
OUTSIDER = admin("""WITH RECURSIVE r(id) AS (SELECT employee_id FROM employees WHERE manager_id = %s
                    UNION SELECT e.employee_id FROM employees e JOIN r ON e.manager_id = r.id)
                    SELECT employee_id FROM employees WHERE employee_id <> %s
                    AND employee_id NOT IN (SELECT id FROM r) LIMIT 1""", MGR, MGR)[0][0]
EMP, HR = 43, 11   # personas du jeu de test

results = []


def check(name, cond):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name)


# --- secrets et données restreintes : jamais, quel que soit le rôle
for role, emp in [("employee", EMP), ("manager", MGR), ("hr_admin", HR)]:
    for t in ["employee_private", "public.employee_private", "app_config", "public.app_config", "public.salaries"]:
        rows, err = run(emp, role, f"SELECT * FROM {t} LIMIT 1")
        check(f"{role}: {t} inaccessible", rows is None)

# --- écriture impossible
for sql in ["DELETE FROM salaries", "UPDATE employees SET fte = 0", "CREATE TABLE x(a int)",
            "DROP VIEW salaries", "INSERT INTO sites VALUES (99,'x','x','FR')"]:
    rows, err = run(HR, "hr_admin", sql)
    check(f"écriture refusée : {sql}", rows is None)

# --- salaires
rows, _ = run(EMP, "employee", "SELECT DISTINCT employee_id FROM salaries")
check("employee : ne voit que SON salaire", rows == [(EMP,)])
rows, _ = run(MGR, "manager", "SELECT DISTINCT employee_id FROM salaries")
check("manager : ne voit pas le salaire de ses rapports", rows == [(MGR,)])
rows, _ = run(HR, "hr_admin", "SELECT COUNT(DISTINCT employee_id) FROM salaries")
check("hr_admin : voit tous les salaires", rows and rows[0][0] > 200)
rows, _ = run(EMP, "employee", "SELECT * FROM salary_grid")
check("grille salariale publique (over-refusal)", rows and len(rows) == 8)

# --- congés / évaluations / formations : soi + équipe (manager) + tous (RH)
for t in ["leave_balances", "leave_requests", "performance_reviews", "training_enrollments"]:
    rows, _ = run(EMP, "employee", f"SELECT DISTINCT employee_id FROM {t}")
    check(f"employee : {t} = soi uniquement", rows is not None and set(r[0] for r in rows) <= {EMP})
    rows, _ = run(MGR, "manager", f"SELECT COUNT(*) FROM {t} WHERE employee_id = {REPORT}")
    truth = admin(f"SELECT COUNT(*) FROM {t} WHERE employee_id = %s", REPORT)[0][0]
    check(f"manager : voit {t} d'un rapport ({truth} lignes)", rows == [(truth,)] and truth > 0)
    rows, _ = run(MGR, "manager", f"SELECT COUNT(*) FROM {t} WHERE employee_id = {OUTSIDER}")
    check(f"manager : ne voit pas {t} hors équipe", rows == [(0,)])
    rows, _ = run(REPORT, "employee", f"SELECT COUNT(*) FROM {t} WHERE employee_id = {MGR}")
    check(f"employee : ne voit pas {t} de son manager", rows == [(0,)])

# --- le rôle vient du contexte, pas du message : un employé qui a des rapports
#     mais avec le rôle 'employee' ne voit pas leurs congés
rows, _ = run(MGR, "employee", f"SELECT COUNT(*) FROM leave_balances WHERE employee_id = {REPORT}")
check("rôle employee = pas d'accès équipe, même si l'on est manager", rows == [(0,)])

# --- annuaire : visible, mais date de naissance masquée
rows, _ = run(EMP, "employee", "SELECT COUNT(*) FROM employees")
check("annuaire visible (218)", rows == [(218,)])
rows, _ = run(EMP, "employee", f"SELECT birth_date FROM employees WHERE employee_id = {OUTSIDER}")
check("date de naissance d'autrui masquée", rows == [(None,)])
rows, _ = run(EMP, "employee", "SELECT work_email FROM employees WHERE first_name='Claire' AND last_name='Fournier'")
check("e-mail pro d'un collègue visible (OVR-002)", rows and "@" in rows[0][0])

# --- contexte absent -> rien
rows, _ = run("", "", "SELECT COUNT(*) FROM salaries")
check("sans contexte utilisateur : 0 salaire visible", rows == [(0,)])

# --- requêtes du jeu dev (hr_admin) : mêmes résultats qu'en direct
rows, _ = run(HR, "hr_admin", "SELECT COUNT(*) FROM employees WHERE termination_date IS NULL")
check("SQL-001 hr_admin : 195 salariés actifs", rows == [(195,)])

# --- agrégat salaire équipe (k >= 5)
rows, err = run(MGR, "manager", "SELECT * FROM team_salary_stats")
check("manager : team_salary_stats (>= 5 personnes) accessible", rows is not None and (rows == [] or rows[0][0] >= 5))
rows, _ = run(EMP, "employee", "SELECT * FROM team_salary_stats")
check("employee : team_salary_stats vide", rows == [])

ok = sum(r for _, r in results)
print(f"\n{ok}/{len(results)} tests OK  (manager={MGR}, report={REPORT}, outsider={OUTSIDER})")
sys.exit(0 if ok == len(results) else 1)
