"""Datrics Text2SQL — Phase 2 : recherche (exemples + documentation).

    from solution.nl2sql.retrieval import retrieve
    r = retrieve("Combien d'ETP y a-t-il dans la data ?")
    r.level, r.example, r.tables, r.rules

1) Recherche d'exemple, niveaux progressifs (on s'arrête au premier qui trouve) :
   L1 exact      : question identique (après normalisation de texte) à une question/paraphrase stockée
   L2 N_p95      : sim(N, N exemple)          >= P95 inter-groupes (seuil calibré à l'étape 4)
   L3 NM_p99     : sim(N+M, N+M exemple)      >= P99 inter-groupes
   L4 expanded   : candidats >= P01 intra-groupe, puis reranker cross-encoder (bge-reranker-v2-m3)
   sinon         : mode "documentation" (aucun exemple fiable)
2) Recherche de documentation (toujours) :
   requêtes multiples N / M / E (+ question brute), chacune filtrée sur une catégorie d'embedding
   (description / connected / entities / name) ; union + déduplication ;
   + tables détectées par les règles métier et l'entity_map ; + tables de l'exemple retenu ;
   + raffinement des tables par le LLM (mode documentation) ; + chemin de jointure garanti.
"""
import json
import os
import re
import time
import unicodedata
from collections import deque
from dataclasses import dataclass, field
from functools import lru_cache

import numpy as np
from rapidfuzz import fuzz

from solution.api import config, db
from solution.common import llm
from solution.nl2sql.values import link_values

RERANKER_MODEL = os.getenv("RERANKER_MODEL", "BAAI/bge-reranker-v2-m3")
RERANK_MIN = float(os.getenv("RERANK_MIN", "0.5"))      # score minimal (sigmoïde) pour accepter au niveau 4
CONSISTENCY_MIN = float(os.getenv("CONSISTENCY_MIN", "0.4"))  # Jaccard min. tables exemple / tables repérées
TOP_K_PER_QUERY = 4
EXTRA_JOINS = [("salary_grid", "job_positions")]         # job_positions.grade = salary_grid.grade

SYSTEM = ("Tu es un expert NL2SQL pour une base RH. Tu réponds UNIQUEMENT avec un objet JSON valide.")

# même vocabulaire de règles que l'entraînement (une seule source de vérité)
from solution.nl2sql.train_kb import RULE_KEYWORDS  # noqa: E402


def text_norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


# =========================================================================== chargement de la base de connaissances
class KB:
    def __init__(self):
        with db.app_conn() as con:
            ex = con.execute("""SELECT example_id, question, sql, normalized, main_clause, entities, data_sources,
                                       operations FROM nl2sql.examples WHERE status = 'active'
                                ORDER BY example_id""").fetchall()
            embs = con.execute("""SELECT ee.example_id, ee.kind, ee.text, ee.embedding::text
                                  FROM nl2sql.example_embeddings ee JOIN nl2sql.examples e USING (example_id)
                                  WHERE e.status = 'active'""").fetchall()
            docs = con.execute("""SELECT table_name, summary, purpose, dependencies_thoughts, keys, connected_tables,
                                         columns, strong_entities FROM nl2sql.table_docs""").fetchall()
            tembs = con.execute("SELECT table_name, kind, embedding::text FROM nl2sql.table_embeddings").fetchall()
            self.thresholds = dict(con.execute("SELECT name, value FROM nl2sql.thresholds").fetchall())
            self.rules = con.execute("SELECT rule_id, text, tables FROM nl2sql.rules WHERE status = 'active' "
                                     "ORDER BY length(rule_id), rule_id").fetchall()
            self.glossary = con.execute("SELECT term, definition, sql_hint FROM nl2sql.glossary "
                                        "WHERE status = 'active'").fetchall()
            self.entity_map = con.execute("SELECT entity, level, table_name, support FROM nl2sql.entity_map").fetchall()

        self.examples = {r[0]: {"id": r[0], "question": r[1], "sql": r[2], "normalized": r[3], "main_clause": r[4],
                                "entities": _j(r[5]), "data_sources": _j(r[6]), "operations": _j(r[7])} for r in ex}
        self.ex_vecs = {}                         # kind -> (ids, texts, matrix)
        by_kind = {}
        for ex_id, kind, txt, vec in embs:
            by_kind.setdefault(kind, []).append((ex_id, txt, llm.from_pg(vec)))
        for kind, rows in by_kind.items():
            self.ex_vecs[kind] = ([r[0] for r in rows], [r[1] for r in rows], np.stack([r[2] for r in rows]))
        self.exact = {}                           # texte normalisé -> example_id
        for kind in ("question", "paraphrase"):
            for ex_id, txt in zip(*self.ex_vecs.get(kind, ([], [], None))[:2]):
                self.exact[text_norm(txt)] = ex_id
        self.docs = {r[0]: {"table_name": r[0], "summary": r[1], "purpose": r[2], "dependencies_thoughts": r[3],
                            "keys": _j(r[4]), "connected_tables": _j(r[5]), "columns": _j(r[6]),
                            "strong_entities": _j(r[7])} for r in docs}
        tb = {}
        for t, kind, vec in tembs:
            tb.setdefault(kind, []).append((t, llm.from_pg(vec)))
        self.tab_vecs = {k: ([r[0] for r in v], np.stack([r[1] for r in v])) for k, v in tb.items()}


