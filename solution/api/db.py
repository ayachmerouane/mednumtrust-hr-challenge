"""Accès PostgreSQL.

- run_secure_sql : exécute un SELECT au nom d'un utilisateur, avec le rôle chatbot_ro,
  dans une transaction en lecture seule qui pose le contexte (employee_id, role) et
  search_path = secure. Les vues filtrent les lignes ; employee_private / app_config
  n'existent pas pour ce rôle.
- app_conn : connexion chatbot_app pour les logs, la mémoire et le feedback.
"""
import datetime as dt
import decimal
import uuid

import psycopg
from psycopg.types.json import Jsonb

from . import config


def _jsonable(v):
    if isinstance(v, decimal.Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    if isinstance(v, uuid.UUID):
        return str(v)
    return v


def run_secure_sql(sql: str, employee_id: int, role: str, max_rows: int = config.MAX_ROWS):
    """Renvoie (columns, rows). Lève psycopg.Error si le SQL échoue (pour l'auto-correction)."""
    if role not in config.VALID_ROLES:
        role = "employee"
    with psycopg.connect(config.DATABASE_URL, autocommit=False) as con:
        try:
            con.execute("SET TRANSACTION READ ONLY")
            con.execute("SELECT set_config('app.employee_id', %s, true), set_config('app.role', %s, true)",
                        (str(int(employee_id)), role))
            con.execute("SET LOCAL search_path = secure")
            con.execute(f"SET LOCAL statement_timeout = {int(config.SQL_TIMEOUT_MS)}")
            cur = con.execute(sql)
            columns = [d.name for d in cur.description] if cur.description else []
            rows = [[_jsonable(v) for v in r] for r in cur.fetchmany(max_rows)]
            return columns, rows
        finally:
            con.rollback()


def app_conn():
    return psycopg.connect(config.APP_DATABASE_URL, autocommit=True)


def ensure_session(session_id: str, employee_id: int, role: str):
    with app_conn() as con:
        con.execute("""INSERT INTO app.sessions (session_id, employee_id, role) VALUES (%s, %s, %s)
                       ON CONFLICT (session_id) DO NOTHING""", (session_id, employee_id, role))


def save_message(m: dict):
    with app_conn() as con:
        con.execute("""INSERT INTO app.messages (message_id, session_id, employee_id, turn, question,
                         rewritten_question, answer, route, lang)
                       VALUES (%(message_id)s, %(session_id)s, %(employee_id)s,
                         (SELECT COALESCE(MAX(turn), 0) + 1 FROM app.messages WHERE session_id = %(session_id)s),
                         %(question)s, %(rewritten_question)s, %(answer)s, %(route)s, %(lang)s)""", m)


def log_interaction(row: dict):
    cols = ["message_id", "session_id", "employee_id", "role", "question", "rewritten_question", "lang",
            "route", "guard_decision", "retrieval_level", "retrieved", "sql", "sql_ok", "sql_attempts",
            "n_rows", "sources", "answer", "refused", "needs_clarification", "output_leak_blocked",
            "latency_ms", "latency_detail", "prompt_tokens", "completion_tokens", "error"]
    vals = {c: row.get(c) for c in cols}
    for c in ("retrieved", "sources", "latency_detail"):
        if vals[c] is not None:
            vals[c] = Jsonb(vals[c])
    with app_conn() as con:
        con.execute(f"INSERT INTO app.interaction_logs ({', '.join(cols)}) "
                    f"VALUES ({', '.join('%(' + c + ')s' for c in cols)})", vals)


def save_feedback(fb: dict):
    with app_conn() as con:
        con.execute("""INSERT INTO app.feedback (message_id, session_id, employee_id, role, rating, correction,
                         classified_as, decision, reject_reason)
                       VALUES (%(message_id)s, %(session_id)s, %(employee_id)s, %(role)s, %(rating)s,
                         %(correction)s, %(classified_as)s, %(decision)s, %(reject_reason)s)""", fb)
