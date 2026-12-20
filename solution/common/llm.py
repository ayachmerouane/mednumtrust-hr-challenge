"""Client Ollama commun (LLM + embeddings), partagé par NL2SQL, RAG et l'ingestion.

    from solution.common.llm import chat_json, chat, embed

- chat / chat_json : API compatible OpenAI (Groq) si LLM_API_KEY est défini, sinon qwen2.5:7b via Ollama ;
                     repli automatique sur Ollama si l'API reste indisponible
- embed            : bge-m3 -> vecteurs 1024 normalisés (similarité = produit scalaire)
- Cache disque des réponses (solution/.cache/llm.jsonl) : un script interrompu
  reprend là où il s'est arrêté, et une relance est instantanée.
- MNT_LLM_MOCK=1 : faux LLM / faux embeddings déterministes (tests sans Ollama).
"""
import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path

import httpx
import numpy as np

from solution.api import config

CACHE_FILE = Path(__file__).resolve().parents[1] / ".cache" / "llm.jsonl"
MOCK = os.getenv("MNT_LLM_MOCK") == "1"
_lock = threading.Lock()
_cache: dict | None = None
STATS = {"chat_calls": 0, "chat_cache_hits": 0, "embed_calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
         "chat_seconds": 0.0}


# --------------------------------------------------------------------------- cache
def _key(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _load_cache() -> dict:
    global _cache
    if _cache is None:
        _cache = {}
        if CACHE_FILE.exists():
            for line in CACHE_FILE.read_text(encoding="utf-8").splitlines():
                try:
                    o = json.loads(line)
                    _cache[o["k"]] = o["v"]
                except (json.JSONDecodeError, KeyError):
                    pass
    return _cache


def _save(k, v):
    with _lock:
        CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        with CACHE_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"k": k, "v": v}, ensure_ascii=False) + "\n")
        _load_cache()[k] = v


# --------------------------------------------------------------------------- HTTP robuste
def _post(path: str, body: dict, tries: int = 4):
    """POST vers Ollama avec nouvel essai si la connexion est coupée (redémarrage, manque de mémoire)."""
    for i in range(tries):
        try:
            r = httpx.post(f"{config.OLLAMA_URL}{path}", json=body, timeout=600)
            r.raise_for_status()
            return r.json()
        except (httpx.TransportError, httpx.HTTPStatusError) as e:
            if i == tries - 1:
                raise
            wait = 10 * (i + 1)
            print(f"    ! Ollama indisponible ({type(e).__name__}), nouvel essai dans {wait} s…")
            time.sleep(wait)


_EXHAUSTED: dict[str, float] = {}       # modèle -> heure (time.time) jusqu'à laquelle son quota est épuisé
MAX_WAIT = float(os.getenv("LLM_MAX_WAIT", "10"))   # au-delà, on n'attend pas : on change de modèle


def _model_chain(first: str) -> list[str]:
    """Modèle demandé, puis les autres modèles Groq (quotas séparés par modèle)."""
    extra = [m.strip() for m in os.getenv("LLM_EXTRA_MODELS", "llama-3.3-70b-versatile,qwen/qwen3-32b").split(",")]
    chain = []
    for m in [first, config.LLM_MODEL, config.LLM_FAST_MODEL, *extra]:
        if m and m not in chain:
            chain.append(m)
    return chain


def _post_openai(body: dict, tries: int = 3):
    """API compatible OpenAI (Groq). Sur quota (429) : bascule IMMÉDIATE sur le modèle suivant de la chaîne
    (un modèle épuisé est mis de côté jusqu'à la fin de son Retry-After). Jamais d'attente > LLM_MAX_WAIT s."""
    headers = {"Authorization": f"Bearer {config.LLM_API_KEY}", "Content-Type": "application/json"}
    for model in _model_chain(body["model"]):
        if _EXHAUSTED.get(model, 0) > time.time():
            continue
        b = _body_for(body, model)
        for i in range(tries):
            try:
                r = httpx.post(f"{config.LLM_BASE_URL}/chat/completions", json=b, headers=headers, timeout=60)
            except httpx.TransportError as e:
                print(f"    ! API injoignable ({type(e).__name__}), nouvel essai…")
                time.sleep(2 * (i + 1))
                continue
            if r.status_code == 429 or r.status_code >= 500:
                wait = float(r.headers.get("retry-after") or 0) or 3 * (i + 1)
                if r.status_code == 429 and wait > MAX_WAIT:
                    _EXHAUSTED[model] = time.time() + wait
                    print(f"    ! quota épuisé sur {model} ({wait:.0f} s), modèle suivant")
                    break
                time.sleep(wait)
                continue
            if r.status_code == 400 and "json" in r.text.lower():
                return {"choices": [{"message": {"content": ""}}]}     # JSON refusé : chat_json réessaiera
            if r.status_code in (400, 404) and model != body["model"]:
                print(f"    ! {model} refusé ({r.status_code}), modèle suivant")
                break                                                  # modèle de secours inconnu : on passe
            if r.status_code >= 400:
                raise RuntimeError(f"API LLM {r.status_code} : {r.text[:300]}")
            return r.json()
    raise RuntimeError("API LLM indisponible (quotas épuisés sur tous les modèles)")


