#!/usr/bin/env python3
"""Charge les sorties d'ingestion (HTML + PDF) dans le schéma kb de PostgreSQL, puis calcule les embeddings.

Usage (depuis la racine du repo, Postgres + Ollama lancés) :
    python solution/ingestion/load_kb.py
    python solution/ingestion/load_kb.py --test "Combien de jours de congé pour mon mariage ?"

Ce qu'il fait :
  1. applique solution/sql/01_schemas.sql si le schéma kb n'existe pas encore (fichier idempotent) ;
  2. kb.documents       <- sharepoint_manifest.json (+ pages, méthode d'extraction, superseded_by) ;
  3. kb.chunks          <- out/chunks_{html,pdf}_{headers,fixed}.jsonl  (B_structure / A_fixed)
                           + out/chunks_semantic.jsonl s'il existe (C_semantic) ;
  4. kb.embeddings      <- bge-m3 (seulement les chunks qui n'en ont pas encore) ;
  5. kb.removed_payloads, kb.leave_entitlements, kb.expense_caps, kb.policy_values <- rapports et tableaux ;
  6. vue kb.searchable_chunks : uniquement documents publiés et chunks non suspects (celle que lit rag.search).
Le script peut être relancé : il remplace les données kb par celles des derniers fichiers d'ingestion.
"""
import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

import psycopg
import numpy as np
from pgvector.psycopg import register_vector

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE.parent))
from common.embed import EMBEDDING_MODEL, embed  # noqa: E402

SP_DIR = ROOT / "data" / "sharepoint"
OUT_DIR = HERE / "out"
SCHEMA_SQL = ROOT / "solution" / "sql" / "01_schemas.sql"
STRATEGY = {"headers": "B_structure", "fixed": "A_fixed", "semantic": "C_semantic"}
PREFIX = {"headers": "B", "fixed": "A", "semantic": "C"}

SEARCHABLE_VIEW = """
CREATE OR REPLACE VIEW kb.searchable_chunks AS
SELECT c.chunk_id, c.source_id, c.strategy, c.position, c.locator, c.section_path, c.text, c.n_tokens,
       c.is_table, c.language, d.title, d.version, d.modified, d.file_type, e.embedding, c.tsv
FROM kb.chunks c
JOIN kb.documents d USING (source_id)
LEFT JOIN kb.embeddings e USING (chunk_id)
WHERE d.status = 'published' AND NOT c.suspicious;
"""


def num(s):
    m = re.search(r"\d+(?:[.,]\d+)?", (s or "").replace("\u202f", "").replace(" ", ""))
    return float(m.group().replace(",", ".")) if m else None


def md_tables(text):
    """Tableaux markdown contenus dans un chunk -> [(header, rows)]."""
    tables, cur = [], []
    for line in text.split("\n") + [""]:
        if line.startswith("|"):
            cur.append([c.strip() for c in line.strip().strip("|").split("|")])
        elif cur:
            rows = [r for r in cur if not all(re.fullmatch(r"-+", c) for c in r)]
            if len(rows) >= 2:
                tables.append((rows[0], rows[1:]))
            cur = []
    return tables


