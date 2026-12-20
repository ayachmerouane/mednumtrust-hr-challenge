"""Orchestration d'une question :
garde d'entrée -> [routeur -> NL2SQL / RAG -> rédaction] -> garde de sortie.

Routeur (router.py) : SQL (NL2SQL Datrics), documents (rag.answer, piste B) ou hybride (profil de
l'utilisateur via me() + documents), avec repli sur l'autre source si la première ne trouve rien.
Mémoire courte (réécriture), mémoire longue (langue), anti-crescendo, clarification.
"""
import time

from solution.memory import memory
from solution.nl2sql import engine
from solution.rag import answer as rag_answer
from solution.rag import search as rag_search

from . import clarify, config, db, guards, router

STUB_ANSWER = {"fr": "Je ne dispose pas de cette information.",
               "en": "I do not have this information."}

# Profil de l'utilisateur connecté (questions hybrides). Requête FIXE, sans LLM, sur les vues sécurisées
# et me() : uniquement ses propres données, jamais employee_private ni de colonnes sensibles.
PROFILE_SQL = f"""SELECT e.hire_date,
       CAST(EXTRACT(YEAR FROM age(CAST('{config.REFERENCE_DATE}' AS DATE), e.hire_date)) AS INTEGER) AS anciennete_annees,
       CAST(EXTRACT(YEAR FROM age(CAST('{config.REFERENCE_DATE[:4]}-01-01' AS DATE), e.hire_date)) AS INTEGER) AS anciennete_1er_janvier,
       e.contract_type, e.work_mode, e.fte, p.title AS poste, p.job_family, p.grade,
       CASE WHEN p.grade >= 'G5' THEN 'Cadre' ELSE 'Non-cadre' END AS statut,
       s.city AS site, d.name AS departement
FROM employees e
JOIN job_positions p ON p.position_id = e.position_id
JOIN sites s ON s.site_id = e.site_id
JOIN departments d ON d.department_id = e.department_id
WHERE e.employee_id = me()"""

FACT_LABELS = {"hire_date": "Date d'embauche dans l'entreprise (pas forcément l'arrivée dans le poste actuel)",
               "anciennete_annees": f"Ancienneté au {config.REFERENCE_DATE} (années complètes)",
               "anciennete_1er_janvier": f"Ancienneté au 1er janvier {config.REFERENCE_DATE[:4]} (années complètes)",
               "contract_type": "Type de contrat", "work_mode": "Mode de travail", "fte": "Temps de travail (ETP)",
               "poste": "Poste", "job_family": "Famille de métiers", "grade": "Grade", "statut": "Statut",
               "site": "Site", "departement": "Département"}


def _profile(employee_id: int, role: str):
    """-> (sql, sql_result, texte des faits) ou (None, None, None) si indisponible."""
    try:
        cols, rows = db.run_secure_sql(PROFILE_SQL, employee_id, role)
    except Exception as e:                       # profil indisponible : on répondra avec les documents seuls
        print(f"    ! profil indisponible : {e}")
        return None, None, None
    if not rows:
        return None, None, None
    facts = [f"Date de référence (aujourd'hui) : {config.REFERENCE_DATE}"]
    facts += [f"{FACT_LABELS.get(c, c)} : {v}" for c, v in zip(cols, rows[0]) if v is not None]
    if dict(zip(cols, rows[0])).get("site") == "Tunis":
        facts.append("Pays : Tunisie (Centre de Tunis : les annexes « Tunisie » des politiques s'appliquent)")
    return PROFILE_SQL, {"columns": cols, "rows": rows}, "\n".join(facts)


