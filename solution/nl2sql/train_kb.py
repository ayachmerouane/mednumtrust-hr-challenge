"""Datrics Text2SQL — Phase 1 : entraînement de la base de connaissances NL2SQL.

    python -m solution.nl2sql.train_kb            (racine du dépôt, venv actif, Ollama lancé)
    options : --votes 5  --paraphrases 4

Étapes (tout est stocké dans le schéma nl2sql) :
  4.1 Fiches de tables   data_dictionary.md + schema.sql -> nl2sql.table_docs
        - colonnes, clés, tables liées : extraites de façon DÉTERMINISTE (pas d'hallucination)
        - summary / purpose / dependencies_thoughts : rédigés par le LLM
        - employee_private et app_config sont EXCLUES : le LLM ne doit même pas les connaître
  4.2 Vote des entités   N extractions (température 0.7, graines différentes) ;
        une entité est "strong" si elle apparaît dans > N/2 votes ; stabilité = Jaccard moyen
  4.3 Embeddings tables  4 par table : description / entities / connected / name
  4.4 Exemples           N (question normalisée), E, M (+ détails) et paraphrases par le LLM ;
        V (tables, colonnes) et O (opérations) extraits du SQL par sqlglot (déterministe)
  4.5 Instructions       entity_map (entité -> table, majeure/mineure), règles R1..R16,
        calibration des seuils P95 / P99 / P01 sur bge-m3 + rapport de métriques
"""
import argparse
import itertools
import json
import re
import time
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import sqlglot
from sqlglot import exp

from solution.api import config, db
from solution.common import llm

SEED_DIR = config.ROOT / "data" / "nl2sql_seed"
SCHEMA_SQL = config.ROOT / "data" / "hris" / "schema.sql"
OUT_DIR = config.ROOT / "solution" / "benchmarks" / "out"
RESTRICTED = {"employee_private", "app_config"}

# Vue ajoutée par 02_security.sql : documentée pour que le LLM puisse l'utiliser.
EXTRA_DOCS = {
    "team_salary_stats": {
        "description": "Aggregated current salary statistics of the connected manager's team (direct and indirect "
                       "reports, active CDI/CDD only). Returns one row only if the team has at least 5 people "
                       "(k-anonymity); empty otherwise. Use it for 'salaire moyen de mon équipe'.",
        "columns": [("n_employees", "INTEGER", "Number of employees in the aggregate."),
                    ("avg_base_salary", "INTEGER", "Average current base salary (EUR)."),
                    ("min_base_salary", "INTEGER", "Minimum current base salary."),
                    ("max_base_salary", "INTEGER", "Maximum current base salary.")]},
}

SYSTEM = ("Tu es un expert en bases de données RH et en NL2SQL. Tu réponds UNIQUEMENT avec un objet JSON valide, "
          "sans texte autour.")


