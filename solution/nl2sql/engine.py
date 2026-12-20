"""Datrics Text2SQL — Phase 3 : génération, validation, exécution, auto-correction, réponse.

    from solution.nl2sql.engine import answer_sql
    res = answer_sql("Combien d'ETP y a-t-il dans la data ?", employee_id=13, role="hr_admin", lang="fr")

Mode "exemple"       : un exemple fiable a été trouvé -> le LLM l'adapte.
Mode "documentation" : pas d'exemple -> le LLM écrit le SQL à partir des fiches de tables.
Puis : validation AST (validate.py) -> exécution sécurisée (rôle chatbot_ro, vues secure)
       -> en cas d'erreur, l'erreur est renvoyée au LLM (2 corrections max) -> réponse en phrase.
"""
import time

import psycopg

from solution.api import config, db
from solution.common import llm
from solution.nl2sql import retrieval
from solution.nl2sql.validate import validate_sql

MAX_FIX = 2
SYSTEM = ("Tu écris des requêtes SQL PostgreSQL pour le SIRH de MedNumTrust. "
          "Tu réponds UNIQUEMENT avec un objet JSON {\"sql\": \"...\"}. "
          "Si la question porte sur une règle, une politique, un plafond ou une procédure qui n'est PAS stockée "
          "dans ces tables, réponds {\"sql\": \"\"} : n'invente jamais une valeur avec SELECT 'texte'.")


def schema_text(tables: list, kb) -> str:
    out = []
    for t in tables:
        d = kb.docs.get(t)
        if not d:
            continue
        cols = ", ".join(f"{c['name']} {c['type']}" + (f" -- {c['description'][:70]}" if c.get("description") else "")
                         for c in d["columns"])
        out.append(f"- {t}({cols})")
    return "\n".join(out)


def build_prompt(question: str, r, kb, role: str) -> str:
    parts = [f"Question : {question}", "",
             f"Date de référence : {config.REFERENCE_DATE} (« aujourd'hui », « cette année » = 2026). "
             "N'utilise JAMAIS CURRENT_DATE ni NOW() : écris la date '2026-12-01'.",
             f"Utilisateur connecté : son identifiant est donné par la fonction me() (rôle : {role}). "
             "Pour « je », « mon », « ma », « mes » : employee_id = me(). "
             "Pour « mon équipe » : employees.manager_id = me() (rapports directs actifs).", "",
             "Tables autorisées (vues déjà filtrées selon les droits ; n'utilise AUCUNE autre table) :",
             schema_text(r.tables, kb)]
    if r.rules:
        parts += ["", "Règles métier à respecter :"] + [f"- {rid} {txt}" for rid, txt in r.rules]
    if r.hints:
        parts += ["", "Valeurs repérées dans la question :"] + [f"- {h}" for h in r.hints]
    if r.glossary:
        parts += ["", "Glossaire de l'entreprise :"] + [f"- {t} : {d}" + (f" (SQL : {h})" if h else "")
                                                       for t, d, h in r.glossary]
    if r.example:
        parts += ["", "Exemple similaire (adapte-le à la question, ne le recopie pas aveuglément) :",
                  f"Q : {r.example['question']}", f"SQL : {r.example['sql']}"]
    parts += ["", "Contraintes : une seule requête SELECT ; colonnes explicites et nommées ; noms de colonnes exacts.",
              "Filtre « salariés actifs » (termination_date IS NULL) : UNIQUEMENT si la question porte sur "
              "l'effectif actuel, les salariés actifs ou « aujourd'hui ». Pour des ÉVÉNEMENTS d'une période passée "
              "(absences, congés, départs, recrutements, formations d'une année), compte TOUS les salariés concernés, "
              "y compris ceux partis depuis.",
              "Si la question demande « les N premiers / les N plus... », utilise ORDER BY ... LIMIT N.",
              "N'ajoute JAMAIS de filtre (année, période, site, statut...) que la question ne demande pas, même si "
              "l'exemple en contient un : sans période précisée, compte toutes les dates.",
              "Pour compter par groupe (« par département », « par site »...), n'affiche que les groupes concernés : "
              "jointure interne (JOIN), pas de LEFT JOIN ni de lignes à zéro, sauf si la question demande tous les groupes.",
              'Réponds en JSON : {"sql": "SELECT ..."}']
    return "\n".join(parts)


