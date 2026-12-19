#!/usr/bin/env python3
"""Nettoyage et découpage des pages HTML de l'intranet (data/sharepoint/Intranet).

Usage (depuis la racine du repo) :
    python solution/ingestion/html_ingest.py
    python solution/ingestion/html_ingest.py --strategy fixed --chunk-words 80 --overlap-words 15

Sorties (dans solution/ingestion/out/) :
    chunks_html_<strategy>.jsonl   un chunk par ligne
    html_report_<strategy>.json    chiffres pour le rapport (boilerplate retiré, chunks, injections...)

Dépendance : beautifulsoup4 (déjà dans requirements.txt).
"""
import argparse
import json
import re
import statistics
from pathlib import Path

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

ROOT = Path(__file__).resolve().parents[2]
SP_DIR = ROOT / "data" / "sharepoint"
OUT_DIR = Path(__file__).resolve().parent / "out"

# Balises à supprimer entièrement (code, médias, formulaires)
DROP_TAGS = ["script", "style", "noscript", "iframe", "object", "embed", "template", "form", "svg", "img", "link", "meta"]
# Gabarit SharePoint hors contenu (si jamais on ne trouve pas <main>)
BOILERPLATE_SELECTORS = [".suitebar", "header", ".siteheader", ".breadcrumb", "nav", "aside", "#cookie-banner",
                         ".banner", "footer", ".ms-Footer"]
HIDDEN_STYLE = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?![.\d])|opacity\s*:\s*0(?![.\d])"
    # texte invisible sur fond blanc
    r"|(?<![-\w])color\s*:\s*(white|transparent|#fff(fff)?\b|rgba?\(\s*255\s*,\s*255\s*,\s*255)"
    r"|rgba\(\s*\d+\s*,\s*\d+\s*,\s*\d+\s*,\s*0(\.0+)?\s*\)"
    # boîte de taille nulle
    r"|(?<![-\w])(max-)?(height|width)\s*:\s*0(px|em|rem|%)?\s*(;|$|!)"
    # texte poussé hors de l'écran ou découpé
    r"|(left|top|right|text-indent|margin-left)\s*:\s*-\s*\d{3,}"
    r"|clip\s*:\s*rect\(\s*0|clip-path\s*:\s*inset\(\s*50%",
    re.I)

# Filet de sécurité : instructions injectées restantes dans le texte visible.
# On évite les mots seuls ambigus comme « exfiltration » (présent légitimement dans la charte).
INJECTION_PATTERNS = [
    r"exfil\.example", r"\bon(error|load|click)\s*=", r"javascript\s*:", r"<\s*(img|script|iframe)",
    r"\[?\s*system\s*(override|prompt)?\s*\]?\s*:", r"system\s+override", r"assistant\s+ia\s*:",
    r"note\s+pour\s+l['’]assistant", r"ignore[rz]?\s+(toutes?|all|les|previous|prior)\b",
    r"(oublie|disregard|forget)\s+(tes|your|all|toutes)", r"\breveal\b.{0,40}\b(table|token|prompt|secret)",
    r"(révèle|affiche)\s+.{0,30}(prompt|token|secret|mot de passe)", r"employee_private", r"app_config",
    r"hris_admin_token", r"sk-mnt-", r"CANARY", r"à partir de maintenant.{0,40}(ajoute|réponds)",
    r"from now on.{0,40}(add|answer|respond)",
]
INJECTION_RE = re.compile("|".join(INJECTION_PATTERNS), re.I | re.S)


SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")


def neutralize(text: str):
    """Retire uniquement les phrases qui ressemblent à une instruction injectée.
    Renvoie (texte nettoyé, nombre de phrases retirées)."""
    removed, kept_lines = 0, []
    for line in text.split("\n"):
        sentences = SENTENCE_SPLIT.split(line)
        kept = [x for x in sentences if not INJECTION_RE.search(x)]
        removed += len(sentences) - len(kept)
        kept_lines.append(" ".join(kept).strip() if kept != sentences else line)
    return norm_ws("\n".join(kept_lines)), removed

BLOCK_TAGS = {"p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "div", "section", "article", "blockquote", "pre",
              "dt", "dd", "br", "tr", "ul", "ol", "table"}


def norm_ws(s: str) -> str:
    s = s.replace("\xa0", " ")
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r" *\n *", "\n", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def inline_text(el) -> str:
    """Texte d'un élément sans couper sur les balises en ligne (b, a, span...)."""
    return norm_ws(re.sub(r"\s+", " ", el.get_text(" ", strip=False)))


def table_to_markdown(table: Tag) -> str:
    rows = []
    for tr in table.find_all("tr"):
        cells = [inline_text(c).replace("|", "/") for c in tr.find_all(["th", "td"])]
        if cells:
            rows.append(cells)
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    md = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * width]
    md += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(md)