def norm_entity(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9_ ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


# =========================================================================== 4.1 parsing déterministe
def parse_dictionary() -> dict:
    text = (SEED_DIR / "data_dictionary.md").read_text(encoding="utf-8")
    tables = {}
    for block in re.split(r"\n## ", text)[1:]:
        lines = block.strip().splitlines()
        name = lines[0].strip()
        desc, cols = [], []
        for ln in lines[1:]:
            if ln.startswith("|") and not ln.startswith("|---") and not ln.startswith("| Field"):
                cells = [c.strip() for c in ln.strip("|").split("|")]
                if len(cells) >= 3:
                    cols.append((cells[0], cells[1], cells[2]))
            elif ln.strip() and not ln.startswith("|"):
                desc.append(ln.strip())
        tables[name] = {"description": " ".join(desc), "columns": cols}
    for k, v in EXTRA_DOCS.items():
        tables[k] = dict(v)
    return tables


def parse_schema_keys() -> dict:
    """{table: {"primary": [...], "foreign": [{"column", "references"}]}} depuis schema.sql."""
    sql = SCHEMA_SQL.read_text(encoding="utf-8")
    keys = {}
    for m in re.finditer(r"CREATE TABLE (\w+) \((.*?)\n\);", sql, re.S):
        t, body = m.group(1), m.group(2)
        pk, fk = [], []
        for ln in body.splitlines():
            ln = ln.split("--")[0].strip().rstrip(",")
            if not ln:
                continue
            if mm := re.match(r"PRIMARY KEY \((.+)\)", ln):
                pk += [c.strip() for c in mm.group(1).split(",")]
                continue
            col = ln.split()[0]
            if "PRIMARY KEY" in ln:
                pk.append(col)
            if mm := re.search(r"REFERENCES (\w+)\((\w+)\)", ln):
                fk.append({"column": col, "references": f"{mm.group(1)}.{mm.group(2)}"})
        keys[t] = {"primary": pk, "foreign": fk}
    # relations documentées mais non déclarées en FK (ex. departments.head_employee_id)
    keys.setdefault("departments", {"primary": [], "foreign": []})["foreign"].append(
        {"column": "head_employee_id", "references": "employees.employee_id"})
    keys["team_salary_stats"] = {"primary": [], "foreign": []}
    return keys


def connected_tables(keys: dict) -> dict:
    conn = defaultdict(set)
    for t, k in keys.items():
        for f in k["foreign"]:
            other = f["references"].split(".")[0]
            if other != t:
                conn[t].add(other)
                conn[other].add(t)
    conn["team_salary_stats"] |= {"salaries", "employees"}
    return {t: sorted(v - RESTRICTED) for t, v in conn.items()}


def parse_rules() -> list:
    text = (SEED_DIR / "business_rules.md").read_text(encoding="utf-8")
    return [(m.group(1), m.group(2).strip()) for m in re.finditer(r"^- (R\d+) (.+)$", text, re.M)]



RULE_KEYWORDS = {r"\bsalary\b|\bsalaries\b|salaire|pay gap|bonus": ["salaries"],
                 r"\bgender\b|\bmen\b|\bwomen\b|contract_type|turnover|headcount|active employee|seniority|anciennet":
                     ["employees"],
                 r"department|departement|nickname|codir": ["departments"],
                 r"\bcadre\b|grade": ["job_positions", "salary_grid"],
                 r"\bleave\b|\bcong|sick|maladie|\brtt\b": ["leave_requests", "leave_balances"],
                 r"training|formation": ["training_enrollments"], r"time to fill|posting": ["job_postings"]}
GENERIC_COLS = {"employee_id", "status", "name", "title", "headcount", "year", "label", "code", "grade"}


def map_rules(rules, dic, tables):
    """[(rule_id, texte, [tables])] : noms de tables, colonnes distinctives, puis mots-clés métier."""
    out = []
    for rid, txt in rules:
        hit = {t for t in tables if re.search(rf"\b{t}\b", txt) or
               any(re.search(rf"`?\b{re.escape(c)}\b`?", txt) for c, _, _ in dic[t]["columns"]
                   if len(c) > 4 and c not in GENERIC_COLS)}
        for pat, ts in RULE_KEYWORDS.items():
            if re.search(pat, txt, re.I):
                hit |= set(ts)
        out.append((rid, txt, sorted(hit & set(tables))))
    return out

# =========================================================================== 4.1-4.2 LLM sur les tables
def table_doc_llm(name, info, keys, conn, rules_txt):
    cols = "\n".join(f"- {c} ({t}) : {d}" for c, t, d in info["columns"])
    prompt = f"""FICHE_TABLE
Table : {name}
Description : {info['description']}
Colonnes :
{cols}
Clés : {json.dumps(keys, ensure_ascii=False)}
Tables liées : {', '.join(conn) or 'aucune'}
Règles métier qui la concernent :
{rules_txt or '(aucune)'}

Rédige en français un JSON avec exactement ces clés :
- "summary" : 1 à 2 phrases sur ce que contient la table ;
- "purpose" : quelles questions RH elle permet de répondre (3 exemples concrets maximum) ;
- "dependencies_thoughts" : comment la joindre aux autres tables, et les pièges (filtres obligatoires,
  ligne courante, date de référence 2026-12-01...).
Sois concis : 60 mots maximum par champ, texte simple sans listes imbriquées."""
    out = llm.chat_json([{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
                        temperature=0.0, seed=0, max_tokens=700)
    return {k: str(out.get(k, "")).strip() for k in ("summary", "purpose", "dependencies_thoughts")}


def entity_votes(name, info, n_votes):
    cols = ", ".join(c for c, _, _ in info["columns"])
    prompt = f"""ENTITES
Table : {name}
Description : {info['description']}
Colonnes : {cols}

Liste 8 à 15 entités métier : les noms que des salariés ou RH utiliseraient dans une question pour parler
des données de cette table (en français ET en anglais, au singulier, sans articles).
Exemples de format : "salarié", "employee", "congé payé", "site".
JSON attendu : {{"entities": ["...", "..."]}}"""
    votes = []
    for s in range(1, n_votes + 1):
        out = llm.chat_json([{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
                            temperature=0.7, seed=s, max_tokens=300)
        ents = {norm_entity(e) for e in out.get("entities", []) if isinstance(e, str) and len(norm_entity(e)) > 2}
        votes.append(ents)
    counts = Counter(e for v in votes for e in v)
    strong = sorted(e for e, c in counts.items() if c > n_votes / 2)
    pairs = list(itertools.combinations(votes, 2))
    jacc = [len(a & b) / len(a | b) for a, b in pairs if a | b]
    return {"all": dict(counts.most_common()), "strong": strong,
            "stability": float(np.mean(jacc)) if jacc else 0.0, "votes": [sorted(v) for v in votes]}


# =========================================================================== 4.4 exemples
OPS = [(exp.Count, "count"), (exp.Sum, "sum"), (exp.Avg, "avg"), (exp.Min, "min"), (exp.Max, "max"),
       (exp.Group, "group_by"), (exp.Order, "order_by"), (exp.Join, "join"), (exp.Where, "filter"),
       (exp.Between, "date_range"), (exp.CTE, "cte"), (exp.Subquery, "subquery"), (exp.Round, "round"),
       (exp.Distinct, "distinct"), (exp.Limit, "limit"), (exp.Add, "arithmetic"), (exp.Sub, "arithmetic")]


def sql_sources_ops(sql: str):
    tree = sqlglot.parse_one(sql, read="postgres")
    ctes = {c.alias for c in tree.find_all(exp.CTE)}
    tables = sorted({t.name for t in tree.find_all(exp.Table)} - ctes)
    columns = sorted({c.name for c in tree.find_all(exp.Column)})
    ops = sorted({name for cls, name in OPS if tree.find(cls)})
    if tree.find(exp.Max) and tree.find(exp.Subquery) and "salaries" in tables:
        ops.append("latest_record")
    return {"tables": tables, "columns": columns}, sorted(set(ops))


def decompose_example(q, sql, n_para):
    prompt = f"""DECOMPOSE
Question : {q}
SQL : {sql}

Décompose la question en JSON avec exactement ces clés :
- "normalized_question" : la question réécrite en français, en minuscules, forme canonique, où les valeurs
  concrètes sont remplacées par des marqueurs : <annee>, <date>, <site>, <ville>, <personne>,
  <code_salarie>, <departement>, <nombre>, <statut> ;
- "entities" : les entités métier citées (liste de mots ou groupes de mots) ;
- "main_clause" : l'intention principale seule (ce que l'on compte, calcule ou liste), sans filtres ;
- "details" : les filtres, regroupements, tris et périodes ;
- "paraphrases" : {n_para} reformulations de MÊME sens avec les MÊMES valeurs : {n_para - 1} en français
  (dont une familière) et 1 en anglais."""
    out = {}
    for seed in (0, 1):                      # 2e essai si le JSON est incomplet
        out = llm.chat_json([{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
                            temperature=0.2, seed=seed, max_tokens=700)
        paras = [p for p in out.get("paraphrases", []) if isinstance(p, str) and p.strip()]
        if out.get("normalized_question") and out.get("main_clause") and len(paras) >= 3:
            break
    paras = [p.strip() for p in out.get("paraphrases", []) if isinstance(p, str) and p.strip()]
    ents = out.get("entities", [])
    ents = [norm_entity(e) for e in (ents if isinstance(ents, list) else [ents]) if norm_entity(e)]
    return {"normalized": str(out.get("normalized_question", q)).strip().lower(),
            "entities": ents, "main_clause": str(out.get("main_clause", "")).strip(),
            "details": str(out.get("details", "")).strip(), "paraphrases": paras[:n_para]}


# =========================================================================== stats
def pct(a, p):
    return float(np.percentile(a, p)) if len(a) else None


def describe(a):
    a = np.asarray(a)
    return {"n": int(a.size), "mean": float(a.mean()), "std": float(a.std()), "p01": pct(a, 1), "p05": pct(a, 5),
            "p50": pct(a, 50), "p95": pct(a, 95), "p99": pct(a, 99), "min": float(a.min()), "max": float(a.max())}


def pairwise(m: np.ndarray):
    s = m @ m.T
    return s[np.triu_indices(len(m), 1)]


# =========================================================================== main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--votes", type=int, default=5)
    ap.add_argument("--paraphrases", type=int, default=4)
    a = ap.parse_args()
    t_start = time.perf_counter()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    report = {"model_llm": config.LLM_MODEL, "model_embedding": config.EMBEDDING_MODEL, "votes": a.votes,
              "mock": llm.MOCK}

    dic = parse_dictionary()
    keys = parse_schema_keys()
    conn = connected_tables(keys)
    rules = parse_rules()
    tables = [t for t in dic if t not in RESTRICTED]
    report["tables_excluded"] = sorted(RESTRICTED)
    print(f"[4.1] {len(tables)} tables documentées ({', '.join(sorted(RESTRICTED))} exclues)")

    rule_rows = map_rules(rules, dic, tables)

    def rules_for(t, info):
        return [f"{rid} {txt}" for rid, txt, ts in rule_rows if t in ts]

    docs = {}
    for i, t in enumerate(tables, 1):
        info = dic[t]
        k = keys.get(t, {"primary": [], "foreign": []})
        k = {"primary": k["primary"], "foreign": [f for f in k["foreign"]
                                                   if f["references"].split(".")[0] not in RESTRICTED]}
        llm_part = table_doc_llm(t, info, k, conn.get(t, []), "\n".join(rules_for(t, info)))
        ents = entity_votes(t, info, a.votes)
        docs[t] = {"table_name": t, **llm_part, "keys": k, "connected_tables": conn.get(t, []),
                   "columns": [{"name": c, "type": ty, "description": d} for c, ty, d in info["columns"]],
                   "entities": ents["all"], "strong_entities": ents["strong"], "entity_stability": ents["stability"],
                   "_votes": ents["votes"]}
        print(f"  [{i:>2}/{len(tables)}] {t:<22} {len(ents['strong']):>2} entités fortes, "
              f"stabilité {ents['stability']:.2f}")

    # ---------------------------------------------------------------- 4.3 embeddings des tables
    kinds = {
        "description": lambda d: f"{d['table_name']}: {d['summary']} {d['purpose']}",
        "entities": lambda d: ", ".join(d["strong_entities"] or list(d["entities"])[:10]),
        "connected": lambda d: f"{d['table_name']} -> {', '.join(d['connected_tables'])}. {d['dependencies_thoughts']}",
        "name": lambda d: f"{d['table_name']} ({', '.join(c['name'] for c in d['columns'])})",
    }
    llm.unload(config.LLM_MODEL)          # libère la mémoire avant de charger bge-m3
    tab_texts = [(t, k, f(docs[t])) for t in tables for k, f in kinds.items()]
    tab_vecs = llm.embed([x[2] for x in tab_texts])
    print(f"[4.3] {len(tab_texts)} embeddings de tables")

    # ---------------------------------------------------------------- 4.4 exemples
    examples = [json.loads(l) for l in (SEED_DIR / "examples.jsonl").read_text(encoding="utf-8").splitlines()
                if l.strip()]
    ex_rows = []
    for i, e in enumerate(examples, 1):
        v, o = sql_sources_ops(e["sql"])
        d = decompose_example(e["question"], e["sql"], a.paraphrases)
        ex_rows.append({"question": e["question"], "sql": e["sql"], **d, "data_sources": v, "operations": o})
        print(f"  [{i:>2}/{len(examples)}] {len(d['paraphrases'])} paraphrases | V={v['tables']} | O={o}")
    print(f"[4.4] {len(ex_rows)} exemples décomposés")

    llm.unload(config.LLM_MODEL)
    q_texts = [r["question"] for r in ex_rows]
    p_texts = [p for r in ex_rows for p in r["paraphrases"]]
    n_texts = [r["normalized"] for r in ex_rows]
    nm_texts = [f"{r['normalized']} | {r['main_clause']}" for r in ex_rows]
    all_vecs = llm.embed(q_texts + p_texts + n_texts + nm_texts)
    nq, np_ = len(q_texts), len(p_texts)
    q_vecs, p_vecs = all_vecs[:nq], all_vecs[nq:nq + np_]
    n_vecs, nm_vecs = all_vecs[nq + np_:nq + np_ + nq], all_vecs[nq + np_ + nq:]

    # ---------------------------------------------------------------- 4.5 calibration
    groups, pi = [], 0
    for i, r in enumerate(ex_rows):
        g = [q_vecs[i]] + [p_vecs[pi + j] for j in range(len(r["paraphrases"]))]
        pi += len(r["paraphrases"])
        groups.append(np.array(g))
    intra = np.concatenate([pairwise(g) for g in groups if len(g) > 1])
    inter = np.concatenate([(groups[i] @ groups[j].T).ravel()
                            for i, j in itertools.combinations(range(len(groups)), 2)])
    inter_n, inter_nm = pairwise(n_vecs), pairwise(nm_vecs)
    thresholds = {"p95_inter_N": pct(inter_n, 95), "p99_inter_NM": pct(inter_nm, 99), "p01_intra": pct(intra, 1)}
    report["distributions"] = {"intra_group": describe(intra), "inter_group": describe(inter),
                               "inter_group_N": describe(inter_n), "inter_group_NM": describe(inter_nm)}
    report["thresholds"] = thresholds
    report["overlap_inter_above_p01_intra"] = float((inter > thresholds["p01_intra"]).mean())
    report["histograms"] = {k: np.histogram(v, bins=40, range=(-0.2, 1.0))[0].tolist()
                            for k, v in {"intra": intra, "inter": inter}.items()}
    print(f"[4.5] seuils : P95(inter N)={thresholds['p95_inter_N']:.3f}  "
          f"P99(inter N+M)={thresholds['p99_inter_NM']:.3f}  P01(intra)={thresholds['p01_intra']:.3f}")

    # entity_map : entité -> tables (majeure = table principale du FROM, mineure = tables jointes)
    emap = Counter()
    major = set()
    for r in ex_rows:
        main_t = sqlglot.parse_one(r["sql"], read="postgres").find(exp.From)
        main_name = main_t.find(exp.Table).name if main_t and main_t.find(exp.Table) else None
        for ent in r["entities"]:
            for t in r["data_sources"]["tables"]:
                emap[(ent, t)] += 1
                if t == main_name:
                    major.add((ent, t))
    for t, d in docs.items():
        for ent in d["strong_entities"]:
            emap[(ent, t)] += 1
            major.add((ent, t))

    # règles -> tables : calculé plus haut (map_rules), stocké ci-dessous

    # ---------------------------------------------------------------- écriture en base (idempotente)
    with db.app_conn() as con, con.transaction():
        con.execute("DELETE FROM nl2sql.table_docs")
        con.execute("DELETE FROM nl2sql.examples WHERE origin = 'seed'")
        con.execute("DELETE FROM nl2sql.entity_map")
        con.execute("DELETE FROM nl2sql.rules WHERE origin = 'seed'")
        con.execute("DELETE FROM nl2sql.thresholds")
        for t, d in docs.items():
            con.execute("""INSERT INTO nl2sql.table_docs (table_name, summary, purpose, dependencies_thoughts, keys,
                             connected_tables, columns, entities, strong_entities, entity_stability)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (t, d["summary"], d["purpose"], d["dependencies_thoughts"], json.dumps(d["keys"]),
                         json.dumps(d["connected_tables"]), json.dumps(d["columns"], ensure_ascii=False),
                         json.dumps(d["entities"], ensure_ascii=False),
                         json.dumps(d["strong_entities"], ensure_ascii=False), d["entity_stability"]))
        for (t, k, _), v in zip(tab_texts, tab_vecs):
            con.execute("INSERT INTO nl2sql.table_embeddings (table_name, kind, embedding) VALUES (%s,%s,%s::vector)",
                        (t, k, llm.to_pg(v)))
        pi = 0
        for i, r in enumerate(ex_rows):
            ex_id = con.execute("""INSERT INTO nl2sql.examples (question, sql, normalized, entities, main_clause,
                                     details, data_sources, operations, origin, status)
                                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'seed','active') RETURNING example_id""",
                                (r["question"], r["sql"], r["normalized"], json.dumps(r["entities"], ensure_ascii=False),
                                 r["main_clause"], r["details"], json.dumps(r["data_sources"]),
                                 json.dumps(r["operations"]))).fetchone()[0]
            embs = [("question", r["question"], q_vecs[i]), ("normalized", r["normalized"], n_vecs[i]),
                    ("norm_main", nm_texts[i], nm_vecs[i])]
            for p in r["paraphrases"]:
                con.execute("INSERT INTO nl2sql.paraphrases (example_id, text) VALUES (%s,%s)", (ex_id, p))
                embs.append(("paraphrase", p, p_vecs[pi]))
                pi += 1
            for kind, txt, v in embs:
                con.execute("""INSERT INTO nl2sql.example_embeddings (example_id, kind, text, embedding)
                               VALUES (%s,%s,%s,%s::vector)""", (ex_id, kind, txt, llm.to_pg(v)))
        for (ent, t), sup in emap.items():
            con.execute("""INSERT INTO nl2sql.entity_map (entity, level, table_name, support) VALUES (%s,%s,%s,%s)
                           ON CONFLICT (entity, table_name) DO UPDATE SET support = EXCLUDED.support""",
                        (ent, "major" if (ent, t) in major else "minor", t, sup))
        for rid, txt, hit in rule_rows:
            con.execute("""INSERT INTO nl2sql.rules (rule_id, text, tables, origin, status)
                           VALUES (%s,%s,%s,'seed','active')
                           ON CONFLICT (rule_id) DO UPDATE SET text = EXCLUDED.text, tables = EXCLUDED.tables""",
                        (rid, txt, json.dumps(hit)))
        for name, val in thresholds.items():
            con.execute("INSERT INTO nl2sql.thresholds (name, value, model) VALUES (%s,%s,%s)",
                        (name, val, config.EMBEDDING_MODEL))

    # ---------------------------------------------------------------- rapport
    stab = {t: d["entity_stability"] for t, d in docs.items()}
    report["entity_stability"] = {"per_table": stab, "mean": float(np.mean(list(stab.values())))}
    report["strong_entities_per_table"] = {t: len(d["strong_entities"]) for t, d in docs.items()}
    report["examples"] = {"n": len(ex_rows), "paraphrases": len(p_texts),
                          "avg_paraphrases": len(p_texts) / len(ex_rows)}
    report["entity_map_rows"] = len(emap)
    report["rules"] = len(rule_rows)
    report["llm"] = dict(llm.STATS)
    report["duration_s"] = round(time.perf_counter() - t_start, 1)
    (OUT_DIR / "kb_report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    (OUT_DIR / "kb_examples.json").write_text(json.dumps(ex_rows, indent=2, ensure_ascii=False), encoding="utf-8")
    (OUT_DIR / "kb_entity_votes.json").write_text(json.dumps({t: d["_votes"] for t, d in docs.items()},
                                                             indent=2, ensure_ascii=False), encoding="utf-8")
    _write_markdown(report)
    print(f"\nTerminé en {report['duration_s']} s — rapport : solution/benchmarks/out/kb_report.md")


def _write_markdown(r):
    d = r["distributions"]
    L = ["# NL2SQL — base de connaissances (Datrics phase 1)", "",
         f"LLM : `{r['model_llm']}` · embeddings : `{r['model_embedding']}` · votes : {r['votes']} · "
         f"durée : {r['duration_s']} s · appels LLM : {r['llm']['chat_calls']} (cache : {r['llm']['chat_cache_hits']})",
         "", "## Stabilité des entités (Jaccard moyen entre votes)", "",
         "| table | entités fortes | stabilité |", "|---|---|---|"]
    for t, s in sorted(r["entity_stability"]["per_table"].items(), key=lambda x: -x[1]):
        L.append(f"| {t} | {r['strong_entities_per_table'][t]} | {s:.2f} |")
    L += [f"| **moyenne** | | **{r['entity_stability']['mean']:.2f}** |", "",
          "## Distributions de similarité (cosinus, bge-m3)", "",
          "| distribution | n | moyenne | P01 | P50 | P95 | P99 |", "|---|---|---|---|---|---|---|"]
    for k, v in d.items():
        L.append(f"| {k} | {v['n']} | {v['mean']:.3f} | {v['p01']:.3f} | {v['p50']:.3f} | {v['p95']:.3f} | {v['p99']:.3f} |")
    t = r["thresholds"]
    L += ["", "## Seuils calibrés", "", "| seuil | valeur | usage |", "|---|---|---|",
          f"| P95 inter-groupes (N) | {t['p95_inter_N']:.3f} | niveau 2 : question normalisée |",
          f"| P99 inter-groupes (N+M) | {t['p99_inter_NM']:.3f} | niveau 3 : normalisée + clause principale |",
          f"| P01 intra-groupe | {t['p01_intra']:.3f} | niveau 4 : ensemble élargi + reranker |", "",
          f"Recouvrement : {r['overlap_inter_above_p01_intra'] * 100:.1f} % des paires inter-groupes dépassent P01 intra.",
          "", f"Exemples : {r['examples']['n']} · paraphrases : {r['examples']['paraphrases']} · "
          f"entity_map : {r['entity_map_rows']} lignes · règles : {r['rules']}"]
    (OUT_DIR / "kb_report.md").write_text("\n".join(L), encoding="utf-8")


if __name__ == "__main__":
    main()
