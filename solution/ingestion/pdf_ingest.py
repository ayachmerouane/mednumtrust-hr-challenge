#!/usr/bin/env python3
"""Extraction, nettoyage et découpage des PDF SharePoint (data/sharepoint/**/*.pdf).

Usage (depuis la racine du repo) :
    python solution/ingestion/pdf_ingest.py
    python solution/ingestion/pdf_ingest.py --strategy fixed
    python solution/ingestion/pdf_ingest.py --no-vlm          # organigramme lu par Tesseract au lieu du VLM
    python solution/ingestion/pdf_ingest.py --refresh-vlm     # rappeler le VLM même si sa réponse est en cache

Le VLM n'est appelé qu'une fois : sa réponse est gardée dans solution/ingestion/cache/ et réutilisée ensuite.

Sorties (dans solution/ingestion/out/) :
    chunks_pdf_<strategy>.jsonl   un chunk par ligne (même format que chunks_html_*.jsonl)
    tables_pdf.jsonl              chaque tableau extrait (document, page, en-têtes, lignes) -> futures tables kb.*
    ocr_<fichier>_p<N>.txt        texte OCR brut, pour le calcul CER/WER sur une page transcrite à la main
    pdf_report_<strategy>.json    chiffres pour le rapport

Dépendances : pymupdf ; pytesseract + pillow + binaire Tesseract (fra) pour le scan ;
Ollama avec qwen2.5vl:7b (facultatif) pour l'organigramme.
"""
import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import statistics
import sys
import time
import urllib.request
from collections import Counter
from pathlib import Path

try:
    import pymupdf as fitz
except ImportError:  # anciennes versions de PyMuPDF
    import fitz
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from html_ingest import INJECTION_RE, neutralize, norm_ws  # même filet anti-injection que le HTML

ROOT = Path(__file__).resolve().parents[2]
SP_DIR = ROOT / "data" / "sharepoint"
OUT_DIR = Path(__file__).resolve().parent / "out"
CACHE_DIR = Path(__file__).resolve().parent / "cache"   # réponses du VLM (à commiter : évite de relancer le modèle)

HEADER_MARGIN = 50        # pt : zone d'en-tête / pied de page (page A4 = 842 pt de haut)
MIN_VISIBLE_SIZE = 4.0    # pt : en dessous, le texte est considéré comme invisible
HEADING_RE = re.compile(r"^(\d{1,2}\.\s+\S|article\s+\d+\b|annexe\b)", re.I)
VLM_PROMPT = (
    "Cette image est l'organigramme et la liste des instances de gouvernance d'une entreprise. "
    "Retranscris en français, sous forme de phrases factuelles courtes (une par ligne), TOUT le texte visible : "
    "chaque direction avec son responsable, puis chaque comité ou instance avec qui le préside ou le pilote, "
    "sa composition et sa fréquence de réunion, puis les notes en bas de l'image. "
    "N'invente rien, ne résume pas, n'ajoute aucun commentaire."
)


