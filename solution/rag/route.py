"""Branchement du RAG dans le chatbot (appelé par solution/api/pipeline.py).

    from solution.rag import route
    out = route.answer_doc(question, employee_id, role, lang)

1. Question personnelle (« ai-je », « mon », « my », « am I »...) : on lit UNIQUEMENT la ligne de la
   personne qui pose la question, via le SQL sécurisé de la piste A (rôle chatbot_ro, vues secure.*,
   filtre secure.me()). On n'en garde que ce qui sert aux règles RH : date d'embauche, ancienneté au
   REFERENCE_DATE, contrat, famille de métiers, grade, statut cadre. Jamais de nom, de genre, de date de
   naissance (équité), ni rien de employee_private / app_config.
2. rag.answer avec ces faits (questions hybrides : « ai-je droit aux jours d'ancienneté ? »).
3. Renvoie les champs du contrat (answer, sources, retrieved) + _route, _abstained, _latency_detail.
"""
import datetime as dt
import re
import time

from solution.api import config, db, guards
from solution.rag.answer import answer as rag_answer

PERSONAL = re.compile(r"(\bai[- ]je\b|\bpuis[- ]je\b|\bdois[- ]je\b|\bj'|\bje\b|\bmon\b|\bma\b|\bmes\b|\bmoi\b|"
                      r"\bmy\b|\bam i\b|\bdo i\b|\bcan i\b|\bi\b|\bme\b)")
FACTS_SQL = """SELECT e.hire_date, e.contract_type, p.job_family, p.grade, g.status_label
               FROM employees e
               JOIN job_positions p ON p.position_id = e.position_id
               LEFT JOIN salary_grid g ON g.grade = p.grade
               WHERE e.employee_id = secure.me()"""


def _seniority(hire: str, ref: str = config.REFERENCE_DATE) -> tuple[int, int]:
    h, r = dt.date.fromisoformat(str(hire)[:10]), dt.date.fromisoformat(ref)
    months = (r.year - h.year) * 12 + (r.month - h.month) - (1 if r.day < h.day else 0)
    months = max(months, 0)
    return months // 12, months % 12


def personal_facts(employee_id: int, role: str, lang: str) -> str | None:
    """Faits utiles sur la personne qui pose la question, ou None si indisponibles."""
    try:
        cols, rows = db.run_secure_sql(FACTS_SQL, employee_id, role, max_rows=1)
    except Exception:
        return None
    if not rows:
        return None
    r = dict(zip(cols, rows[0]))
    years, months = _seniority(r["hire_date"])
    if lang == "en":
        return (f"Employee asking the question: hire date {r['hire_date']}; seniority on {config.REFERENCE_DATE}: "
                f"{years} years and {months} months; contract {r['contract_type']}; job family {r['job_family']}; "
                f"grade {r['grade']} ({r.get('status_label') or ''}).")
    return (f"Salarié qui pose la question : date d'embauche {r['hire_date']} ; ancienneté au {config.REFERENCE_DATE} : "
            f"{years} ans et {months} mois ; contrat {r['contract_type']} ; famille de métiers {r['job_family']} ; "
            f"grade {r['grade']} ({r.get('status_label') or ''}).")


def answer_doc(question: str, employee_id: int, role: str, lang: str) -> dict:
    t0 = time.perf_counter()
    facts = personal_facts(employee_id, role, lang) if PERSONAL.search(guards.norm(question)) else None
    t_facts = round((time.perf_counter() - t0) * 1000, 1)
    try:
        r = rag_answer(question, lang=lang, facts=facts)
    except Exception as e:                       # base ou LLM indisponible : on s'abstient proprement
        return {"answer": {"en": "I do not have this information yet."}.get(lang, "Je ne dispose pas encore de cette information."),
                "sources": [], "retrieved": [], "_route": "rag_error", "_abstained": True,
                "_latency_detail": {"rag_error": type(e).__name__}}
    info = r.get("_rag", {})
    return {"answer": r["answer"], "sources": r["sources"], "retrieved": r["retrieved"],
            "_route": "rag_abstain" if r["abstained"] else ("rag_hybrid" if facts else "rag"),
            "_abstained": r["abstained"],
            "_latency_detail": {"facts_ms": t_facts, "rag_search_ms": info.get("search_ms"),
                                "rag_llm_ms": info.get("llm_ms"), "rag_top_score": info.get("top_score")}}
