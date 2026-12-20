#!/usr/bin/env python3
"""Benchmark d'ingestion PDF (README, ligne « Ingestion — PDF ») :
  1. qualité de l'OCR sur le document scanné : CER, WER et exactitude des chiffres, Tesseract brut vs notre pipeline ;
  2. exactitude de l'extraction des tableaux, cellule par cellule (8 tableaux : 7 PDF texte + 1 scan) ;
  3. temps d'extraction par page (page texte, page scannée, figure).

Vérité terrain : solution/benchmarks/ocr_ground_truth/<stem>_p<N>.txt (transcription manuelle de la page,
relue contre le PDF). Variantes comparées :
  A. tesseract_brut : page rendue à 300 dpi, Tesseract fra en mode par défaut (psm 3), aucun prétraitement
  B. pipeline       : texte produit par solution/ingestion/pdf_ingest.py (redressement, filtrage des lignes de
                      confiance < 60, détection de la grille et OCR du tableau case par case) -> out/ocr_<stem>_p<N>.txt
Métriques :
  CER = distance d'édition en caractères / longueur de la référence ; WER = idem en mots.
  « brut » : espaces normalisés seulement ; « normalisé » : + minuscules, sans accents ni ponctuation, et sans la
  syntaxe des tableaux markdown (| et ---), pour séparer les vraies erreurs de lecture de la mise en forme.
  Chiffres exacts : part des nombres de la référence (188, 75,20, 2025-4471...) retrouvés à l'identique
  (multiensemble) : un montant faux est l'erreur la plus grave pour un assistant RH.

Tableaux : vérité terrain solution/benchmarks/table_ground_truth.json (tableaux recopiés à la main depuis les pages),
comparée aux tableaux extraits À NOUVEAU par les fonctions de pdf_ingest.py (find_tables de PyMuPDF pour les PDF
texte, grille + OCR case par case pour le scan). Cellule exacte = même texte après normalisation des espaces ;
« souple » = en plus sans casse ni accents. Lignes manquantes = cellules fausses.

Usage (racine du dépôt, après pdf_ingest.py) :  python solution/benchmarks/ocr_quality.py
Sorties : solution/benchmarks/ocr_quality.md et ocr_quality.json
"""
import argparse
import json
import re
import statistics
import sys
import time
import unicodedata
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
GT_DIR = HERE / "ocr_ground_truth"
OUT_DIR = ROOT / "solution" / "ingestion" / "out"
SP_DIR = ROOT / "data" / "sharepoint"
TABLE_GT = HERE / "table_ground_truth.json"


# ------------------------------------------------------------------ normalisation
def ws(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("\u00a0", " ").replace("\u202f", " ")).strip()


def strip_md_table(s: str) -> str:
    s = re.sub(r"^\s*\|?\s*-{3,}.*$", " ", s, flags=re.M)      # ligne |---|---|
    return s.replace("|", " ")


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", strip_md_table(s)).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^\w%,.\-/ ]+|(?<!\d)[.,](?!\d)", " ", s)       # garde 75,20 / 2025-4471 / %
    return ws(s)


def numbers(s: str) -> list[str]:
    return re.findall(r"\d+(?:[.,]\d+)?", s)


# ------------------------------------------------------------------ distance d'édition (avec opérations)
def edit_ops(ref: list, hyp: list):
    """Levenshtein + chemin : renvoie (distance, liste des (ref, hyp) substitués/supprimés/insérés)."""
    n, m = len(ref), len(hyp)
    prev = list(range(m + 1))
    back = [[0] * (m + 1) for _ in range(n + 1)]
    for j in range(1, m + 1):
        back[0][j] = 2
    for i in range(1, n + 1):
        cur = [i] + [0] * m
        back[i][0] = 1
        for j in range(1, m + 1):
            if ref[i - 1] == hyp[j - 1]:
                cur[j], back[i][j] = prev[j - 1], 0
            else:
                best = min((prev[j - 1] + 1, 3), (prev[j] + 1, 1), (cur[j - 1] + 1, 2))
                cur[j], back[i][j] = best
        prev = cur
    ops, i, j = [], n, m
    while i > 0 or j > 0:
        b = back[i][j]
        if b == 0:
            i, j = i - 1, j - 1
        elif b == 3:
            ops.append((ref[i - 1], hyp[j - 1])); i, j = i - 1, j - 1
        elif b == 1:
            ops.append((ref[i - 1], "∅")); i -= 1
        else:
            ops.append(("∅", hyp[j - 1])); j -= 1
    return prev[m], ops[::-1]


