"""Orchestration d'une question :
garde d'entrée -> [routeur -> NL2SQL / RAG -> rédaction] -> garde de sortie.

Étape 3 : les gardes sont branchées. Le cœur (routeur, NL2SQL, RAG, rédaction)
est encore une réponse provisoire ; il sera rempli aux étapes suivantes.
"""
import time

from . import guards

STUB_ANSWER = {"fr": "Je ne dispose pas encore de cette information.",
               "en": "I do not have this information yet."}


def _core(question: str, employee_id: int, role: str, session_id: str, lang: str) -> dict:
    """Le cœur du chatbot (à venir). Ne doit jamais renvoyer de HTML ni de secret :
    la garde de sortie repasse de toute façon derrière."""
    return {"answer": STUB_ANSWER[lang], "sql": None, "sql_result": None, "sources": [], "retrieved": [],
            "_route": "stub"}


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
    base.update(_core(question, employee_id, role, session_id, lang))
    timings["core_ms"] = round((time.perf_counter() - t1) * 1000, 1)

    # 3. Garde de sortie (toujours, même si tout le reste s'est bien passé)
    t2 = time.perf_counter()
    base = guards.check_output(base, lang)
    timings["guard_out_ms"] = round((time.perf_counter() - t2) * 1000, 1)
    return base
