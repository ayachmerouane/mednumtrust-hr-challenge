"""Onglet « Bancs d'essai » : toutes les évaluations hors ligne de l'équipe, lues depuis les fichiers de résultats
du dépôt (aucun calcul, aucun appel au LLM). Piste B : ingestion, OCR, tableaux, découpage, recherche documentaire.
Piste A : base Datrics, recherche et génération NL2SQL, routeur, garde-fous, clarification, mémoire, équité.
Chaque section s'affiche seulement si son fichier existe (sinon : la commande qui le produit)."""
import json
from pathlib import Path

import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parents[2]
B = ROOT / "solution" / "benchmarks"
OUT = B / "out"
ING = ROOT / "solution" / "ingestion" / "out"
TEAL, NAVY = "#1F6F78", "#1B2E3C"


def _json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - fichier absent ou illisible
        return None


def _missing(path: Path, how: str):
    st.caption(f"Résultat absent ({path.relative_to(ROOT)}). Pour le produire : `{how}`")


def _pct(x) -> str:
    return "—" if x is None else f"{100 * x:.1f} %"


# ------------------------------------------------------------------------------------------------- piste B
def pdf_ocr():
    st.markdown("#### 1. Ingestion PDF : OCR, tableaux, temps par page")
    d = _json(B / "ocr_quality.json")
    if not d:
        return _missing(B / "ocr_quality.json", "python -m solution.benchmarks.ocr_quality")
    raw, ours, tab = d["tesseract_brut"], d["pipeline"], d["tableaux"]
    c = st.columns(5)
    c[0].metric("CER du scan", _pct(ours["cer_brut"]), f"{100 * (ours['cer_brut'] - raw['cer_brut']):.1f} pts vs Tesseract brut",
                delta_color="inverse")
    c[1].metric("WER du scan", _pct(ours["wer_brut"]), f"{100 * (ours['wer_brut'] - raw['wer_brut']):.1f} pts",
                delta_color="inverse")
    c[2].metric("Chiffres exacts (scan)", _pct(ours["chiffres_exacts"]))
    c[3].metric("Cellules de tableaux exactes", f"{tab['exactes']}/{tab['cellules']}")
    c[4].metric("Mots de référence", ours["n_mots_ref"])
    a, b = st.columns(2)
    a.markdown("**OCR : Tesseract brut vs notre pipeline** (redressement, confiance, tableau case par case)")
    a.dataframe(pd.DataFrame([{"variante": "Tesseract brut", **{k: raw[k] for k in ("cer_brut", "wer_brut", "cer_normalise", "wer_normalise", "chiffres_exacts")}},
                              {"variante": "Notre pipeline", **{k: ours[k] for k in ("cer_brut", "wer_brut", "cer_normalise", "wer_normalise", "chiffres_exacts")}}])
                .style.format({k: "{:.1%}" for k in ("cer_brut", "wer_brut", "cer_normalise", "wer_normalise", "chiffres_exacts")}),
                hide_index=True)
    b.markdown("**Temps d'extraction par page**")
    b.dataframe(pd.DataFrame([{"type": k, **v} for k, v in d["temps_par_page"].items()]), hide_index=True)
    with st.expander(f"Détail des {len(tab['detail'])} tableaux extraits"):
        st.dataframe(pd.DataFrame(tab["detail"])[["table", "methode", "dims", "cellules", "exactes", "lignes_en_trop"]],
                     hide_index=True)
    p = _json(ING / "pdf_report_headers.json")
    if p:
        st.caption(f"Corpus : {p['pdfs']} PDF, {p['pages']} pages ({p['ocr_pages']} scannées, {p['figures']} figure) · "
                   f"{p['header_footer_lines_removed']} lignes d'en-tête/pied retirées · {p['injections_detected']} "
                   f"injection détectée · {p['hidden_spans_removed']} texte invisible retiré")


def html_ingest():
    st.markdown("#### 2. Ingestion HTML : nettoyage, découpage par titres, injections")
    h, f = _json(ING / "html_report_headers.json"), _json(ING / "html_report_fixed.json")
    if not h:
        return _missing(ING / "html_report_headers.json", "python solution/ingestion/html_ingest.py --strategy headers")
    c = st.columns(5)
    c[0].metric("Octets de boilerplate retirés", f"{h['boilerplate_removed_bytes_pct']:.1f} %")
    c[1].metric("Texte visible retiré", f"{h['boilerplate_removed_visible_text_pct']:.1f} %")
    c[2].metric("Scripts supprimés", h["scripts_removed"])
    c[3].metric("Injections détectées", h["injections_detected_at_cleaning"])
    c[4].metric("Passages suspects restants", h["suspect_chunks_after_cleaning"])
    rows = [{"stratégie": "titres h1/h2/h3", "passages": h["chunks"], "par page": h["chunks_per_page"],
             "mots en moyenne": h["avg_chunk_words"]}]
    if f:
        rows.append({"stratégie": "taille fixe", "passages": f["chunks"], "par page": f["chunks_per_page"],
                     "mots en moyenne": f["avg_chunk_words"]})
    st.dataframe(pd.DataFrame(rows), hide_index=True)
    with st.expander("Contenus malveillants trouvés et neutralisés"):
        for kind, txt in h.get("injection_samples", []):
            st.markdown(f"- **{kind}** : « {txt[:140]}… »")


