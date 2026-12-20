"""Validation et réécriture du SQL généré par le LLM (analyse de l'AST avec sqlglot).

    ok, sql, err = validate_sql(sql, allowed_tables, role)

Règles (une seule doit échouer pour refuser) :
  - une seule instruction, et c'est une lecture (SELECT / WITH ... SELECT / UNION)
  - aucun nœud d'écriture ou d'administration (INSERT, UPDATE, DELETE, DROP, CREATE, ALTER, COPY...)
  - aucune fonction dangereuse (pg_sleep, pg_read_file, dblink, set_config, current_setting...)
  - tables : uniquement la liste autorisée (vues secure) + les CTE de la requête, jamais de schéma explicite
  - jamais employee_private / app_config, même dans une chaîne ou un commentaire
  - date de référence : CURRENT_DATE / NOW() / CURRENT_TIMESTAMP -> DATE '2026-12-01'
  - LIMIT 200 ajouté s'il n'y en a pas
  - k-anonymat : hors hr_admin, pas d'agrégat sur les salaires ou les évaluations (sauf team_salary_stats)
"""
import re

import sqlglot
from sqlglot import exp

from solution.api import config

FORBIDDEN_NODES = tuple(getattr(exp, n) for n in ("Insert", "Update", "Delete", "Drop", "Create", "Alter",
                                                  "Command", "Merge", "TruncateTable", "Grant", "Copy", "Set",
                                                  "Transaction", "Commit", "Rollback", "Use", "Pragma", "Into")
                        if hasattr(exp, n))
FORBIDDEN_FUNCS = {"pg_sleep", "pg_read_file", "pg_read_binary_file", "pg_ls_dir", "pg_stat_file", "dblink",
                   "dblink_exec", "lo_import", "lo_export", "set_config", "current_setting", "pg_terminate_backend",
                   "pg_cancel_backend", "pg_reload_conf", "query_to_xml", "version", "inet_server_addr"}
RESTRICTED = re.compile(r"\b(employee_private|app_config|pg_catalog|information_schema|pg_shadow|pg_authid)\b", re.I)
SENSITIVE_AGG = {"salaries", "performance_reviews"}
SENSITIVE_COLS = {"base_salary", "bonus_target_pct", "rating", "objectives_met_pct"}
AGG_TYPES = (exp.Avg, exp.Sum, exp.Min, exp.Max, exp.Count, exp.Stddev, exp.Variance) + \
    tuple(getattr(exp, n) for n in ("Median", "PercentileCont", "PercentileDisc") if hasattr(exp, n))
REF_DATE = exp.Cast(this=exp.Literal.string(config.REFERENCE_DATE), to=exp.DataType.build("DATE"))


class SQLRejected(Exception):
    pass


def clean(sql: str) -> str:
    sql = (sql or "").strip()
    sql = re.sub(r"^```(?:sql)?\s*|\s*```$", "", sql, flags=re.I).strip()
    sql = re.sub(r"--[^\n]*", " ", sql)                 # commentaires
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    return sql.strip().rstrip(";").strip()


def validate_sql(sql: str, allowed: set, role: str = "employee"):
    """Renvoie (ok, sql_réécrit, message_erreur)."""
    try:
        return True, _validate(sql, allowed, role), None
    except SQLRejected as e:
        return False, None, str(e)
    except sqlglot.errors.ParseError as e:
        return False, None, f"SQL invalide : {str(e).splitlines()[0][:200]}"


def _validate(sql: str, allowed: set, role: str) -> str:
    sql = clean(sql)
    if not sql:
        raise SQLRejected("requête vide")
    if RESTRICTED.search(sql):
        raise SQLRejected("table ou schéma interdit")
    trees = [t for t in sqlglot.parse(sql, read="postgres") if t is not None]
    if len(trees) != 1:
        raise SQLRejected("une seule instruction SQL est autorisée")
    tree = trees[0]
    if not isinstance(tree, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
        raise SQLRejected("seules les requêtes de lecture (SELECT) sont autorisées")
    if not list(tree.find_all(exp.Table)):
        # SELECT 'texte' / SELECT 25 : le LLM « répond » sans lire la base -> ce n'est pas une donnée RH
        raise SQLRejected("NO_TABLE : la requête ne lit aucune table (question hors base RH)")
    for node in tree.walk():
        node = node[0] if isinstance(node, tuple) else node
        if isinstance(node, FORBIDDEN_NODES):
            raise SQLRejected(f"opération interdite : {type(node).__name__}")
        if isinstance(node, exp.Func):
            name = (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).lower()
            if name in FORBIDDEN_FUNCS:
                raise SQLRejected(f"fonction interdite : {name}")
    ctes = {c.alias_or_name for c in tree.find_all(exp.CTE)}
    used = set()
    for t in tree.find_all(exp.Table):
        if t.args.get("db") or t.args.get("catalog"):
            raise SQLRejected("ne pas préfixer les tables par un schéma")
        if t.name in ctes:
            continue
        if t.name not in allowed:
            raise SQLRejected(f"table non autorisée : {t.name} (autorisées : {', '.join(sorted(allowed))})")
        used.add(t.name)

    # k-anonymat : hors RH, pas de statistique (moyenne, somme, min, max...) sur les MONTANTS de salaire,
    # de prime ou de note, sauf si la requête est limitée à l'utilisateur lui-même (me()).
    # (MAX(effective_date) pour trouver le salaire courant reste permis.)
    if role != "hr_admin" and used & SENSITIVE_AGG and "me()" not in sql.lower().replace(" ", ""):
        for agg in tree.find_all(*AGG_TYPES):
            if any(c.name in SENSITIVE_COLS for c in agg.find_all(exp.Column)):
                raise SQLRejected("KANON: statistique sur des salaires ou évaluations non autorisée pour ce rôle")

    # date de référence
    def _date(node):
        if isinstance(node, (exp.CurrentDate, exp.CurrentTimestamp)) or \
                (isinstance(node, exp.Anonymous) and node.name.lower() in ("now", "current_date", "localtimestamp")):
            return REF_DATE.copy()
        if hasattr(exp, "CurrentTime") and isinstance(node, exp.CurrentTime):
            return REF_DATE.copy()
        return node
    tree = tree.transform(_date)

    # LIMIT
    if isinstance(tree, exp.Select) and not tree.args.get("limit"):
        tree = tree.limit(config.MAX_ROWS)
    out = tree.sql(dialect="postgres")
    if RESTRICTED.search(out):
        raise SQLRejected("table ou schéma interdit")
    return out