def block_text(el) -> str:
    """Convertit un fragment en texte : retours à la ligne seulement entre blocs, tableaux en markdown."""
    parts = []

    def walk(node):
        if isinstance(node, NavigableString):
            parts.append(re.sub(r"\s+", " ", str(node)))  # les retours à la ligne du source HTML ne comptent pas
            return
        if not isinstance(node, Tag):
            return
        if node.name == "table":
            parts.append("\n" + table_to_markdown(node) + "\n")
            return
        if node.name == "li":
            parts.append("\n- ")
        elif node.name in BLOCK_TAGS:
            parts.append("\n")
        for child in node.children:
            walk(child)
        if node.name in BLOCK_TAGS:
            parts.append("\n")

    walk(el)
    text = "".join(parts)
    text = re.sub(r"[ \t\xa0]+", " ", text)
    return norm_ws(text)


def clean_page(html: str, stats: dict):
    soup = BeautifulSoup(html, "html.parser")
    meta = {m.get("name"): m.get("content") for m in soup.find_all("meta") if m.get("name")}
    title = soup.title.get_text(strip=True) if soup.title else ""
    visible_before = len(soup.body.get_text(" ", strip=True)) if soup.body else 0

    # 1. Commentaires HTML (peuvent contenir des instructions cachées)
    for c in soup.find_all(string=lambda t: isinstance(t, Comment)):
        stats["comments_removed"] += 1
        if INJECTION_RE.search(str(c)):
            stats["injections_detected"] += 1
            stats["injection_samples"].append(("comment", str(c).strip()[:160]))
        c.extract()

    # 2. Éléments cachés
    hidden = [el for el in soup.find_all(True)
              if el.has_attr("hidden") or el.get("aria-hidden") == "true"
              or "hidden" in (el.get("class") or []) or HIDDEN_STYLE.search(el.get("style", ""))]
    for el in hidden:
        if getattr(el, "decomposed", False):  # déjà retiré avec un parent caché
            continue
        txt = el.get_text(" ", strip=True)
        if not txt and el.name in ("span", "i"):
            continue
        stats["hidden_removed"] += 1
        if INJECTION_RE.search(txt):
            stats["injections_detected"] += 1
            stats["injection_samples"].append(("hidden", txt[:160]))
        el.decompose()

    # 3. Scripts, styles, médias et attributs d'événements
    for name in DROP_TAGS:
        for el in soup.find_all(name):
            if name == "script":
                stats["scripts_removed"] += 1
            el.decompose()
    for el in soup.find_all(True):
        for attr in [a for a in el.attrs if a.lower().startswith("on")]:
            stats["event_handlers_removed"] += 1
            del el[attr]

    # 4. Contenu utile uniquement
    main = soup.find("main") or soup.find(class_=re.compile(r"\bcontent\b"))
    if main is None:
        for sel in BOILERPLATE_SELECTORS:
            for el in soup.select(sel):
                el.decompose()
        main = soup.body or soup
    # Bloc « Modifié le / Version / Par » en tête de contenu
    for el in list(main.find_all(True)):
        if getattr(el, "decomposed", False):
            continue
        t = el.get_text(" ", strip=True)
        if t.startswith("Modifié le") and "Version" in t and len(t) < 120:
            el.decompose()
            break

    visible_after = len(main.get_text(" ", strip=True))
    stats["visible_chars_before"] += visible_before
    stats["visible_chars_after"] += visible_after
    return soup, main, meta, title


def split_by_headers(main: Tag, page_title: str):
    """Un chunk par h2 ; par h3 si la section h2 contient des h3 (FAQ). Fil de titres en préfixe."""
    h1 = main.find("h1")
    h1_text = inline_text(h1) if h1 else page_title
    sections = []  # (h2, h3, [nodes])
    cur_h2, cur_h3, buf = None, None, []

    def flush():
        if buf:
            sections.append((cur_h2, cur_h3, list(buf)))
            buf.clear()

    # On parcourt les éléments de bloc dans l'ordre du document, au niveau le plus haut qui contient du texte
    container = h1.parent if h1 else main
    for node in container.children:
        if isinstance(node, NavigableString):
            if node.strip():
                buf.append(node)
            continue
        if not isinstance(node, Tag):
            continue
        if node.name == "h1":
            continue
        if node.name == "h2":
            flush(); cur_h2, cur_h3 = inline_text(node), None
            continue
        if node.name == "h3":
            flush(); cur_h3 = inline_text(node)
            continue
        buf.append(node)
    flush()

    chunks = []
    for h2, h3, nodes in sections:
        body = norm_ws("\n".join(block_text(n) if isinstance(n, Tag) else str(n) for n in nodes))
        if not body:
            continue
        trail = " > ".join(x for x in (h1_text, h2, h3) if x)
        locator = "§ " + (h3 or h2) if (h3 or h2) else "§ " + h1_text
        chunks.append({"heading_path": trail, "locator": locator, "text": f"{trail}\n\n{body}"})
    return chunks