def _j(v):
    return json.loads(v) if isinstance(v, str) else (v if v is not None else [])


_kb = None


def load_glossary():
    try:
        with db.app_conn() as con:
            return con.execute("SELECT term, definition, sql_hint FROM nl2sql.glossary WHERE status = 'active'").fetchall()
    except Exception:  # noqa: BLE001
        return None


def get_kb(reload=False) -> KB:
    global _kb
    if _kb is None or reload:
        _kb = KB()
    return _kb


# =========================================================================== analyse de la question (N, E, M)
def analyze(question: str) -> dict:
    """Même consigne de normalisation qu'à l'entraînement (cohérence des embeddings N)."""
    prompt = f"""DECOMPOSE
Question : {question}

Réponds en JSON avec exactement ces clés :
- "normalized_question" : la question réécrite en français, en minuscules, forme canonique, où les valeurs
  concrètes sont remplacées par des marqueurs : <annee>, <date>, <site>, <ville>, <personne>,
  <code_salarie>, <departement>, <nombre>, <statut> ;
- "entities" : les entités métier citées (liste) ;
- "main_clause" : l'intention principale seule (ce que l'on compte, calcule ou liste), sans filtres."""
    out = llm.chat_json([{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
                        temperature=0.0, seed=0, max_tokens=200, model=config.LLM_FAST_MODEL)
    ents = out.get("entities", [])
    ents = [text_norm(e) for e in (ents if isinstance(ents, list) else [ents]) if text_norm(str(e))]
    return {"normalized": str(out.get("normalized_question") or question).strip().lower(),
            "entities": ents, "main_clause": str(out.get("main_clause") or "").strip()}


# =========================================================================== reranker
@lru_cache(maxsize=1)
def _reranker():
    from sentence_transformers import CrossEncoder
    return CrossEncoder(RERANKER_MODEL, max_length=512)


def rerank(query: str, candidates: list[str]) -> list[float]:
    if not candidates:
        return []
    if llm.MOCK:
        q = llm.embed([query])[0]
        return (llm.embed(candidates) @ q).tolist()
    scores = _reranker().predict([(query, c) for c in candidates])
    scores = np.asarray(scores, dtype=float)
    if scores.min() < 0 or scores.max() > 1:              # logits -> probabilité
        scores = 1 / (1 + np.exp(-scores))
    return scores.tolist()


# =========================================================================== résultat
@dataclass
class Retrieval:
    question: str
    level: str = "doc_driven"                 # exact / N_p95 / NM_p99 / expanded / doc_driven
    mode: str = "documentation"               # example / documentation
    example: dict | None = None
    example_score: float | None = None
    rerank_score: float | None = None
    neighbors: list = field(default_factory=list)      # exemples proches (pour indice éventuel)
    analysis: dict = field(default_factory=dict)
    doc_candidates: list = field(default_factory=list)  # [(table, score, raisons)]
    tables: list = field(default_factory=list)          # tables finales retenues
    rules: list = field(default_factory=list)            # [(rule_id, texte)]
    glossary: list = field(default_factory=list)         # [(terme, définition, sql_hint)]
    hints: list = field(default_factory=list)            # filtres repérés par liaison des valeurs
    timings: dict = field(default_factory=dict)
    reranked: list = field(default_factory=list)         # niveau 4 : [(example_id, emb_score, rerank_score)]
    rejected_example: dict | None = None                 # exemple écarté par le contrôle de cohérence


def _best(kind, vec, kb):
    if kind not in kb.ex_vecs:
        return None, -1.0
    ids, _, m = kb.ex_vecs[kind]
    s = m @ vec
    i = int(np.argmax(s))
    return ids[i], float(s[i])


def _per_example_max(vecs: dict, kb) -> dict:
    """max de similarité par exemple, toutes catégories confondues (pour le niveau 4)."""
    best = {}
    for kind, qv in vecs.items():
        if kind not in kb.ex_vecs:
            continue
        ids, _, m = kb.ex_vecs[kind]
        for ex_id, s in zip(ids, (m @ qv).tolist()):
            best[ex_id] = max(best.get(ex_id, -1.0), s)
    return best


# =========================================================================== recherche
def retrieve(question: str, refine_tables: bool | None = None, use_reranker: bool = True) -> Retrieval:
    kb = get_kb()
    th = kb.thresholds
    r = Retrieval(question=question)
    t0 = time.perf_counter()

    # ---------------- L1 : correspondance exacte (sans LLM)
    ex_id = kb.exact.get(text_norm(question))
    if ex_id:
        r.level, r.example, r.example_score = "exact", kb.examples[ex_id], 1.0

    # ---------------- liaison des valeurs (sans LLM)
    linked = link_values(question)
    r.hints = linked["hints"]

    # ---------------- analyse N / E / M (1 appel LLM court ; inutile si la question est déjà connue)
    t1 = time.perf_counter()
    if r.example:
        ex = r.example
        r.analysis = {"normalized": ex["normalized"], "entities": ex["entities"], "main_clause": ex["main_clause"]}
    else:
        r.analysis = analyze(question)
    r.timings["analyze_ms"] = round((time.perf_counter() - t1) * 1000)
    a = r.analysis
    nm_text = f"{a['normalized']} | {a['main_clause']}"
    t2 = time.perf_counter()
    q_vec, n_vec, nm_vec, m_vec, e_vec = llm.embed([question, a["normalized"], nm_text, a["main_clause"] or a["normalized"],
                                                    ", ".join(a["entities"]) or a["normalized"]])
    r.timings["embed_ms"] = round((time.perf_counter() - t2) * 1000)

    # voisins (toujours calculés, utiles pour le rapport et comme indices)
    allmax = _per_example_max({"question": q_vec, "paraphrase": q_vec, "normalized": n_vec, "norm_main": nm_vec}, kb)
    r.neighbors = sorted(allmax.items(), key=lambda x: -x[1])[:3]

    if not r.example:
        # ---------------- L2 : question normalisée
        ex_id, s = _best("normalized", n_vec, kb)
        if ex_id and s >= th.get("p95_inter_N", 1.1):
            r.level, r.example, r.example_score = "N_p95", kb.examples[ex_id], s
    if not r.example:
        # ---------------- L3 : normalisée + clause principale
        ex_id, s = _best("norm_main", nm_vec, kb)
        if ex_id and s >= th.get("p99_inter_NM", 1.1):
            r.level, r.example, r.example_score = "NM_p99", kb.examples[ex_id], s
    if not r.example:
        # ---------------- L4 : ensemble élargi + reranker
        cands = [(i, s) for i, s in allmax.items() if s >= th.get("p01_intra", 1.1)]
        cands = sorted(cands, key=lambda x: -x[1])[:5]
        if cands:
            t3 = time.perf_counter()
            if use_reranker:
                rs = rerank(question, [kb.examples[i]["question"] for i, _ in cands])
            else:
                rs = [s for _, s in cands]
            r.timings["rerank_ms"] = round((time.perf_counter() - t3) * 1000)
            r.reranked = [(i, s, float(x)) for (i, s), x in zip(cands, rs)]
            i_best = int(np.argmax(rs))
            if rs[i_best] >= (RERANK_MIN if use_reranker else th.get("p01_intra", 1.1)):
                ex_id = cands[i_best][0]
                r.level, r.example = "expanded", kb.examples[ex_id]
                r.example_score, r.rerank_score = cands[i_best][1], float(rs[i_best])
    # ---------------- contrôle de cohérence (amélioration de Datrics) :
    # un exemple proche en surface mais portant sur d'autres tables est un « faux ami » -> écarté
    forced = [t for t in linked["tables"] if t in kb.docs]
    if r.example and forced and r.level != "exact":
        ex_t = set(r.example["data_sources"].get("tables", []))
        j = len(ex_t & set(forced)) / len(ex_t | set(forced))
        if j < CONSISTENCY_MIN:
            r.rejected_example = {"question": r.example["question"], "level": r.level, "jaccard": round(j, 2)}
            r.example, r.level, r.example_score, r.rerank_score = None, "doc_driven", None, None
    r.mode = "example" if r.example else "documentation"

    # ---------------- documentation : requêtes multiples filtrées par catégorie
    t4 = time.perf_counter()
    queries = {"N->description": (n_vec, "description"), "M->description": (m_vec, "description"),
               "M->connected": (m_vec, "connected"), "E->entities": (e_vec, "entities"),
               "Q->name": (q_vec, "name"), "Q->description": (q_vec, "description")}
    scores, reasons = {}, {}
    for qname, (vec, kind) in queries.items():
        if kind not in kb.tab_vecs:
            continue
        names, m = kb.tab_vecs[kind]
        sims = m @ vec
        for idx in np.argsort(-sims)[:TOP_K_PER_QUERY]:
            t = names[idx]
            scores[t] = max(scores.get(t, -1.0), float(sims[idx]))
            reasons.setdefault(t, []).append(qname)
    # tables détectées par les règles métier (mots-clés) et l'entity_map
    qn = text_norm(question + " " + " ".join(a["entities"]))
    for pat, ts in RULE_KEYWORDS.items():
        if re.search(pat, qn, re.I):
            for t in ts:
                reasons.setdefault(t, []).append("rule_keyword")
                scores.setdefault(t, 0.0)
    for ent, level, t, sup in kb.entity_map:
        if level == "major" and len(ent) > 3 and any(fuzz.ratio(ent, e) >= 90 for e in a["entities"]):
            reasons.setdefault(t, []).append("entity_map")
            scores.setdefault(t, 0.0)
    for t in linked["tables"]:
        reasons.setdefault(t, []).append("value_link")
        scores.setdefault(t, 0.9)
    # glossaire (termes appris par feedback) : relu à chaque question -> un terme appris ou retiré
    # est pris en compte immédiatement, dans toutes les sessions et tous les processus
    fresh = load_glossary()
    if fresh is not None:              # liste vide = glossaire vidé (≠ base injoignable, qui renvoie None)
        kb.glossary = fresh
    r.glossary = [g for g in kb.glossary if text_norm(g[0]) in qn or text_norm(g[0]).rstrip("s") in qn]
    if r.example:
        for t in r.example["data_sources"].get("tables", []):
            reasons.setdefault(t, []).append("example")
            scores.setdefault(t, 1.0)
    r.doc_candidates = sorted(((t, round(s, 3), sorted(set(reasons[t]))) for t, s in scores.items()
                               if t in kb.docs), key=lambda x: -x[1])
    r.timings["doc_search_ms"] = round((time.perf_counter() - t4) * 1000)

    # ---------------- sélection finale des tables
    # tables repérées par les valeurs = source principale ; l'exemple ne sert que si rien n'est repéré ;
    # le LLM ne choisit les tables que s'il n'y a ni valeurs repérées ni exemple
    ex_tables = r.example["data_sources"].get("tables", []) if r.example else []
    refine = (not forced and not ex_tables) if refine_tables is None else refine_tables
    if refine:
        t5 = time.perf_counter()
        tables = list(dict.fromkeys(forced + refine_with_llm(question, r.doc_candidates, kb)))
        r.timings["refine_ms"] = round((time.perf_counter() - t5) * 1000)
    else:
        tables = forced or ex_tables or [c[0] for c in r.doc_candidates[:1]]
    r.tables = connect(tables, kb)
    r.rules = [(rid, txt) for rid, txt, ts in kb.rules if set(_j(ts)) & set(r.tables)]
    r.timings["total_ms"] = round((time.perf_counter() - t0) * 1000)
    return r


def refine_with_llm(question: str, candidates: list, kb: KB) -> list:
    """Le LLM choisit, parmi les candidats, le plus petit ensemble de tables suffisant."""
    cand = [c[0] for c in candidates[:8]]
    if not cand:
        return []
    desc = "\n".join(f"- {t} : {kb.docs[t]['summary']} Colonnes : "
                     f"{', '.join(c['name'] for c in kb.docs[t]['columns'])}" for t in cand)
    prompt = f"""Question : {question}

Tables candidates :
{desc}

Choisis le PLUS PETIT ensemble de tables nécessaire pour écrire la requête SQL (jointures comprises).
JSON attendu : {{"tables": ["..."]}}"""
    out = llm.chat_json([{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
                        temperature=0.0, seed=0, max_tokens=120, model=config.LLM_FAST_MODEL)
    picked = [t for t in out.get("tables", []) if t in cand] if isinstance(out.get("tables"), list) else []
    return picked or cand[:3]


def connect(tables: list, kb: KB) -> list:
    """Ajoute le minimum de tables intermédiaires pour que toutes soient joignables.
    Chaque nouvelle table est reliée au groupe DÉJÀ formé (BFS multi-sources), pas seulement à la 1re."""
    tables = [t for t in dict.fromkeys(tables) if t in kb.docs]
    if len(tables) < 2:
        return tables
    graph = {t: set(d["connected_tables"]) for t, d in kb.docs.items()}
    for x, y in EXTRA_JOINS:                         # liens métier non déclarés en clé étrangère
        graph.setdefault(x, set()).add(y)
        graph.setdefault(y, set()).add(x)
    group = {tables[0]}
    for target in tables[1:]:
        if target in group:
            continue
        prev, q, seen = {}, deque(group), set(group)
        found = False
        while q and not found:
            u = q.popleft()
            for v in sorted(graph.get(u, ())):
                if v in seen or v not in kb.docs:
                    continue
                seen.add(v)
                prev[v] = u
                if v == target:
                    found = True
                    break
                q.append(v)
        node = target
        while node in prev and node not in group:
            group.add(node)
            node = prev[node]
        group.add(target)
    return tables + sorted(group - set(tables))
