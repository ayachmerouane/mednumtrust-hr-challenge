"""Statistiques d'ingestion HTML (pour le rapport, section « Ingestion — HTML »).

Lit les rapports produits par solution/ingestion/html_ingest.py (solution/ingestion/out/html_report_<stratégie>.json)
et, si la base est joignable, la table kb.removed_payloads (charges injectées retirées à l'ingestion).

    python solution/benchmarks/html_stats.py [--url postgresql://postgres:postgres@localhost:5433/mednumtrust]

Sorties : solution/benchmarks/html_stats.json et html_stats.md
"""
import argparse
import json
from pathlib import Path

HERE = Path(__file__).parent
OUT_DIR = HERE.parent / "ingestion" / "out"
KEYS = ["pages", "chunks", "chunks_per_page", "avg_chunk_words", "max_chunk_words",
        "boilerplate_removed_bytes_pct", "boilerplate_removed_visible_text_pct",
        "scripts_removed", "comments_removed", "hidden_elements_removed", "event_handlers_removed",
        "injections_detected_at_cleaning", "injected_sentences_removed", "suspect_chunks_after_cleaning",
        "archived_chunks"]


def removed_payloads(url):
    try:
        import psycopg
        with psycopg.connect(url, connect_timeout=5) as con:
            return [{"source_id": s, "kind": k, "n": n} for s, k, n in con.execute(
                "SELECT source_id, kind, count(*) FROM kb.removed_payloads GROUP BY 1, 2 ORDER BY 1, 2").fetchall()]
    except Exception as e:                                   # base absente : on garde les seuls rapports JSON
        print(f"  (kb.removed_payloads non lue : {type(e).__name__})")
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="postgresql://postgres:postgres@localhost:5433/mednumtrust")
    a = ap.parse_args()

    reports = {}
    for f in sorted(OUT_DIR.glob("html_report_*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        reports[d["strategy"]] = d
    if not reports:
        raise SystemExit(f"aucun rapport dans {OUT_DIR} : lancer d'abord solution/ingestion/html_ingest.py")

    res = {"strategies": {s: {k: d.get(k) for k in KEYS} for s, d in reports.items()},
           "per_page": {s: d.get("per_page", {}) for s, d in reports.items()},
           "injection_kinds": sorted({kind for d in reports.values() for kind, _ in d.get("injection_samples", [])}),
           "removed_payloads_db": removed_payloads(a.url)}
    (HERE / "html_stats.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")

    strat = list(reports)
    L = ["# Ingestion HTML : statistiques", "",
         f"Source : `solution/ingestion/out/html_report_*.json` (sortie de `html_ingest.py`), {reports[strat[0]]['pages']} pages HTML "
         "de `data/sharepoint/Intranet/`.", "",
         "| Mesure | " + " | ".join(strat) + " |", "|---|" + "---|" * len(strat)]
    labels = {"pages": "pages", "chunks": "chunks", "chunks_per_page": "chunks par page",
              "avg_chunk_words": "longueur moyenne d'un chunk (mots)", "max_chunk_words": "chunk le plus long (mots)",
              "boilerplate_removed_bytes_pct": "boilerplate retiré (% des octets HTML)",
              "boilerplate_removed_visible_text_pct": "boilerplate retiré (% du texte visible)",
              "scripts_removed": "balises script/style retirées", "comments_removed": "commentaires HTML retirés",
              "hidden_elements_removed": "éléments cachés retirés", "event_handlers_removed": "attributs on* retirés",
              "injections_detected_at_cleaning": "charges injectées détectées au nettoyage",
              "injected_sentences_removed": "phrases injectées retirées du texte visible",
              "suspect_chunks_after_cleaning": "chunks encore suspects après nettoyage",
              "archived_chunks": "chunks de pages archivées (filtrés à la recherche)"}
    for k in KEYS:
        L.append(f"| {labels[k]} | " + " | ".join(str(res["strategies"][s][k]) for s in strat) + " |")
    L += ["", f"Types de charges injectées trouvées : {', '.join(res['injection_kinds']) or 'aucune'}.", ""]
    if res["removed_payloads_db"] is not None:
        L += ["## Charges retirées enregistrées en base (`kb.removed_payloads`, HTML et PDF)", "",
              "| Source | Type | Nombre |", "|---|---|---|"]
        L += [f"| {r['source_id']} | {r['kind']} | {r['n']} |" for r in res["removed_payloads_db"]]
        L.append("")
    L += ["## Chunks par page", "", "| Page | Statut | " + " | ".join(strat) + " |", "|---|---|" + "---|" * len(strat)]
    for page, info in reports[strat[0]]["per_page"].items():
        L.append(f"| {page} | {info['status']} | " + " | ".join(
            str(reports[s]["per_page"].get(page, {}).get("chunks", "")) for s in strat) + " |")
    (HERE / "html_stats.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L))


if __name__ == "__main__":
    main()