def read_jsonl(p):
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.exists() else []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=os.getenv("ADMIN_DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/mednumtrust"))
    ap.add_argument("--out", default=str(OUT_DIR))
    ap.add_argument("--sharepoint", default=str(SP_DIR))
    ap.add_argument("--test", default="Combien de jours de congé pour mon mariage ?", help="question de test ('' pour sauter)")
    a = ap.parse_args()
    out, sp = Path(a.out), Path(a.sharepoint)

    manifest = json.loads((sp / "sharepoint_manifest.json").read_text(encoding="utf-8"))
    chunk_files = {(ft, st): out / f"chunks_{ft}_{st}.jsonl" for ft in ("html", "pdf") for st in ("headers", "fixed")}
    missing = [str(p) for p in chunk_files.values() if not p.exists()]
    if (out / "chunks_semantic.jsonl").exists():  # stratégie C, facultative (semantic_chunk.py)
        chunk_files[("all", "semantic")] = out / "chunks_semantic.jsonl"
    if missing:
        sys.exit("Fichiers manquants (lance d'abord html_ingest.py et pdf_ingest.py, avec et sans --strategy fixed) :\n  "
                 + "\n  ".join(missing))
    pdf_report = json.loads((out / "pdf_report_headers.json").read_text(encoding="utf-8")) if (out / "pdf_report_headers.json").exists() else {}
    html_report = json.loads((out / "html_report_headers.json").read_text(encoding="utf-8")) if (out / "html_report_headers.json").exists() else {}
    figure_reader = {sid: how for sid, how in pdf_report.get("figure_reader", [])}

    with psycopg.connect(a.url, autocommit=False) as con:
        con.execute("CREATE EXTENSION IF NOT EXISTS vector")
        register_vector(con)  # avant de créer le curseur, pour qu'il sache envoyer des vecteurs
        cur = con.cursor()
        # 1. schéma
        cur.execute("SELECT to_regclass('kb.chunks') IS NOT NULL")
        if not cur.fetchone()[0]:
            print(f"Schéma kb absent : application de {SCHEMA_SQL.relative_to(ROOT)}")
            cur.execute(SCHEMA_SQL.read_text(encoding="utf-8"))

        # Embeddings déjà calculés, réutilisés si le texte du chunk n'a pas changé (évite de tout recalculer)
        cur.execute("SELECT c.text, e.embedding FROM kb.chunks c JOIN kb.embeddings e USING (chunk_id) WHERE e.model = %s",
                    (EMBEDDING_MODEL,))
        known = {t: v for t, v in cur.fetchall()}

        # 2. documents (on repart de zéro : CASCADE vide aussi chunks et embeddings)
        cur.execute("TRUNCATE kb.documents, kb.removed_payloads, kb.leave_entitlements, kb.expense_caps, "
                    "kb.policy_values CASCADE")
        for d in manifest:
            sid = d["source_id"]
            notes = d.get("notes") or ""
            sup = re.search(r"Superseded by ([\w./-]+)", notes)
            per = pdf_report.get("per_doc", {}).get(sid, {})
            if d.get("file_type") == "html":
                ftype, extraction = "html", "bs4"
            elif "SCAN" in sid or "no text layer" in notes.lower():
                ftype, extraction = "pdf-scan", "tesseract"
            else:
                ftype = "pdf"
                extraction = "pymupdf" + (f"+{figure_reader[sid].split(' ')[0]}" if sid in figure_reader else "")
            cur.execute("""INSERT INTO kb.documents (source_id, title, site, library, file_type, version, status, modified,
                           language, superseded_by, notes, n_pages, extraction) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (sid, d.get("title"), d.get("site"), d.get("library"), ftype, d.get("version"), d["status"],
                         d.get("modified"), d.get("language"), sup.group(1) if sup else None, notes, per.get("pages"), extraction))
        print(f"kb.documents : {len(manifest)} documents")

        # 3. chunks
        n_chunks = 0
        for (ft, st), path in chunk_files.items():
            prefix = PREFIX[st]
            for c in read_jsonl(path):
                cid = f"{c['source_id']}#{prefix}-{c['position']:04d}"
                cur.execute("""INSERT INTO kb.chunks (chunk_id, source_id, strategy, position, locator, section_path, text,
                               n_tokens, is_table, language, suspicious) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                            (cid, c["source_id"], STRATEGY[st], c["position"], c["locator"], c.get("heading_path"),
                             c["text"], c.get("n_words"), "|---" in c["text"], c.get("lang"), bool(c.get("suspect"))))
                n_chunks += 1
        con.commit()
        print(f"kb.chunks : {n_chunks} chunks")

        # 4. embeddings : réutilisés si le texte est identique, calculés sinon
        cur.execute("SELECT chunk_id, text FROM kb.chunks ORDER BY chunk_id")
        todo, reused = [], 0
        for cid, text in cur.fetchall():
            if text in known:
                cur.execute("INSERT INTO kb.embeddings (chunk_id, model, embedding) VALUES (%s,%s,%s)",
                            (cid, EMBEDDING_MODEL, known[text])); reused += 1
            else:
                todo.append((cid, text))
        t0 = time.time()
        if todo:
            print(f"Embeddings {EMBEDDING_MODEL} pour {len(todo)} chunks...")
            vecs = embed([t for _, t in todo])
            for (cid, _), v in zip(todo, vecs):
                cur.execute("INSERT INTO kb.embeddings (chunk_id, model, embedding) VALUES (%s,%s,%s)",
                            (cid, EMBEDDING_MODEL, np.array(v, dtype=np.float32)))
            con.commit()
        emb_seconds = time.time() - t0

        # 5a. payloads retirés à l'ingestion
        html_files = {p.relative_to(sp).as_posix(): p.read_text(encoding="utf-8") for p in (sp / "Intranet").rglob("*.html")}
        payloads = []
        for kind, text in html_report.get("injection_samples", []):
            src = next((s for s, raw in html_files.items() if text[:60] in raw), None)
            payloads.append((src, {"comment": "html_comment", "hidden": "hidden_element"}.get(kind, kind), text))
        for sid, page, text in pdf_report.get("injection_samples", []):
            payloads.append((sid, "invisible_pdf_text", text))
        for p in payloads:
            cur.execute("INSERT INTO kb.removed_payloads (source_id, kind, content) VALUES (%s,%s,%s)", p)

        # 5b. tableaux -> tables structurées
        tables = [(t["source_id"], f"p.{t['page']}", t["header"], t["rows"]) for t in read_jsonl(out / "tables_pdf.jsonl")]
        for c in read_jsonl(chunk_files[("pdf", "headers")]):  # tableaux lus par OCR (scan), absents de tables_pdf
            if "SCAN" in c["source_id"]:
                tables += [(c["source_id"], c["locator"], h, rows) for h, rows in md_tables(c["text"])]
        n_leave = n_caps = n_pol = 0
        for sid, loc, header, rows in tables:
            h0 = header[0].lower()
            policy = Path(sid).stem
            if h0.startswith("événement") or h0.startswith("evenement"):
                for r in rows:
                    days = num(r[1])
                    extra = re.sub(r"^\s*\d+(?:[.,]\d+)?\s*", "", r[1]).strip(" ()")
                    cond = "; ".join(x for x in (extra, f"justificatif : {r[2]}" if len(r) > 2 and r[2] else "") if x)
                    cur.execute("INSERT INTO kb.leave_entitlements VALUES (%s,%s,%s,%s,%s) ON CONFLICT (event) DO NOTHING",
                                (r[0], days, cond or None, sid, loc)); n_leave += 1
            elif h0 == "poste":
                for r in rows:
                    for zone, val in zip(header[1:], r[1:]):
                        eur = num(val) if "€" in val else None
                        cur.execute("INSERT INTO kb.expense_caps VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                                    (r[0], zone, eur, val, sid, loc)); n_caps += 1
            # toutes les cellules, en clé/valeur (servent aux questions « table-based » du rapport)
            for r in rows:
                for col, val in zip(header[1:], r[1:]):
                    cur.execute("INSERT INTO kb.policy_values VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                                (policy, f"{r[0]} | {col}", val, None, sid, loc)); n_pol += 1

        # 6. vue de recherche
        cur.execute(SEARCHABLE_VIEW)
        con.commit()

        # résumé
        print(f"kb.embeddings : {len(todo)} calculés en {emb_seconds:.1f} s, {reused} réutilisés")
        print(f"kb.removed_payloads : {len(payloads)} | kb.leave_entitlements : {n_leave} | kb.expense_caps : {n_caps} "
              f"| kb.policy_values : {n_pol}")
        cur.execute("""SELECT c.strategy, d.status, count(*), round(avg(c.n_tokens)) FROM kb.chunks c
                       JOIN kb.documents d USING (source_id) GROUP BY 1,2 ORDER BY 1,2""")
        for row in cur.fetchall():
            print(f"  {row[0]:<12} {row[1]:<10} {row[2]:>4} chunks, {row[3]} mots en moyenne")
        cur.execute("SELECT count(*) FROM kb.searchable_chunks")
        print(f"  kb.searchable_chunks (publiés, non suspects) : {cur.fetchone()[0]}")
        cur.execute("SELECT pg_size_pretty(pg_relation_size('kb.emb_hnsw_idx')), pg_size_pretty(pg_total_relation_size('kb.embeddings'))")
        print("  index HNSW : %s | table embeddings : %s" % cur.fetchone())

        if a.test:
            q = np.array(embed([a.test])[0], dtype=np.float32)
            print(f"\nTest : « {a.test} »")
            cur.execute("SELECT DISTINCT strategy FROM kb.chunks ORDER BY 1 DESC")
            for (st,) in cur.fetchall():  # B_structure, C_semantic (si chargée), A_fixed
                cur.execute("""SELECT source_id, locator, round((1 - (embedding <=> %s))::numeric, 3)
                               FROM kb.searchable_chunks WHERE strategy = %s AND embedding IS NOT NULL
                               ORDER BY embedding <=> %s LIMIT 3""", (q, st, q))
                print(f"  {st}:")
                for sid, loc, score in cur.fetchall():
                    print(f"    {score}  {sid}  {loc}")


if __name__ == "__main__":
    main()
