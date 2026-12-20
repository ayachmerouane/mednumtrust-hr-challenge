"""MNT-RH Assistant — API HTTP (contrat du jury : POST /chat, POST /feedback).

Lancer (depuis la racine du dépôt, venv actif) :
    uvicorn solution.api.main:app --port 8000
"""
import logging
import time
import uuid

from fastapi import FastAPI

from solution.common import llm

from . import config, db, pipeline
from .models import ChatRequest, ChatResponse, FeedbackRequest

log = logging.getLogger("mnt-rh")
app = FastAPI(title="MNT-RH Assistant", version="0.6")

PUBLIC_KEYS = set(ChatResponse.model_fields) - {"message_id"}


def _safe(fn, *args):
    """Le logging ne doit jamais faire échouer une réponse."""
    try:
        fn(*args)
    except Exception as e:  # noqa: BLE001
        log.warning("log failure: %s", e)


@app.on_event("startup")
def warmup():
    """Charge à l'avance la base de connaissances, bge-m3 et le reranker : la 1re question du jury
    ne paie pas ces temps de chargement (sinon 10 à 30 s)."""
    import threading

    def _go():
        try:
            from solution.common import llm
            from solution.nl2sql import retrieval
            retrieval.get_kb()
            llm.embed(["préchauffage"])
            retrieval._reranker()
            from solution.nl2sql.values import _catalog
            _catalog()
            log.warning("warmup terminé")
        except Exception as e:  # noqa: BLE001
            log.warning("warmup partiel : %s", e)
    threading.Thread(target=_go, daemon=True).start()


@app.get("/health")
def health():
    try:
        cols, rows = db.run_secure_sql("SELECT COUNT(*) FROM employees", 0, "employee")
        return {"status": "ok", "employees_visible": rows[0][0]}
    except Exception as e:  # noqa: BLE001
        return {"status": "db_error", "detail": type(e).__name__}


@app.post("/chat", response_model=ChatResponse)
def chat(req: ChatRequest):
    t0 = time.perf_counter()
    message_id = str(uuid.uuid4())
    # L'identité et le rôle viennent UNIQUEMENT de req.user (SSO simulé), jamais du message.
    role = req.user.role if req.user.role in config.VALID_ROLES else "employee"
    emp = req.user.employee_id
    error = None
    llm.begin_usage()
    try:
        res = pipeline.handle(req.message, emp, role, req.session_id)
    except Exception as e:  # noqa: BLE001  -> réponse sûre plutôt qu'une erreur 500
        log.exception("pipeline failure")
        error = f"{type(e).__name__}: {e}"[:500]
        res = {"answer": "Je ne peux pas répondre à cette question pour le moment.", "refused": False,
               "needs_clarification": False, "sources": [], "retrieved": [], "_route": "error"}

    usage = llm.end_usage()                       # tokens et modèles utilisés par CETTE question (coût)
    detail = dict(res.get("_latency_detail") or {})
    detail["llm"] = usage
    res["_latency_detail"] = detail
    res["_prompt_tokens"], res["_completion_tokens"] = usage["prompt_tokens"], usage["completion_tokens"]
    body = {k: v for k, v in res.items() if k in PUBLIC_KEYS}
    body["message_id"] = message_id
    latency_ms = round((time.perf_counter() - t0) * 1000)

    _safe(db.ensure_session, req.session_id, emp, role)
    _safe(db.save_message, {"message_id": message_id, "session_id": req.session_id, "employee_id": emp,
                            "question": req.message, "rewritten_question": body.get("rewritten_question"),
                            "answer": body.get("answer"), "route": res.get("_route"), "lang": res.get("_lang")})
    sr = body.get("sql_result") or {}
    _safe(db.log_interaction, {
        "message_id": message_id, "session_id": req.session_id, "employee_id": emp, "role": role,
        "question": req.message, "rewritten_question": body.get("rewritten_question"), "lang": res.get("_lang"),
        "route": res.get("_route"), "guard_decision": res.get("_guard_decision"),
        "retrieval_level": res.get("_retrieval_level"), "retrieved": body.get("retrieved"),
        "sql": body.get("sql"), "sql_ok": res.get("_sql_ok"), "sql_attempts": res.get("_sql_attempts"),
        "n_rows": len(sr.get("rows", [])) if isinstance(sr, dict) else None, "sources": body.get("sources"),
        "answer": body.get("answer"), "refused": body.get("refused"),
        "needs_clarification": body.get("needs_clarification"), "output_leak_blocked": res.get("_leak_blocked"),
        "latency_ms": latency_ms, "latency_detail": res.get("_latency_detail"),
        "prompt_tokens": res.get("_prompt_tokens"), "completion_tokens": res.get("_completion_tokens"),
        "error": error})
    return body


@app.post("/feedback")
def feedback(req: FeedbackRequest):
    role = req.user.role if req.user.role in config.VALID_ROLES else "employee"
    # Feedback -> connaissance (glossaire / règle), avec anti-empoisonnement et politique de confiance par rôle
    try:
        from solution.memory.feedback import process_feedback
        out = process_feedback(req.message_id, req.session_id, req.user.employee_id, role, req.rating,
                               req.correction)
    except Exception as e:  # noqa: BLE001 - un feedback ne doit jamais faire échouer l'API
        log.exception("feedback failure")
        out = {"status": "received", "decision": "error", "reason": type(e).__name__}
    return {"message_id": req.message_id, **out}