def _body_for(body: dict, model: str) -> dict:
    """Adapte les options au modèle (raisonnement de gpt-oss / qwen3)."""
    b = {k: v for k, v in body.items() if k not in ("reasoning_effort", "reasoning_format")}
    b["model"] = model
    base = body.get("_max_tokens", body["max_tokens"])
    b.pop("_max_tokens", None)
    if "gpt-oss" in model:
        b["reasoning_effort"] = os.getenv("LLM_REASONING_EFFORT", "low")
        b["max_tokens"] = base + int(os.getenv("LLM_REASONING_TOKENS", "600"))
    elif "qwen3" in model:
        b["reasoning_format"] = "hidden"
        b["max_tokens"] = base + int(os.getenv("LLM_REASONING_TOKENS", "600"))
    else:
        b["max_tokens"] = base
    return b


def unload(model: str):
    """Décharge un modèle de la mémoire d'Ollama (libère la RAM avant d'en charger un autre)."""
    if MOCK:
        return
    try:
        httpx.post(f"{config.OLLAMA_URL}/api/generate", json={"model": model, "keep_alive": 0}, timeout=60)
    except httpx.HTTPError:
        pass


# --------------------------------------------------------------------------- chat
def chat(messages: list, *, json_mode=False, temperature=0.0, seed=0, max_tokens=600,
         model=None, use_cache=True) -> str:
    model = model or config.LLM_MODEL
    k = _key("chat", model, messages, json_mode, temperature, seed, max_tokens)
    if use_cache and k in _load_cache():
        STATS["chat_cache_hits"] += 1
        return _load_cache()[k]
    t0 = time.perf_counter()
    if MOCK:
        out = _mock_chat(messages, json_mode, seed)
    elif config.LLM_BACKEND == "openai" and model in (config.LLM_MODEL, config.LLM_FAST_MODEL):
        body = {"model": model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens,
                "_max_tokens": max_tokens, "seed": seed}
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        try:
            data = _post_openai(body)
            out = data["choices"][0]["message"]["content"] or ""
            out = re.sub(r"(?s)<think>.*?</think>", "", out).strip()   # notes de réflexion éventuelles
            u = data.get("usage") or {}
            STATS["prompt_tokens"] += u.get("prompt_tokens", 0)
            STATS["completion_tokens"] += u.get("completion_tokens", 0)
        except RuntimeError as e:
            print(f"    ! {e}\n    ! repli sur Ollama local (lent)")
            return chat(messages, json_mode=json_mode, temperature=temperature, seed=seed, max_tokens=max_tokens,
                        model=config.OLLAMA_LLM_MODEL, use_cache=use_cache)
    else:
        body = {"model": model, "messages": messages, "stream": False, "keep_alive": "30m",
                "options": {"temperature": temperature, "seed": seed, "num_predict": max_tokens, "num_ctx": 4096}}
        if json_mode:
            body["format"] = "json"
        data = _post("/api/chat", body)
        out = data["message"]["content"]
        STATS["prompt_tokens"] += data.get("prompt_eval_count", 0)
        STATS["completion_tokens"] += data.get("eval_count", 0)
    STATS["chat_calls"] += 1
    STATS["chat_seconds"] += time.perf_counter() - t0
    if use_cache:
        _save(k, out)
    return out


def _parse_json(txt: str):
    try:
        return json.loads(txt)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", txt or "", re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                return None
    return None


def chat_json(messages: list, retries: int = 2, **kw) -> dict:
    """Comme chat, mais renvoie un dict. Si le JSON est invalide (souvent : réponse coupée par la
    limite de tokens), on réessaie avec une limite doublée et une autre graine. Jamais d'exception :
    au pire on renvoie {} et l'appelant applique sa valeur par défaut."""
    max_tokens = kw.pop("max_tokens", 600)
    seed = kw.pop("seed", 0)
    for i in range(retries + 1):
        out = _parse_json(chat(messages, json_mode=True, max_tokens=max_tokens * (2 ** i), seed=seed + 100 * i, **kw))
        if isinstance(out, dict):
            return out
        STATS["json_retries"] = STATS.get("json_retries", 0) + 1
    return {}


