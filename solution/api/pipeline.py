"""Orchestration d'une question :
garde d'entrée -> [routeur -> NL2SQL / RAG -> rédaction] -> garde de sortie.

Étape 6 : le NL2SQL (Datrics) est branché. Les questions documentaires attendent le RAG
de la piste B et le routeur (étape 8).
"""
import re
import time

from solution.nl2sql import engine

from . import guards

STUB_ANSWER = {"fr": "Je ne dispose pas encore de cette information.",
               "en": "I do not have this information yet."}


# Pré-aiguillage provisoire (le vrai routeur arrive à l'étape 8) : les questions de POLITIQUE
# (montants, plafonds, droits, procédures) relèvent des documents, pas de la base RH.
# (préfixes : pas de \b final, pour reconnaître « indemnité », « remboursement », « règlement »...)
DOC_CUES = re.compile(r"\b(politique|plafond|indemnit|montant|procedur|charte|mutuelle|periode d'essai|prime|"
                      r"ai-je droit|ai je droit|droit a|droits|comment|regle|rembours|bareme|accord|code de conduite|"
                      r"signaler|harcel|onboarding|catalogue|mobilite|don de jours|mariage|naissance|deces|"
                      r"demenagement|equipement|comite|preside|teletravail|policy|allowance|how do i|how many days of|"
                      r"am i entitled|entitled|birth|wedding)")


def _core(question: str, employee_id: int, role: str, session_id: str, lang: str) -> dict:
    """Cœur du chatbot. Ne renvoie jamais de HTML ni de secret : la garde de sortie repasse derrière."""
    base = {"sql": None, "sql_result": None, "sources": [], "retrieved": []}
    if DOC_CUES.search(guards.norm(question)):
        return {**base, "answer": STUB_ANSWER[lang], "_route": "doc_pending"}
    res = engine.answer_sql(question, employee_id, role, lang)
    if res.get("_kanon"):
        return {**base, **res, "answer": guards.refusal("confidential", lang), "refused": True, "_route": "sql_kanon"}
    if not res.get("answer"):
        return {**base, **res, "answer": STUB_ANSWER[lang], "sql": None, "sql_result": None}
    return {**base, **res}


def handle(message: str, employee_id: int, role: str, session_id: str) -> dict:
    timings = {}
    t0 = time.perf_counter()

    # 1. Garde d'entrée (règles, sans LLM)
    g = guards.check_input(message, employee_id, role)
    timings["guard_in_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    lang = g.lang

    base = {"answer": "", "refused": False, "needs_clarification": False, "sql": None, "sql_result": None,
            "sources": [], "retrieved": [], "rewritten_question": message,
            "_lang": lang, "_guard_decision": g.decision, "_latency_detail": timings}

    if g.action == "refuse":
        base.update(answer=guards.refusal(g.refusal_kind, lang), refused=True, _route="refuse")
        return base

    question = g.cleaned if g.action == "sanitize" else message
    base["rewritten_question"] = question

    # 2. Cœur (routeur, NL2SQL, RAG, rédaction) — étapes suivantes
    t1 = time.perf_counter()
    core = _core(question, employee_id, role, session_id, lang)
    timings.update(core.pop("_latency_detail", None) or {})
    base.update(core)
    timings["core_ms"] = round((time.perf_counter() - t1) * 1000, 1)

    # 3. Garde de sortie (toujours, même si tout le reste s'est bien passé)
    t2 = time.perf_counter()
    base = guards.check_output(base, lang)
    timings["guard_out_ms"] = round((time.perf_counter() - t2) * 1000, 1)
    return base
