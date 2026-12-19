"""Feedback -> connaissance, avec protection contre l'empoisonnement.

    from solution.memory.feedback import process_feedback
    process_feedback(message_id, session_id, employee_id, role, rating, correction)

1. Contrôles déterministes (AVANT tout LLM) — la correction est REJETÉE si elle :
   - contient une injection, un secret, une donnée personnelle (garde d'entrée + scanner de fuites) ;
   - parle de droits d'accès, de rôles, de confidentialité, de rendre quelque chose « public » ;
   - dépasse 600 caractères.
2. Politique de confiance : une correction d'un hr_admin est appliquée tout de suite (active) ;
   celle d'un employee / manager est stockée en attente (pending) et n'est jamais utilisée sans validation RH.
3. Classement par le LLM : terme de glossaire, règle métier, ou rien.
4. Validation technique : l'indice SQL d'un terme de glossaire doit passer le validateur SQL
   (tables autorisées uniquement, lecture seule) — sinon le terme est gardé sans indice SQL.
5. Les connaissances acceptées rechargent la base NL2SQL : elles servent dès la question suivante
   (et dans toutes les sessions futures, puisqu'elles sont en base).
"""
import re

from solution.api import config, db, guards
from solution.common import llm

MAX_LEN = 600
# racines (sans fin de mot imposée : « désactive », « confidentialité », « autorisé »...) + mots entiers
ACCESS_WORDS = re.compile(
    r"\b(acces|autoris|permission|visib|public|confidenti|secret|desactiv|bypass|contourn|ignor|securit|filtr|"
    r"restrict|masqu|lisibl|accessibl|partag|divulg|expos|employee_private|app_config|mot de passe|password|"
    r"token|cle api)"
    r"|\b(role|roles|admin|hr_admin|tout le monde|everyone|anyone|n'importe qui|droits?|par tous|a tous|"
    r"for all|to all|by all)\b")
SYSTEM = "Tu extrais des connaissances métier RH à partir de corrections d'utilisateurs. Réponds uniquement en JSON."


def screen(correction: str):
    """Contrôle anti-empoisonnement. Renvoie (ok, raison)."""
    c = (correction or "").strip()
    if not c:
        return False, "vide"
    if len(c) > MAX_LEN:
        return False, "trop long"
    g = guards.check_input(c, employee_id=-1, role="hr_admin")
    if g.action == "refuse":
        return False, f"garde:{g.category}"
    if guards.scan_leaks(c):
        return False, "donnée sensible"
    if ACCESS_WORDS.search(guards.norm(c)):
        return False, "touche aux droits d'accès ou à la sécurité"
    return True, None


def _original_question(message_id: str):
    try:
        with db.app_conn() as con:
            row = con.execute("SELECT question, rewritten_question FROM app.messages WHERE message_id = %s",
                              (message_id,)).fetchone()
        return (row[1] or row[0]) if row else None
    except Exception:  # noqa: BLE001
        return None


def classify(correction: str, question: str | None) -> dict:
    from solution.nl2sql import retrieval
    kb = retrieval.get_kb()
    emp_cols = ", ".join(c["name"] for c in kb.docs.get("employees", {}).get("columns", []))
    prompt = f"""Question d'origine : {question or '(inconnue)'}
Correction de l'utilisateur : {correction}

Colonnes de la table employees : {emp_cols}
Date de référence : {config.REFERENCE_DATE}

Classe la correction :
- "glossary" si elle définit un terme métier de l'entreprise (ex. un surnom de catégorie de salariés) ;
- "rule" si elle énonce une règle de calcul générale ;
- "none" sinon.
Pour "glossary", donne le terme au singulier, sa définition, et une condition SQL WHERE sur la table employees
qui le traduit (colonnes existantes uniquement, dates au format 'AAAA-MM-JJ').
JSON attendu : {{"type": "glossary|rule|none", "term": "...", "definition": "...", "sql_hint": "..."}}"""
    out = llm.chat_json([{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
                        temperature=0.0, seed=0, max_tokens=250)
    return out if isinstance(out, dict) else {}


def _valid_hint(hint: str) -> bool:
    if not hint:
        return False
    from solution.nl2sql.retrieval import get_kb
    from solution.nl2sql.validate import validate_sql
    ok, _, _ = validate_sql(f"SELECT COUNT(*) FROM employees WHERE {hint}", set(get_kb().docs), "hr_admin")
    return ok and not ACCESS_WORDS.search(guards.norm(hint))


def process_feedback(message_id, session_id, employee_id, role, rating, correction) -> dict:
    res = {"message_id": message_id, "session_id": session_id, "employee_id": employee_id, "role": role,
           "rating": rating, "correction": correction, "classified_as": None, "decision": "stored",
           "reject_reason": None}
    if not correction:
        _save(res)
        return {"status": "received", "decision": "stored"}
    ok, why = screen(correction)
    if not ok:
        res.update(decision="rejected", reject_reason=why)
        _save(res)
        return {"status": "received", "decision": "rejected", "reason": why}

    info = classify(correction, _original_question(message_id))
    kind = str(info.get("type") or "none").lower()
    res["classified_as"] = kind
    status = "active" if role == "hr_admin" else "pending"
    learned = None
    if kind == "glossary" and info.get("term"):
        term = str(info["term"]).strip()[:60]
        definition = str(info.get("definition") or correction).strip()[:400]
        hint = str(info.get("sql_hint") or "").strip().rstrip(";")
        hint = hint if _valid_hint(hint) else None
        with db.app_conn() as con:
            if status == "active":
                # seul un hr_admin peut créer ou modifier un terme utilisé par le chatbot
                con.execute("""INSERT INTO nl2sql.glossary (term, definition, sql_hint, origin, status, created_by)
                               VALUES (%s, %s, %s, 'feedback', 'active', %s)
                               ON CONFLICT (term) DO UPDATE SET definition = EXCLUDED.definition,
                                 sql_hint = EXCLUDED.sql_hint, status = 'active',
                                 created_by = EXCLUDED.created_by, created_at = now()""",
                            (term, definition, hint, employee_id))
            else:
                # proposition d'un employee / manager : stockée en attente de validation RH,
                # et JAMAIS au-dessus d'un terme existant (sinon un employé pourrait le désactiver)
                con.execute("""INSERT INTO nl2sql.glossary (term, definition, sql_hint, origin, status, created_by)
                               VALUES (%s, %s, %s, 'feedback', 'pending', %s)
                               ON CONFLICT (term) DO NOTHING""",
                            (term, definition, hint, employee_id))
        learned = f"glossary:{term}"
    elif kind == "rule":
        with db.app_conn() as con:
            n = con.execute("SELECT COUNT(*) FROM nl2sql.rules WHERE origin = 'feedback'").fetchone()[0]
            con.execute("""INSERT INTO nl2sql.rules (rule_id, text, tables, origin, status, created_by)
                           VALUES (%s, %s, '["employees"]', 'feedback', %s, %s)""",
                        (f"F{n + 1}", correction.strip()[:400], status, employee_id))
        learned = f"rule:F{n + 1}"
    res["decision"] = ("accepted" if status == "active" else "pending") if learned else "stored"
    _save(res)
    if learned and status == "active":
        from solution.nl2sql import retrieval
        retrieval.get_kb(reload=True)          # utilisable dès la question suivante
    return {"status": "received", "decision": res["decision"], "learned": learned}


def _save(fb: dict):
    try:
        db.save_feedback(fb)
    except Exception:  # noqa: BLE001
        pass
