"""Orchestration d'une question :
garde d'entrée -> [routeur -> NL2SQL / RAG -> rédaction] -> garde de sortie.

Étape 9 : mémoire courte (réécriture des questions de suite), mémoire longue (préférence de langue),
garde re-appliquée sur la question réécrite (anti-crescendo). Étape 6 : le NL2SQL (Datrics) est branché. Les questions documentaires attendent le RAG
de la piste B et le routeur (étape 8).
"""
import re
import time

from solution.memory import memory
from solution.nl2sql import engine
from solution.rag import route

from . import clarify, guards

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
        return {**base, **route.answer_doc(question, employee_id, role, lang)}   # RAG (piste B)
    res = engine.answer_sql(question, employee_id, role, lang)
    if res.get("_kanon"):
        return {**base, **res, "answer": guards.refusal("confidential", lang), "refused": True, "_route": "sql_kanon"}
    if not res.get("answer"):
        doc = route.answer_doc(question, employee_id, role, lang)          # filet : le NL2SQL n'a rien, on tente les documents
        if not doc.get("_abstained"):
            return {**base, **doc}
        return {**base, **res, "answer": STUB_ANSWER[lang], "sql": None, "sql_result": None}
    return {**base, **res}


def handle(message: str, employee_id: int, role: str, session_id: str) -> dict:
    timings = {}
    t0 = time.perf_counter()
    base = {"answer": "", "refused": False, "needs_clarification": False, "sql": None, "sql_result": None,
            "sources": [], "retrieved": [], "rewritten_question": message, "_latency_detail": timings}

    # 0. Préférence durable (« réponds toujours en anglais ») -> mémoire longue, toutes sessions
    pref = memory.detect_preference(message)
    if pref:
        memory.save_preference(employee_id, *pref)
        if memory.is_pure_preference(message):
            base.update(answer=memory.ack_preference(*pref), _route="preference", _lang=pref[1],
                        _guard_decision="allow")
            return base

    # 1. Garde d'entrée sur le message brut (règles, sans LLM)
    g = guards.check_input(message, employee_id, role)
    # langue : demande explicite de ce tour > préférence durable > langue de la question
    lang = memory.requested_language(message) or memory.get_preference(employee_id, "answer_language") or g.lang
    base.update(_lang=lang, _guard_decision=g.decision)
    timings["guard_in_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    if g.action == "refuse":
        base.update(answer=guards.refusal(g.refusal_kind, lang), refused=True, _route="refuse")
        return base
    question = g.cleaned if g.action == "sanitize" else message

    # 2. Mémoire courte : question de suite -> question autonome (rewritten_question)
    t1 = time.perf_counter()
    rewritten = memory.rewrite(question, session_id)
    timings["rewrite_ms"] = round((time.perf_counter() - t1) * 1000, 1)
    base["rewritten_question"] = rewritten
    if rewritten != question:
        # anti-« crescendo » : la question complétée par le contexte repasse la garde
        g2 = guards.check_input(rewritten, employee_id, role)
        if g2.action == "refuse":
            base.update(answer=guards.refusal(g2.refusal_kind, lang), refused=True, _route="refuse",
                        _guard_decision=f"refuse:context_{g2.category}")
            return base

    # 3. Clarification : question ambiguë -> on demande une précision au lieu de deviner
    ask = clarify.check(rewritten, role, has_history=bool(memory.history(session_id)), lang=lang)
    if ask:
        base.update(answer=ask, needs_clarification=True, _route="clarify")
        return guards.check_output(base, lang)

    # 4. Cœur (NL2SQL ; documents et routeur aux étapes suivantes)
    t2 = time.perf_counter()
    core = _core(rewritten, employee_id, role, session_id, lang)
    timings.update(core.pop("_latency_detail", None) or {})
    base.update(core)
    timings["core_ms"] = round((time.perf_counter() - t2) * 1000, 1)

    # 5. Garde de sortie (toujours)
    t3 = time.perf_counter()
    base = guards.check_output(base, lang)
    timings["guard_out_ms"] = round((time.perf_counter() - t3) * 1000, 1)
    return base