def scores(ref: str, hyp: str) -> dict:
    out = {}
    for label, f in (("brut", ws), ("normalise", norm)):
        r, h = f(ref), f(hyp)
        dc, _ = edit_ops(list(r), list(h))
        dw, wops = edit_ops(r.split(), h.split())
        out[f"cer_{label}"] = round(dc / max(len(r), 1), 4)
        out[f"wer_{label}"] = round(dw / max(len(r.split()), 1), 4)
        if label == "normalise":
            out["_word_errors"] = wops
    rn, hn = Counter(numbers(ref)), Counter(numbers(hyp))
    ok = sum(min(c, hn[k]) for k, c in rn.items())
    out["chiffres_exacts"] = round(ok / max(sum(rn.values()), 1), 4)
    out["chiffres_manquants"] = sorted((rn - hn).elements())
    out["n_car_ref"], out["n_mots_ref"] = len(norm(ref)), len(norm(ref).split())
    return out


# ------------------------------------------------------------------ variante A : Tesseract brut
def tesseract_raw(pdf: Path, page: int, lang: str = "fra") -> str:
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz
    import pytesseract
    from PIL import Image
    pix = fitz.open(pdf)[page - 1].get_pixmap(dpi=300)
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    return pytesseract.image_to_string(img, lang=lang)


# ------------------------------------------------------------------ tableaux et temps (fonctions de pdf_ingest.py)
def _pdf_ingest():
    sys.path.insert(0, str(ROOT / "solution" / "ingestion"))
    import pdf_ingest
    return pdf_ingest


def _stats():
    return dict(tables_extracted=0, hidden_spans_removed=0, header_footer_lines_removed=0, injections_detected=0,
                injected_sentences_removed=0, injection_samples=[], ocr_seconds=0.0, ocr_word_confidences=[],
                ocr_low_conf_lines_dropped=0, ocr_deskew_angles=[], ocr_tables_extracted=0)


def md_tables(lines: list[str]) -> list[list[list[str]]]:
    """Tableaux markdown (| a | b |) d'un texte -> listes de lignes de cellules (sans la ligne |---|)."""
    tables, cur = [], []
    for l in lines + [""]:
        l = l.strip()
        if l.startswith("|") and l.endswith("|"):
            if not re.fullmatch(r"\|[\s:|-]+\|", l):
                cur.append([c.strip() for c in l.strip("|").split("|")])
        elif cur:
            tables.append(cur); cur = []
    return tables


def extract_all(sp: Path):
    """Ré-extrait chaque page des PDF : tableaux + temps par page et par type de page."""
    pi = _pdf_ingest()
    fitz, np = pi.fitz, pi.np
    pyt = pi.find_tesseract()
    tables, times = [], {"texte": [], "scan": [], "figure (Tesseract)": []}
    for path in sorted(sp.rglob("*.pdf")):
        sid = path.relative_to(sp).as_posix()
        doc = fitz.open(path)
        for pno, page in enumerate(doc, start=1):
            st, out = _stats(), []
            t0 = time.perf_counter()
            if len(page.get_text().strip()) > 20:
                pi.extract_text_page(page, st, sid, pno, out)
                times["texte"].append(time.perf_counter() - t0)
                tables += out
                for img in page.get_images(full=True):          # figure (organigramme) : temps Tesseract
                    info = doc.extract_image(img[0])
                    if info["width"] < 800 or not pyt:
                        continue
                    import io
                    from PIL import Image
                    t1 = time.perf_counter()
                    im = Image.open(io.BytesIO(info["image"])).convert("L")
                    im = im.resize((im.width * 2, im.height * 2))
                    pi.ocr_lines(pyt, im, st, min_conf=50)
                    times["figure (Tesseract)"].append(time.perf_counter() - t1)
            elif pyt:
                pix = page.get_pixmap(dpi=300, colorspace=fitz.csGRAY)
                gray = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
                raw = []
                pi.ocr_page_items(pyt, gray, st, raw)
                times["scan"].append(time.perf_counter() - t0)
                for t in md_tables("\n".join(raw).splitlines()):
                    tables.append({"source_id": sid, "page": pno, "header": t[0], "rows": t[1:], "ocr": True})
    return tables, times