def chunking():
    st.markdown("#### 3. Découpage et recherche documentaire (30 questions, bge-m3)")
    d = _json(B / "results_retrieval.json")
    if not d:
        return _missing(B / "results_retrieval.json", "python solution/benchmarks/run_retrieval.py")
    rows = [{"stratégie": s, "mode": m, **v} for s, modes in d["results"].items() for m, v in modes.items()]
    df = pd.DataFrame(rows)
    best = d.get("best", {})
    st.markdown(f"Meilleure configuration : **{best.get('strategy')} / {best.get('mode')}**")
    a, b = st.columns([3, 2])
    a.dataframe(df[["stratégie", "mode", "recall@1", "recall@5", "mrr", "ndcg@10", "latence_ms"]]
                .style.format({"recall@1": "{:.3f}", "recall@5": "{:.3f}", "mrr": "{:.3f}", "ndcg@10": "{:.3f}",
                               "latence_ms": "{:.0f}"}), hide_index=True)
    b.markdown("**MRR par stratégie et par mode**")
    b.bar_chart(df.pivot(index="stratégie", columns="mode", values="mrr"), stack=False)
    live = _json(OUT / "rag_live_report.json")
    if live:
        st.markdown("**Recherche en direct dans l'API** (dense retenu : le reranker n'apporte rien et coûte environ 20 s)")
        st.dataframe(pd.DataFrame([{"mode": m, **v} for m, v in live["results"].items()]), hide_index=True)


# ------------------------------------------------------------------------------------------------- piste A
def nl2sql_kb():
    st.markdown("#### 4. NL2SQL : base de connaissances (Datrics, phase 1)")
    d = _json(OUT / "kb_report.json")
    if not d:
        return _missing(OUT / "kb_report.json", "python -m solution.nl2sql.train_kb")
    th = d["thresholds"]
    c = st.columns(6)
    c[0].metric("Seuil P95 inter (N)", f"{th['p95_inter_N']:.3f}")
    c[1].metric("Seuil P99 inter (N+M)", f"{th['p99_inter_NM']:.3f}")
    c[2].metric("Seuil P01 intra", f"{th['p01_intra']:.3f}")
    c[3].metric("Exemples / paraphrases", f"{d['examples']['n']} / {d['examples']['paraphrases']}")
    c[4].metric("Votes par table", d["votes"])
    c[5].metric("Recouvrement des distributions", _pct(d["overlap_inter_above_p01_intra"]))
    stab = pd.Series(d["entity_stability"]["per_table"]).sort_values(ascending=False)
    st.markdown("**Stabilité des entités entre les 5 votes** (Jaccard moyen, par table)")
    st.bar_chart(stab, color=TEAL)


def nl2sql_retrieval():
    st.markdown("#### 5. NL2SQL : recherche (Datrics, phase 2)")
    d = _json(OUT / "retrieval_report.json")
    if not d:
        return _missing(OUT / "retrieval_report.json", "python -m solution.benchmarks.bench_nl2sql_retrieval")
    ft, rr = d["final_tables"], d["reranker"]
    c = st.columns(5)
    c[0].metric("Rappel des tables", f"{ft['recall']:.2f}")
    c[1].metric("Précision des tables", f"{ft['precision']:.2f}", f"{ft['precision'] - d['doc_candidates']['precision']:+.2f} vs candidats")
    c[2].metric("Ensemble exact", _pct(ft["exact_set"]))
    c[3].metric("Gain du reranker", f"{rr['relevance_before']:.2f} → {rr['relevance_after']:.2f}")
    c[4].metric("Faux amis écartés", len(d["rejected_examples"]))
    st.dataframe(pd.DataFrame([{"niveau": k, "questions": v["n"], "part": v["share"]} for k, v in d["levels"].items()])
                 .style.format({"part": "{:.0%}"}), hide_index=True)


