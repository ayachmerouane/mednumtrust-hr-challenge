"""Embeddings (contrat commun, piste B) : embed(texts) -> list[list[float]].

bge-m3 via Ollama, dimension 1024, vecteurs normalisés (similarité cosinus = produit scalaire).
Variables d'environnement : OLLAMA_URL (défaut http://localhost:11434), EMBEDDING_MODEL (défaut bge-m3).
"""
import json
import math
import os
import urllib.request

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL") or "bge-m3"
EMBEDDING_DIM = 1024
BATCH_SIZE = 16
MAX_CHARS = 8000  # bge-m3 accepte 8192 tokens ; on coupe large pour rester sûr


def _normalize(v):
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def _call(batch, model, url, timeout):
    payload = json.dumps({"model": model, "input": batch}).encode()
    req = urllib.request.Request(url.rstrip("/") + "/api/embed", data=payload,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())["embeddings"]


def embed(texts, model=None, url=None, timeout=300):
    """Renvoie un vecteur normalisé de dimension 1024 par texte, dans le même ordre."""
    model, url = model or EMBEDDING_MODEL, url or OLLAMA_URL
    if isinstance(texts, str):
        texts = [texts]
    out = []
    for i in range(0, len(texts), BATCH_SIZE):
        batch = [(t or " ")[:MAX_CHARS] for t in texts[i:i + BATCH_SIZE]]
        vecs = _call(batch, model, url, timeout)
        for v in vecs:
            if len(v) != EMBEDDING_DIM:
                raise ValueError(f"{model} renvoie une dimension {len(v)}, attendu {EMBEDDING_DIM}")
            out.append(_normalize(v))
    return out


if __name__ == "__main__":
    v = embed(["Combien de jours de congé pour mon mariage ?"])[0]
    print(f"{EMBEDDING_MODEL} OK : dimension {len(v)}, norme {sum(x * x for x in v):.3f}")