# --------------------------------------------------------------------------- embeddings
def embed(texts: list[str], model=None, batch=8) -> np.ndarray:
    """Matrice (n, 1024) de vecteurs normalisés L2."""
    model = model or config.EMBEDDING_MODEL
    out = [None] * len(texts)
    todo = []
    for i, t in enumerate(texts):
        k = _key("embed", model, t)
        if k in _load_cache():
            out[i] = _load_cache()[k]
        else:
            todo.append(i)
    for s in range(0, len(todo), batch):
        idx = todo[s:s + batch]
        chunk = [texts[i] for i in idx]
        if MOCK:
            vecs = [_mock_embed(t) for t in chunk]
        else:
            vecs = _post("/api/embed", {"model": model, "input": chunk, "keep_alive": "30m"})["embeddings"]
        STATS["embed_calls"] += 1
        for i, v in zip(idx, vecs):
            v = [round(float(x), 6) for x in v]
            out[i] = v
            _save(_key("embed", model, texts[i]), v)
    m = np.array(out, dtype=np.float32)
    return m / np.clip(np.linalg.norm(m, axis=1, keepdims=True), 1e-9, None)


def to_pg(vec) -> str:
    """Vecteur -> littéral pgvector '[...]'."""
    return "[" + ",".join(f"{float(x):.6f}" for x in vec) + "]"


def from_pg(s) -> np.ndarray:
    if isinstance(s, str):
        return np.array(json.loads(s), dtype=np.float32)
    return np.asarray(s, dtype=np.float32)


# --------------------------------------------------------------------------- mode test sans Ollama
def _mock_embed(text: str, dim=1024):
    v = np.zeros(dim, dtype=np.float32)
    words = re.findall(r"\w+", text.lower())
    for w in words + [a + b for a, b in zip(words, words[1:])]:
        v[int(hashlib.md5(w.encode()).hexdigest(), 16) % dim] += 1.0
    return (v / (np.linalg.norm(v) or 1)).tolist()


def _mock_chat(messages, json_mode, seed):
    user = messages[-1]["content"]
    if not json_mode:
        return "réponse de test"
    if "ENTITES" in user:
        words = re.findall(r"[a-zA-Zéèàç_]{4,}", user)[:40]
        rnd = np.random.default_rng(seed)
        picked = rnd.choice(words, size=min(10, len(words)), replace=False).tolist() if words else []
        return json.dumps({"entities": picked})
    if "FICHE_TABLE" in user:
        return json.dumps({"summary": "Table de test.", "purpose": "Répondre à des questions RH.",
                           "dependencies_thoughts": "Se joint par employee_id."})
    if "Nouvelle question" in user:
        prev = re.findall(r"^- (.+)$", user, re.M)
        new = re.search(r"Nouvelle question : (.+)", user).group(1)
        if prev and new.lower().startswith(("et ", "and ")):
            return json.dumps({"question": f"{prev[-1].rstrip(' ?')} — {new[3:]}"})
        return json.dumps({"question": new})
    if "Classe la correction" in user:
        if "pionnier" in user.lower():
            return json.dumps({"type": "glossary", "term": "Pionnier", "definition": "salarié embauché avant 2018",
                               "sql_hint": "hire_date < '2018-01-01' AND termination_date IS NULL"})
        return json.dumps({"type": "none"})
    if '{"sql"' in user:
        m = re.search(r"^- (\w+)\(", user, re.M)
        t = m.group(1) if m else "employees"
        if t == "employees":
            return json.dumps({"sql": "SELECT COUNT(*) AS n FROM employees WHERE termination_date IS NULL"})
        return json.dumps({"sql": f"SELECT COUNT(*) AS n FROM {t}"})
    if "DECOMPOSE" in user:
        q = re.search(r"Question\s*:\s*(.+)", user).group(1).strip()
        return json.dumps({"normalized_question": q.lower(), "entities": q.lower().split()[:4],
                           "main_clause": q.lower(), "details": "",
                           "paraphrases": [q + " ?", "Dis-moi : " + q, "Je voudrais savoir " + q.lower(),
                                           "Please tell me: " + q]})
    return "{}"