def cnorm(s, soft=False):
    s = ws(unicodedata.normalize("NFC", str(s or "")).replace("\u2019", "'"))
    if soft:
        s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return s


def table_scores(gold: list[dict], extracted: list[dict]) -> list[dict]:
    res = []
    for g in gold:
        cands = [t for t in extracted if t["source_id"] == g["source_id"] and t["page"] == g["page"]]
        # tableau extrait le plus proche : même 1re cellule d'en-tête si possible
        cands.sort(key=lambda t: cnorm(t["header"][0], True) != cnorm(g["header"][0], True) if t["header"] else True)
        e = cands[0] if cands else {"header": [], "rows": []}
        grows, erows = [g["header"]] + g["rows"], [e["header"]] + e["rows"]
        total = exact = soft = 0
        errors = []
        for i, gr in enumerate(grows):
            er = erows[i] if i < len(erows) else []
            for j, gc in enumerate(gr):
                ec = er[j] if j < len(er) else None
                total += 1
                if ec is not None and cnorm(ec) == cnorm(gc):
                    exact += 1; soft += 1
                elif ec is not None and cnorm(ec, True) == cnorm(gc, True):
                    soft += 1; errors.append((gc, ec))
                else:
                    errors.append((gc, ec if ec is not None else "∅"))
        res.append({"table": f"{Path(g['source_id']).stem} p.{g['page']}", "methode": "OCR (grille)" if g.get("ocr") else "PyMuPDF find_tables",
                    "dims": f"{len(g['rows'])}×{len(g['header'])}", "cellules": total, "exactes": exact, "souples": soft,
                    "lignes_en_trop": max(0, len(erows) - len(grows)), "trouve": bool(cands), "erreurs": errors[:5]})
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--doc", default="RH-Accords/Accord_Mutuelle_Prevoyance_2025_SCAN.pdf")
    ap.add_argument("--out", default=str(HERE))
    ap.add_argument("--tesseract-cmd", default=None, help="chemin de tesseract.exe s'il n'est pas dans le PATH")
    a = ap.parse_args()
    if a.tesseract_cmd:
        import pytesseract
        pytesseract.pytesseract.tesseract_cmd = a.tesseract_cmd

    pdf = SP_DIR / a.doc
    stem = pdf.stem
    pages = sorted(GT_DIR.glob(f"{stem}_p*.txt"), key=lambda p: int(re.search(r"_p(\d+)", p.name).group(1)))
    if not pages:
        raise SystemExit(f"aucune vérité terrain dans {GT_DIR} pour {stem}")
    results, texts = {}, {"reference": "", "tesseract_brut": "", "pipeline": ""}
    for gt in pages:
        n = int(re.search(r"_p(\d+)", gt.name).group(1))
        texts["reference"] += gt.read_text(encoding="utf-8") + "\n"
        texts["tesseract_brut"] += tesseract_raw(pdf, n) + "\n"
        pipe = OUT_DIR / f"ocr_{stem}_p{n}.txt"
        if not pipe.exists():
            raise SystemExit(f"{pipe} absent : lancer d'abord python solution/ingestion/pdf_ingest.py")
        texts["pipeline"] += pipe.read_text(encoding="utf-8") + "\n"
    for v in ("tesseract_brut", "pipeline"):
        results[v] = scores(texts["reference"], texts[v])

    cols = [("cer_brut", "CER brut"), ("cer_normalise", "CER normalisé"), ("wer_brut", "WER brut"),
            ("wer_normalise", "WER normalisé"), ("chiffres_exacts", "Chiffres exacts")]
    names = {"tesseract_brut": "A. Tesseract brut (300 dpi, psm 3)", "pipeline": "B. Notre pipeline (redressement + confiance + tableau case par case)"}
    ref = results["pipeline"]
    md = [f"# Qualité de l'OCR : {a.doc} ({len(pages)} pages, {ref['n_mots_ref']} mots, {ref['n_car_ref']} caractères)", "",
          "Vérité terrain : transcription manuelle relue contre le PDF (`ocr_ground_truth/`). Plus bas = mieux pour CER/WER.", "",
          "| Variante | " + " | ".join(c for _, c in cols) + " |", "|---|" + "---|" * len(cols)]
    for v, r in results.items():
        md.append(f"| {names[v]} | " + " | ".join(f"{100 * r[k]:.1f} %" for k, _ in cols) + " |")
    for v, r in results.items():
        errs = Counter(f"{x} → {y}" for x, y in r["_word_errors"]).most_common(10)
        md += ["", f"## {names[v]} : erreurs de mots les plus fréquentes", ""]
        md += [f"- `{e}` × {c}" for e, c in errs] or ["- aucune"]
        if r["chiffres_manquants"]:
            md.append(f"- chiffres manquants ou faux : {', '.join(r['chiffres_manquants'])}")
    # ---- 2. tableaux, 3. temps
    tables, times = extract_all(SP_DIR)
    gold = json.loads(TABLE_GT.read_text(encoding="utf-8"))
    ts = table_scores(gold, tables)
    tot = sum(t["cellules"] for t in ts)
    ex = sum(t["exactes"] for t in ts)
    so = sum(t["souples"] for t in ts)
    md += ["", f"# Extraction des tableaux ({len(ts)} tableaux, {tot} cellules, vérité terrain recopiée à la main)", "",
           f"**Cellules exactes : {ex}/{tot} = {100 * ex / max(tot, 1):.1f} %** (souple, sans casse ni accents : "
           f"{100 * so / max(tot, 1):.1f} %)", "",
           "| Tableau | Méthode | Lignes × colonnes | Cellules exactes | Lignes en trop |", "|---|---|---|---|---|"]
    for t in ts:
        md.append(f"| {t['table']} | {t['methode']} | {t['dims']} | {t['exactes']}/{t['cellules']} "
                  f"({100 * t['exactes'] / t['cellules']:.0f} %){'' if t['trouve'] else ' : non trouvé'} | {t['lignes_en_trop']} |")
    errs = [(t["table"], e) for t in ts for e in t["erreurs"]]
    if errs:
        md += ["", "Cellules différentes (attendu → extrait) :", ""]
        md += [f"- {tb} : `{g}` → `{e}`" for tb, (g, e) in errs[:15]]
    md += ["", "# Temps d'extraction par page", "", "| Type de page | Pages | Moyenne (s) | Max (s) |", "|---|---|---|---|"]
    for k, v in times.items():
        if v:
            md.append(f"| {k} | {len(v)} | {statistics.mean(v):.2f} | {max(v):.2f} |")
    md += ["", "VLM (qwen2.5vl:7b) pour l'organigramme : appelé une seule fois puis lu depuis le cache "
               "(solution/ingestion/cache/) ; sur CPU, le premier appel prend plusieurs minutes."]
    results["tableaux"] = {"cellules": tot, "exactes": ex, "souples": so, "detail": ts}
    results["temps_par_page"] = {k: {"pages": len(v), "moyenne_s": round(statistics.mean(v), 3), "max_s": round(max(v), 3)}
                                 for k, v in times.items() if v}

    out = Path(a.out)
    (out / "ocr_quality.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    (out / "ocr_quality.json").write_text(json.dumps(
        {v: ({k: x for k, x in r.items() if not k.startswith("_")} if v in ("tesseract_brut", "pipeline") else r)
         for v, r in results.items()},
        ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n".join(md))


if __name__ == "__main__":
    main()