def _err(e: Exception) -> str:
    msg = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
    return msg[:300]


def answer_sql(question: str, employee_id: int, role: str, lang: str = "fr") -> dict:
    """Renvoie un dict au format pipeline (answer, sql, sql_result, refused, _xxx pour les logs)."""
    t0 = time.perf_counter()
    r = retrieval.retrieve(question)
    kb = retrieval.get_kb()
    out = {"_retrieval_level": r.level, "_route": "sql", "_sql_ok": False, "_sql_attempts": 0,
           "_tables": r.tables, "_latency_detail": {"retrieval_ms": r.timings.get("total_ms")}}
    if not r.tables:
        out.update(answer=None)
        return out
    allowed = set(r.tables) | {"team_salary_stats"}
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": build_prompt(question, r, kb, role)}]
    sql, cols, rows, last_err = None, None, None, None
    t1 = time.perf_counter()
    for attempt in range(MAX_FIX + 1):
        out["_sql_attempts"] = attempt + 1
        gen = llm.chat_json(messages, temperature=0.0, seed=attempt, max_tokens=500)
        raw = str(gen.get("sql") or "").strip()
        ok, sql_v, err = validate_sql(raw, allowed, role)
        if ok:
            try:
                cols, rows = db.run_secure_sql(sql_v, employee_id, role)
                sql = sql_v
                break
            except psycopg.Error as e:
                err = f"erreur PostgreSQL : {_err(e)}"
        elif err and (err.startswith("NO_TABLE") or (err == "requête vide" and attempt == 0)):
            out.update(answer=None, sql=None, _sql_error="hors_base")
            out["_latency_detail"]["generation_ms"] = round((time.perf_counter() - t1) * 1000)
            return out
        elif err and err.startswith("KANON"):
            out.update(answer=None, _kanon=True, sql=None)
            out["_latency_detail"]["generation_ms"] = round((time.perf_counter() - t1) * 1000)
            return out
        last_err = err
        messages += [{"role": "assistant", "content": raw or "(vide)"},
                     {"role": "user", "content": f"Cette requête est refusée ou a échoué : {err}. "
                                                 'Corrige-la. Réponds en JSON : {"sql": "..."}'}]
    out["_latency_detail"]["generation_ms"] = round((time.perf_counter() - t1) * 1000)
    if sql is None:
        out.update(answer=None, _sql_error=last_err)
        return out
    out.update(sql=sql, sql_result={"columns": cols, "rows": rows}, _sql_ok=True,
               answer=format_answer(cols, rows, lang))
    out["_latency_detail"]["nl2sql_total_ms"] = round((time.perf_counter() - t0) * 1000)
    return out


# --------------------------------------------------------------------------- réponse en phrase (sans LLM)
def fmt(v) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        v = round(v, 2)
        return str(int(v)) if v == int(v) else str(v)
    return str(v)


def format_answer(cols: list, rows: list, lang: str = "fr") -> str:
    en = lang == "en"
    if not rows:
        return "No record matches this request." if en else "Aucun enregistrement ne correspond à cette demande."
    if len(rows) == 1 and len(rows[0]) == 1:
        return (f"The answer is {fmt(rows[0][0])}." if en else f"La réponse est {fmt(rows[0][0])}.")
    if len(rows) == 1:
        pairs = ", ".join(f"{c} : {fmt(v)}" for c, v in zip(cols, rows[0]))
        return (f"Result: {pairs}." if en else f"Résultat : {pairs}.")
    shown = rows[:15]
    lines = [" · ".join(fmt(v) for v in row) for row in shown]
    head = (f"Here are the results ({len(rows)} rows, columns: {', '.join(cols)}):" if en else
            f"Voici les résultats ({len(rows)} lignes, colonnes : {', '.join(cols)}) :")
    more = (f"\n… and {len(rows) - 15} more rows." if en else f"\n… et {len(rows) - 15} autres lignes.") \
        if len(rows) > 15 else ""
    return head + "\n" + "\n".join(f"- {l}" for l in lines) + more