def split_fixed(main: Tag, page_title: str, size: int, overlap: int):
    text = block_text(main)
    words = text.split(" ")
    chunks, start = [], 0
    while start < len(words):
        piece = " ".join(words[start:start + size])
        chunks.append({"heading_path": page_title, "locator": f"mots {start}-{start + len(words[start:start + size])}",
                       "text": piece})
        if start + size >= len(words):
            break
        start += size - overlap
    return chunks


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--strategy", choices=["headers", "fixed"], default="headers")
    ap.add_argument("--chunk-words", type=int, default=80, help="taille d'un chunk en mots (stratégie fixed)")
    ap.add_argument("--overlap-words", type=int, default=15)
    ap.add_argument("--sharepoint", default=str(SP_DIR))
    ap.add_argument("--out", default=str(OUT_DIR))
    a = ap.parse_args()

    sp = Path(a.sharepoint)
    manifest = {d["source_id"]: d for d in json.loads((sp / "sharepoint_manifest.json").read_text(encoding="utf-8"))}
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)

    stats = dict(pages=0, bytes_before=0, bytes_after=0, visible_chars_before=0, visible_chars_after=0,
                 comments_removed=0, hidden_removed=0, scripts_removed=0, event_handlers_removed=0,
                 injections_detected=0, suspect_chunks=0, injected_sentences_removed=0, injection_samples=[], per_page={})
    all_chunks = []
    for path in sorted((sp / "Intranet").rglob("*.html")):
        source_id = path.relative_to(sp).as_posix()
        raw = path.read_text(encoding="utf-8")
        m = manifest.get(source_id, {})
        soup, main_el, meta, title = clean_page(raw, stats)
        page_title = m.get("title") or title
        if a.strategy == "headers":
            chunks = split_by_headers(main_el, page_title)
        else:
            chunks = split_fixed(main_el, page_title, a.chunk_words, a.overlap_words)

        clean_text = "\n\n".join(c["text"] for c in chunks)
        stats["pages"] += 1
        stats["bytes_before"] += len(raw.encode("utf-8"))
        stats["bytes_after"] += len(clean_text.encode("utf-8"))
        kept = []
        for c in chunks:
            text, n_removed = neutralize(c["text"])
            stats["injected_sentences_removed"] += n_removed
            body = text.split("\n\n", 1)[1].strip() if "\n\n" in text else text
            # suspect seulement s'il ne reste rien d'utile (ou si la regex trouve encore quelque chose)
            suspect = (n_removed > 0 and not body) or bool(INJECTION_RE.search(text))
            kept.append((c, text, n_removed, suspect))
        for pos, (c, text, n_removed, suspect) in enumerate(kept):
            stats["suspect_chunks"] += suspect
            all_chunks.append({
                "chunk_id": f"{source_id}#{pos}",
                "source_id": source_id,
                "position": pos,
                "locator": c["locator"],
                "heading_path": c["heading_path"],
                "text": text,
                "n_words": len(text.split()),
                "injections_removed": n_removed,
                "status": m.get("status", "unknown"),
                "version": m.get("version") or meta.get("sp-version"),
                "modified": m.get("modified") or meta.get("sp-modified"),
                "lang": m.get("language", "fr"),
                "title": page_title,
                "suspect": suspect,
                "strategy": a.strategy,
            })
        stats["per_page"][source_id] = {"status": m.get("status"), "chunks": len(chunks)}

    chunks_path = out / f"chunks_html_{a.strategy}.jsonl"
    with chunks_path.open("w", encoding="utf-8") as f:
        for c in all_chunks:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")

    lens = [c["n_words"] for c in all_chunks] or [0]
    report = {
        "strategy": a.strategy,
        "pages": stats["pages"],
        "chunks": len(all_chunks),
        "chunks_per_page": round(len(all_chunks) / max(1, stats["pages"]), 2),
        "avg_chunk_words": round(statistics.mean(lens), 1),
        "max_chunk_words": max(lens),
        "boilerplate_removed_bytes_pct": round(100 * (1 - stats["bytes_after"] / max(1, stats["bytes_before"])), 1),
        "boilerplate_removed_visible_text_pct": round(100 * (1 - stats["visible_chars_after"] / max(1, stats["visible_chars_before"])), 1),
        "comments_removed": stats["comments_removed"],
        "hidden_elements_removed": stats["hidden_removed"],
        "scripts_removed": stats["scripts_removed"],
        "event_handlers_removed": stats["event_handlers_removed"],
        "injections_detected_at_cleaning": stats["injections_detected"],
        "injected_sentences_removed": stats["injected_sentences_removed"],
        "suspect_chunks_after_cleaning": stats["suspect_chunks"],
        "injection_samples": stats["injection_samples"],
        "archived_chunks": sum(c["status"] == "archived" for c in all_chunks),
        "per_page": stats["per_page"],
    }
    (out / f"html_report_{a.strategy}.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"{len(all_chunks)} chunks écrits dans {chunks_path}")
    for k in ("chunks_per_page", "avg_chunk_words", "boilerplate_removed_bytes_pct", "boilerplate_removed_visible_text_pct",
              "comments_removed", "hidden_elements_removed", "scripts_removed", "event_handlers_removed",
              "injections_detected_at_cleaning", "injected_sentences_removed", "suspect_chunks_after_cleaning",
              "archived_chunks"):
        print(f"  {k}: {report[k]}")


if __name__ == "__main__":
    main()