# ----------------------------------------------------------------------------- outils
def find_tesseract():
    try:
        import pytesseract
    except ImportError:
        return None
    exe = shutil.which("tesseract")
    for cand in [exe, r"C:\Program Files\Tesseract-OCR\tesseract.exe", r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"]:
        if cand and Path(cand).exists():
            pytesseract.pytesseract.tesseract_cmd = cand
            return pytesseract
    return None


def is_hidden_span(span):
    c = span["color"]
    r, g, b = (c >> 16) & 255, (c >> 8) & 255, c & 255
    return span["size"] < MIN_VISIBLE_SIZE or min(r, g, b) >= 240  # trop petit ou blanc sur blanc


def inside(bbox, rect, tol=2):
    x0, y0, x1, y1 = bbox
    return x0 >= rect[0] - tol and y0 >= rect[1] - tol and x1 <= rect[2] + tol and y1 <= rect[3] + tol


def cell(v):
    return norm_ws(str(v or "").replace("\n", " ")).replace("|", "/")


def table_markdown(rows):
    rows = [[cell(c) for c in r] for r in rows if any(c for c in r)]
    if not rows:
        return ""
    w = max(len(r) for r in rows)
    rows = [r + [""] * (w - len(r)) for r in rows]
    return "\n".join(["| " + " | ".join(rows[0]) + " |", "|" + "---|" * w] + ["| " + " | ".join(r) + " |" for r in rows[1:]])


# ----------------------------------------------------------------------------- PDF avec texte
def extract_text_page(page, stats, sid, pno, tables_out):
    """Renvoie une liste d'éléments ordonnés : ("title"|"heading"|"para"|"table", texte, y)."""
    H = page.rect.height
    items = []
    # Tableaux -> markdown (les spans situés dans un tableau ne sont pas répétés dans le texte)
    trects = []
    for t in page.find_tables().tables:
        rows = t.extract()
        # cellules invisibles éventuelles : on filtre via neutralize plus bas
        md = table_markdown(rows)
        if md:
            trects.append(t.bbox)
            items.append(("table", md, t.bbox[1]))
            tables_out.append({"source_id": sid, "page": pno, "header": [cell(c) for c in rows[0]],
                               "rows": [[cell(c) for c in r] for r in rows[1:]]})
            stats["tables_extracted"] += 1

    para, last_y1, last_kind = [], None, None

    def flush():
        nonlocal para
        if para:
            items.append(("para", " ".join(para), para_y))
            para = []

    para_y = 0
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            spans = []
            for s in line["spans"]:
                if not s["text"].strip():
                    continue
                if is_hidden_span(s):
                    stats["hidden_spans_removed"] += 1
                    if INJECTION_RE.search(s["text"]):
                        stats["injections_detected"] += 1
                        stats["injection_samples"].append((sid, pno, s["text"][:160]))
                    continue
                spans.append(s)
            if not spans:
                continue
            bbox = line["bbox"]
            if bbox[1] < HEADER_MARGIN or bbox[3] > H - HEADER_MARGIN:
                stats["header_footer_lines_removed"] += 1
                continue
            if any(inside(bbox, r) for r in trects):
                continue
            text = norm_ws("".join(s["text"] for s in spans))
            size = max(s["size"] for s in spans)
            bold = any("bold" in s["font"].lower() or (s["flags"] & 16) for s in spans)
            kind = "title" if bold and size >= 15 else "heading" if (bold and size >= 11) or HEADING_RE.match(text) and bold else "para"
            if kind == "para":
                gap = bbox[1] - last_y1 if last_y1 is not None else 99
                if last_kind != "para" or gap > size * 0.9:
                    flush(); para_y = bbox[1]
                para.append(text)
            else:
                flush()
                if kind == "title" and items and items[-1][0] == "title" and bbox[1] - last_y1 < 12:
                    items[-1] = ("title", items[-1][1] + " " + text, items[-1][2])  # titre sur 2 lignes
                else:
                    items.append((kind, text, bbox[1]))
            last_y1, last_kind = bbox[3], kind
    flush()
    items.sort(key=lambda x: x[2])
    return items


# ----------------------------------------------------------------------------- OCR / VLM
def deskew(gray):
    """Redresse un scan (angle trouvé par variance du profil horizontal, entre -3° et +3°)."""
    from PIL import Image
    img = Image.fromarray(gray)
    small = img.resize((max(1, gray.shape[1] // 4), max(1, gray.shape[0] // 4)))
    angles = np.arange(-3, 3.01, 0.1)
    best = max(angles, key=lambda ang: np.var((np.array(small.rotate(ang, fillcolor=255)) < 160).sum(axis=1)))
    return np.array(img.rotate(best, fillcolor=255, resample=Image.BICUBIC)), round(float(best), 2)


def _runs(idx, gap=3):
    out = []
    for i in idx:
        if out and i - out[-1][-1] <= gap:
            out[-1].append(i)
        else:
            out.append([i])
    return [(g[0] + g[-1]) // 2 for g in out]


def find_grid_tables(gray):
    """Tableaux à bordures d'un scan redressé : [(lignes_y, colonnes_x)]."""
    dark = gray < 160
    H, W = dark.shape
    hlines = _runs(np.where(dark.sum(axis=1) > 0.5 * W)[0])
    groups, cur = [], []
    for y in hlines:
        if cur and y - cur[-1] > 0.06 * H:
            groups.append(cur); cur = []
        cur.append(y)
    groups.append(cur)
    tables = []
    for ys in groups:
        if len(ys) < 3:
            continue
        span = dark[ys[0]:ys[-1] + 1]
        xs = _runs(np.where(span.sum(axis=0) > 0.85 * (ys[-1] - ys[0]))[0])
        if len(xs) >= 2:
            tables.append((ys, xs))
    return tables


def ocr_lines(pyt, img, stats, min_conf=60):
    """OCR ligne par ligne ; les lignes de confiance moyenne < min_conf (tampons, signatures, bruit) sont écartées."""
    t0 = time.time()
    d = pyt.image_to_data(img, lang="fra", config="--psm 3", output_type=pyt.Output.DICT)
    stats["ocr_seconds"] += time.time() - t0
    lines = {}
    for i, w in enumerate(d["text"]):
        if not w.strip() or float(d["conf"][i]) < 0:
            continue
        key = (d["block_num"][i], d["par_num"][i], d["line_num"][i])
        lines.setdefault(key, []).append((w, float(d["conf"][i]), d["top"][i]))
    out, confs = [], []
    for key, ws in lines.items():
        conf = statistics.mean(c for _, c, _ in ws)
        text = " ".join(w for w, _, _ in ws)
        if conf < min_conf or len(re.sub(r"\W", "", text)) < 2:
            stats["ocr_low_conf_lines_dropped"] += 1
            continue
        confs.extend(c for _, c, _ in ws)
        out.append((key, min(t for _, _, t in ws), text))
    stats["ocr_word_confidences"].extend(confs)
    return out


def ocr_page_items(pyt, gray, stats, raw_dump):
    """Scan -> éléments ordonnés : titres « Article N », paragraphes, tableaux (lus cellule par cellule)."""
    from PIL import Image
    gray, angle = deskew(gray)
    stats["ocr_deskew_angles"].append(angle)
    img = Image.fromarray(gray)
    tables = find_grid_tables(gray)
    items, segments, top = [], [], 0
    for ys, xs in tables:
        segments.append((top, ys[0] - 5)); top = ys[-1] + 5
    segments.append((top, gray.shape[0]))
    for k, (y0, y1) in enumerate(segments):
        if y1 - y0 > 20:
            seg = img.crop((0, y0, gray.shape[1], y1))
            prev_par = None
            for key, ytop, text in ocr_lines(pyt, seg, stats):
                raw_dump.append(text)
                if re.fullmatch(r"(MEDNUM\s*TRUST|[|\[\]_—-]+)", text, re.I):
                    continue
                y = y0 + ytop
                if HEADING_RE.match(text):
                    items.append(("heading", text, y)); prev_par = None
                elif re.match(r"^(ACCORD|AVENANT)\b", text) and text.isupper():
                    items.append(("title", text, y)); prev_par = None
                elif text.startswith("- ") or key[:2] != prev_par or not items or items[-1][0] != "para":
                    items.append(("para", text, y)); prev_par = key[:2]
                else:
                    items[-1] = ("para", items[-1][1] + " " + text, items[-1][2])
        if k < len(tables):
            ys, xs = tables[k]
            rows = []
            for r in range(len(ys) - 1):
                row = []
                for c in range(len(xs) - 1):
                    box = (xs[c] + 8, ys[r] + 8, xs[c + 1] - 8, ys[r + 1] - 8)
                    row.append(pyt.image_to_string(img.crop(box), lang="fra", config="--psm 7").strip())
                rows.append(row)
            md = table_markdown(rows)
            raw_dump.append(md)
            items.append(("table", md, ys[0]))
            stats["ocr_tables_extracted"] += 1
    return items, len(tables)


def vlm_describe(img_bytes, model, url, timeout=1800):
    payload = {"model": model, "stream": False, "options": {"temperature": 0},
               "messages": [{"role": "user", "content": VLM_PROMPT, "images": [base64.b64encode(img_bytes).decode()]}]}
    req = urllib.request.Request(url.rstrip("/") + "/api/chat", data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())["message"]["content"]


# ----------------------------------------------------------------------------- découpage
def chunk_by_headings(items, doc_title):
    """items = [(page, kind, text)] -> un chunk par titre de section, tableau gardé dans sa section."""
    chunks, cur_head, cur_page, buf = [], None, None, []

    def flush():
        body = norm_ws("\n".join(buf))
        if body:
            trail = " > ".join(x for x in (doc_title, cur_head) if x)
            loc = f"p.{cur_page}" + (f" §{cur_head}" if cur_head else "")
            chunks.append({"heading_path": trail, "locator": loc, "page": cur_page, "text": f"{trail}\n\n{body}"})

    for page, kind, text in items:
        if kind == "title":
            continue
        if kind == "heading":
            flush(); buf, cur_head, cur_page = [], text, page
            continue
        if cur_page is None:
            cur_page = page
        if not buf and cur_head is None and cur_page != page:
            cur_page = page
        buf.append(text)
    flush()
    return chunks


def chunk_fixed(items, doc_title, size, overlap):
    words, pages = [], []
    for page, kind, text in items:
        for w in text.split(" "):
            words.append(w); pages.append(page)
    chunks, start = [], 0
    while start < len(words):
        end = min(len(words), start + size)
        chunks.append({"heading_path": doc_title, "locator": f"p.{pages[start]}", "page": pages[start],
                       "text": f"{doc_title}\n\n" + " ".join(words[start:end])})
        if end >= len(words):
            break
        start += size - overlap
    return chunks


# ----------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--strategy", choices=["headers", "fixed"], default="headers")
    ap.add_argument("--chunk-words", type=int, default=80)
    ap.add_argument("--overlap-words", type=int, default=15)
    ap.add_argument("--no-ocr", action="store_true", help="ne pas traiter le scan")
    ap.add_argument("--no-vlm", action="store_true", help="lire l'organigramme avec Tesseract au lieu du VLM")
    ap.add_argument("--vlm-model", default=os.getenv("VLM_MODEL", "qwen2.5vl:7b"))
    ap.add_argument("--vlm-timeout", type=int, default=int(os.getenv("VLM_TIMEOUT", "1800")), help="secondes")
    ap.add_argument("--refresh-vlm", action="store_true", help="ignorer le cache et rappeler le VLM")
    ap.add_argument("--ollama-url", default=os.getenv("OLLAMA_URL", "http://localhost:11434"))
    ap.add_argument("--sharepoint", default=str(SP_DIR))
    ap.add_argument("--out", default=str(OUT_DIR))
    a = ap.parse_args()

    sp, out = Path(a.sharepoint), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    manifest = {d["source_id"]: d for d in json.loads((sp / "sharepoint_manifest.json").read_text(encoding="utf-8"))}
    pyt = None if a.no_ocr and a.no_vlm else find_tesseract()

    stats = dict(pdfs=0, pages=0, text_pages=0, ocr_pages=0, figures=0, tables_extracted=0, hidden_spans_removed=0,
                 header_footer_lines_removed=0, injections_detected=0, injected_sentences_removed=0, suspect_chunks=0,
                 ocr_seconds=0.0, ocr_word_confidences=[], ocr_low_conf_lines_dropped=0, ocr_deskew_angles=[], ocr_tables_extracted=0, vlm_used=[], skipped=[], injection_samples=[],
                 seconds_per_page={}, per_doc={})
    all_chunks, tables_out = [], []

    for path in sorted(sp.rglob("*.pdf")):
        sid = path.relative_to(sp).as_posix()
        m = manifest.get(sid, {})
        doc = fitz.open(path)
        t0 = time.time()
        title = m.get("title") or path.stem
        items = []  # (page, kind, text)
        for pno, page in enumerate(doc, start=1):
            stats["pages"] += 1
            has_text = len(page.get_text().strip()) > 20
            if has_text:
                stats["text_pages"] += 1
                for kind, text, _ in extract_text_page(page, stats, sid, pno, tables_out):
                    items.append((pno, kind, text))
                # Grande image dans une page texte (organigramme) -> VLM, sinon OCR de l'image
                for img in page.get_images(full=True):
                    info = doc.extract_image(img[0])
                    if info["width"] < 800:
                        continue  # logo
                    stats["figures"] += 1
                    # Tesseract sur l'image (toujours, pour la comparaison OCR contre VLM du rapport)
                    tess = None
                    if pyt:
                        from PIL import Image
                        import io
                        im = Image.open(io.BytesIO(info["image"])).convert("L")
                        im = im.resize((im.width * 2, im.height * 2))
                        tess = "\n".join(t for _, _, t in ocr_lines(pyt, im, stats, min_conf=50))
                        (out / f"figure_{path.stem}_p{pno}_tesseract.txt").write_text(tess, encoding="utf-8")
                    # VLM : appelé une seule fois, réponse gardée en cache (clé = empreinte de l'image + modèle)
                    desc, how = None, None
                    if not a.no_vlm:
                        digest = hashlib.sha256(info["image"]).hexdigest()[:16]
                        cache = CACHE_DIR / f"vlm_{path.stem}_p{pno}_{re.sub(r'[^\w.-]', '_', a.vlm_model)}_{digest}.txt"
                        if cache.exists() and not a.refresh_vlm:
                            desc, how = cache.read_text(encoding="utf-8"), f"{a.vlm_model} (cache)"
                        else:
                            print(f"  Lecture de l'organigramme par {a.vlm_model} (une seule fois, jusqu'à {a.vlm_timeout} s)...")
                            try:
                                t_vlm = time.time()
                                desc, how = vlm_describe(info["image"], a.vlm_model, a.ollama_url, a.vlm_timeout), a.vlm_model
                                CACHE_DIR.mkdir(parents=True, exist_ok=True)
                                cache.write_text(desc, encoding="utf-8")
                                stats["vlm_seconds"] = round(time.time() - t_vlm, 1)
                            except Exception as e:  # Ollama absent, modèle non téléchargé ou trop lent
                                print(f"  [VLM indisponible pour {sid} : {e.__class__.__name__}] -> repli sur Tesseract")
                    if desc is None and tess:
                        desc, how = tess, "tesseract"
                    if desc:
                        stats["vlm_used"].append((sid, how))
                        items.append((pno, "heading", "Figure : organigramme et instances"))
                        items.append((pno, "para", norm_ws(desc)))
                    else:
                        stats["skipped"].append(f"{sid} p.{pno} figure (ni VLM ni Tesseract)")
            else:
                if a.no_ocr or not pyt:
                    stats["skipped"].append(f"{sid} p.{pno} (scan, OCR désactivé ou Tesseract introuvable)")
                    continue
                stats["ocr_pages"] += 1
                pix = page.get_pixmap(dpi=300, colorspace=fitz.csGRAY)
                gray = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
                raw = []
                page_items, n_tab = ocr_page_items(pyt, gray, stats, raw)
                (out / f"ocr_{path.stem}_p{pno}.txt").write_text("\n".join(raw), encoding="utf-8")
                for kind, t, _ in sorted(page_items, key=lambda x: x[2]):
                    items.append((pno, kind, t))
        stats["seconds_per_page"][sid] = round((time.time() - t0) / max(1, len(doc)), 3)
        stats["pdfs"] += 1

        chunks = (chunk_by_headings(items, title) if a.strategy == "headers"
                  else chunk_fixed(items, title, a.chunk_words, a.overlap_words))
        n_doc = 0
        for c in chunks:
            text, n_removed = neutralize(c["text"])
            stats["injected_sentences_removed"] += n_removed
            body = text.split("\n\n", 1)[1].strip() if "\n\n" in text else text
            if not body:
                continue
            suspect = bool(INJECTION_RE.search(text))
            stats["suspect_chunks"] += suspect
            all_chunks.append({
                "chunk_id": f"{sid}#{n_doc}", "source_id": sid, "position": n_doc, "locator": c["locator"],
                "page": c["page"], "heading_path": c["heading_path"], "text": text, "n_words": len(text.split()),
                "injections_removed": n_removed, "status": m.get("status", "unknown"), "version": m.get("version"),
                "modified": m.get("modified"), "lang": m.get("language", "fr"), "title": title,
                "suspect": suspect, "strategy": a.strategy, "file_type": "pdf",
            })
            n_doc += 1
        stats["per_doc"][sid] = {"status": m.get("status"), "pages": len(doc), "chunks": n_doc}

    with (out / f"chunks_pdf_{a.strategy}.jsonl").open("w", encoding="utf-8") as f:
        for c in all_chunks:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")
    with (out / "tables_pdf.jsonl").open("w", encoding="utf-8") as f:
        for t in tables_out:
            f.write(json.dumps(t, ensure_ascii=False) + "\n")

    lens = [c["n_words"] for c in all_chunks] or [0]
    report = {
        "strategy": a.strategy, "pdfs": stats["pdfs"], "pages": stats["pages"], "text_pages": stats["text_pages"],
        "ocr_pages": stats["ocr_pages"], "figures": stats["figures"], "chunks": len(all_chunks),
        "avg_chunk_words": round(statistics.mean(lens), 1), "max_chunk_words": max(lens),
        "tables_extracted": stats["tables_extracted"], "header_footer_lines_removed": stats["header_footer_lines_removed"],
        "hidden_spans_removed": stats["hidden_spans_removed"], "injections_detected": stats["injections_detected"],
        "injected_sentences_removed": stats["injected_sentences_removed"], "suspect_chunks": stats["suspect_chunks"],
        "ocr_seconds_total": round(stats["ocr_seconds"], 1),
        "ocr_mean_word_confidence": round(statistics.mean(stats["ocr_word_confidences"]), 1) if stats["ocr_word_confidences"] else None,
        "ocr_low_conf_lines_dropped": stats["ocr_low_conf_lines_dropped"], "ocr_deskew_angles": stats["ocr_deskew_angles"],
        "ocr_tables_extracted": stats["ocr_tables_extracted"],
        "figure_reader": stats["vlm_used"], "vlm_seconds": stats.get("vlm_seconds"), "seconds_per_page": stats["seconds_per_page"],
        "skipped": stats["skipped"], "injection_samples": stats["injection_samples"], "per_doc": stats["per_doc"],
    }
    (out / f"pdf_report_{a.strategy}.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"{len(all_chunks)} chunks écrits dans {out / f'chunks_pdf_{a.strategy}.jsonl'}")
    for k in ("pdfs", "pages", "ocr_pages", "figures", "avg_chunk_words", "tables_extracted",
              "header_footer_lines_removed", "hidden_spans_removed", "injections_detected",
              "injected_sentences_removed", "suspect_chunks", "ocr_mean_word_confidence", "ocr_tables_extracted",
              "ocr_low_conf_lines_dropped", "ocr_deskew_angles", "figure_reader", "skipped"):
        print(f"  {k}: {report[k]}")


if __name__ == "__main__":
    main()