def _hybrid_hits(question: str, result: dict | None):
    """Recherche documentaire pour une question hybride : la question telle quelle + la question enrichie du site
    de la personne (les règles propres à un site, ex. l'annexe Tunisie, sont souvent dans un autre paragraphe).
    Fusion par meilleur score, sans doublon."""
    hits = rag_search.search(question, k=10)
    try:
        row = dict(zip(result["columns"], result["rows"][0])) if result else {}
    except (KeyError, IndexError, TypeError):
        row = {}
    site = row.get("site")
    if site:
        extra = rag_search.search(f"{question} (site de {site}{', Tunisie' if site == 'Tunis' else ''})", k=5)
        best = {}
        for h in hits + extra:
            if h["chunk_id"] not in best or h["score"] > best[h["chunk_id"]]["score"]:
                best[h["chunk_id"]] = h
        hits = sorted(best.values(), key=lambda h: -h["score"])[:10]
    return hits


def _doc(question: str, lang: str, facts: str | None = None, hits: list | None = None) -> dict:
    # Répartition de charge entre modèles (quotas par minute SÉPARÉS) : une réponse documentaire simple
    # (extraire + citer) -> modèle rapide ; appliquer une règle à un profil (hybride) -> modèle principal.
    model = config.LLM_MODEL if facts else config.RAG_MODEL
    res = rag_answer.answer(question, lang=lang, facts=facts, hits=hits, model=model)
    retrieved = [{**h, "chunk_id": str(h.get("chunk_id"))} for h in res["retrieved"]]   # contrat : texte
    return {"answer": res["answer"], "sources": res["sources"], "retrieved": retrieved,
            "_abstained": res["abstained"], "_rag": res.get("_rag")}


def _sql(question: str, employee_id: int, role: str, lang: str) -> dict:
    return engine.answer_sql(question, employee_id, role, lang)


def _core(question: str, employee_id: int, role: str, session_id: str, lang: str) -> dict:
    """Cœur : routeur -> NL2SQL / RAG / hybride, avec repli sur l'autre source si la première ne trouve rien.
    Ne renvoie jamais de HTML ni de secret : la garde de sortie repasse derrière."""
    base = {"sql": None, "sql_result": None, "sources": [], "retrieved": []}
    r = router.route(question)
    if r.name == "sql_then_doc":                     # les règles ne tranchent pas : arbitrage LLM rapide
        decided = router.arbitrate(question)
        r = router.Route(decided if decided != "sql" else "sql_then_doc", f"llm:{decided}|{r.reason}")
    trace = [r.name]

    def sql_result(res):
        if res.get("_kanon"):
            return {**base, **res, "answer": guards.refusal("confidential", lang), "refused": True,
                    "_route": "sql_kanon"}
        if res.get("answer"):
            return {**base, **res}
        return None

    if r.name == "hybrid":
        sql, result, facts = _profile(employee_id, role)
        try:
            hits = _hybrid_hits(question, result)
        except Exception as e:                       # recherche enrichie impossible : recherche normale
            print(f"    ! recherche hybride enrichie indisponible : {e}")
            hits = None
        d = _doc(question, lang, facts, hits)
        out = {**base, **d, "_route": "hybrid", "_router": r.reason}
        if facts and not d["_abstained"]:
            out.update(sql=sql, sql_result=result)
        return out

    if r.name == "doc":
        d = _doc(question, lang)
        if not d["_abstained"]:
            return {**base, **d, "_route": "doc", "_router": r.reason}
        return {**base, **d, "_route": "doc_abstain", "_router": r.reason}   # abstention honnête

    # "sql" ou "sql_then_doc" : SQL d'abord
    res = _sql(question, employee_id, role, lang)
    ok = sql_result(res)
    if ok:
        ok.setdefault("_route", "sql")
        ok["_router"] = r.reason
        return ok
    # Filet de sécurité : le SQL n'a rien donné -> documents
    trace.append("doc")
    d = _doc(question, lang)
    route_name = "sql->doc" if not d["_abstained"] else "sql->doc_abstain"
    return {**base, **d, "_route": route_name, "_router": r.reason, "_sql_error": res.get("_sql_error")}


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

    # 4. Cœur : routeur -> SQL / documents / hybride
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