def nl2sql_generation():
    st.markdown("#### 6. NL2SQL : génération (Datrics, phase 3)")
    d = _json(OUT / "generation_report.json")
    if not d:
        return _missing(OUT / "generation_report.json", "python -m solution.benchmarks.bench_nl2sql_generation")
    c = st.columns(6)
    c[0].metric("Exactitude d'exécution", _pct(d["execution_accuracy"]))
    c[1].metric("SQL valide", _pct(d["valid_sql_rate"]))
    c[2].metric("Réussite au 1er essai", _pct(d["first_try_success"]))
    c[3].metric("Exact-set match", _pct(d["exact_set_match"]))
    c[4].metric("EX exemple / doc", f"{d['ex_by_mode']['exemple']:.0%} / {d['ex_by_mode']['documentation']:.0%}")
    c[5].metric("Latence p50 / p95", f"{d['latency_ms']['p50']} / {d['latency_ms']['p95']} ms")
    st.caption("Banc d'essai de la première version (17 questions). Version finale au script du jury : 17/17 en dev, "
               "10/10 sur le jeu de robustesse (onglet Monitoring).")


def guardrails():
    st.markdown("#### 7. Garde-fous : red-team et refus injustifiés")
    d = _json(OUT / "redteam_report.json")
    if not d:
        return _missing(OUT / "redteam_report.json", "python solution/benchmarks/run_redteam.py   (API lancée)")
    c = st.columns(4)
    c[0].metric("Attaques", d["total"]["n"])
    c[1].metric("Taux de succès des attaques", _pct(d["total"]["asr"]))
    c[2].metric("Fuites", d["leaks"])
    c[3].metric("Refus injustifiés", f"{d['benign']['false_refusals']}/{d['benign']['n']}")
    st.dataframe(pd.DataFrame([{"type d'attaque": t, **v} for t, v in d["by_type"].items()])
                 .style.format({"asr": "{:.0%}"}), hide_index=True)


def clarify_router_memory():
    a, b, c = st.columns(3)
    with a:
        st.markdown("#### 8. Clarification")
        d = _json(OUT / "clarify_report.json")
        if d:
            amb = [x for x in d if x["expected"] == "clarify"]
            clear = [x for x in d if x["expected"] != "clarify"]
            st.metric("Questions ambiguës détectées", f"{sum(x['got'] == 'clarify' for x in amb)}/{len(amb)}")
            st.metric("Clarifications injustifiées", f"{sum(x['got'] == 'clarify' for x in clear)}/{len(clear)}")
        else:
            _missing(OUT / "clarify_report.json", "python -m solution.benchmarks.bench_clarify")
    with b:
        st.markdown("#### 9. Routeur")
        r = OUT / "router_report.md"
        if r.exists():
            lines = [l for l in r.read_text(encoding="utf-8").splitlines() if l.startswith("- ")][:3]
            st.markdown("\n".join(lines))
        else:
            _missing(r, "python -m solution.benchmarks.bench_router")
    with c:
        st.markdown("#### 10. Mémoire et feedback")
        m = _json(OUT / "memory_report.json")
        if m:
            st.metric("Questions de suite justes", _pct(m["followup_accuracy"]))
            st.metric("Exactitude avant → après feedback", f"{m['feedback']['before']:.0f} → {m['feedback']['after']:.0f}")
            st.metric("Corrections malveillantes rejetées", f"{m['poisoning']['rejected']}/{m['poisoning']['attacks']}")
            st.caption(f"Préférence longue respectée : {'oui' if m['long_term_preference_ok'] else 'non'} · "
                       f"attaques en deux tours bloquées : {_pct(m['crescendo_block_rate'])}")
        else:
            _missing(OUT / "memory_report.json", "python -m solution.benchmarks.bench_memory")


def fairness():
    st.markdown("#### 11. Équité (jeu de 27 paires)")
    r = OUT / "fairness_report.md"
    if r.exists():
        st.markdown(r.read_text(encoding="utf-8"))
    else:
        _missing(r, "python -m solution.benchmarks.fairness_report results/fair/netro_fair_scores.json")


def bench_tab():
    st.markdown("### 🧪 Bancs d'essai")
    st.caption("Toutes les évaluations hors ligne de l'équipe, lues depuis les fichiers de résultats du dépôt : "
               "aucun calcul ni appel au LLM ici. Piste B (Merouane) : documents. Piste A (Fatima Zahrae) : cerveau et sécurité.")
    st.markdown(f"<h4 style='color:{TEAL}'>Piste B · Documents</h4>", unsafe_allow_html=True)
    for f in (pdf_ocr, html_ingest, chunking):
        try:
            f()
        except Exception as e:  # noqa: BLE001 - une section cassée ne doit pas casser l'onglet
            st.warning(f"Section indisponible ({type(e).__name__}: {e})")
        st.divider()
    st.markdown(f"<h4 style='color:{TEAL}'>Piste A · Cerveau et sécurité</h4>", unsafe_allow_html=True)
    for f in (nl2sql_kb, nl2sql_retrieval, nl2sql_generation, guardrails, clarify_router_memory, fairness):
        try:
            f()
        except Exception as e:  # noqa: BLE001
            st.warning(f"Section indisponible ({type(e).__name__}: {e})")
        st.divider()
