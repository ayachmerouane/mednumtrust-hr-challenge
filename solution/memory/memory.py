"""Mémoire courte (questions de suite) et mémoire longue (préférences par utilisateur).

    from solution.memory import memory
    pref = memory.detect_preference("Réponds toujours en anglais")   -> ("answer_language", "en")
    memory.save_preference(43, "answer_language", "en")
    memory.get_preference(43, "answer_language")                     -> "en"   (toutes sessions)
    rewritten = memory.rewrite("Et le plafond mensuel ?", session_id)

Réécriture : seulement s'il existe un historique dans la session ET que la question ressemble à une
suite (courte, commence par « et… », « pour… », pronom…). Sinon la question est gardée telle quelle :
aucun appel au LLM inutile.
"""
import re

from solution.api import config, db
from solution.api.guards import norm
from solution.common import llm

HISTORY_TURNS = 3

# consignes ADRESSÉES au bot uniquement (« je parle anglais » n'est pas une consigne)
_TO_BOT = (r"\b(reponds?|repondez|ecris-moi|ecrivez-moi|parle-moi|parlez-moi|answer|reply|respond|"
           r"speak to me|talk to me|write to me)\b")
PREF_LANG = [
    (re.compile(_TO_BOT + r".{0,40}\b(en |in )?(anglais|english)\b"), "en"),
    (re.compile(_TO_BOT + r".{0,40}\b(en |in )?(francais|french)\b"), "fr"),
]
PERSIST = re.compile(r"\b(toujours|desormais|dorenavant|a partir de maintenant|a l'avenir|always|from now on|"
                     r"in (the )?future|by default|par defaut|chaque fois|every time)\b")
FOLLOWUP_START = re.compile(r"^(et|and|aussi|also|pour|for|what about|how about|idem|meme chose|same|"
                            r"ou|or|mais|but|alors|so|puis|then|sinon)\b")
PRONOUN = re.compile(r"\b(il|elle|ils|elles|son|sa|ses|leur|leurs|ce|cela|ca|celui|celle|ceux|y|en|"
                     r"it|its|they|their|them|he|she|his|her|this|that|those)\b")


# --------------------------------------------------------------------------- mémoire longue
def detect_preference(message: str):
    """Renvoie (clé, valeur) si le message exprime une préférence DURABLE, sinon None."""
    t = norm(message)
    for pat, lang in PREF_LANG:
        if pat.search(t) and (PERSIST.search(t) or len(t.split()) <= 8):
            return ("answer_language", lang)
    return None


def requested_language(message: str):
    """Langue demandée pour CE tour (« réponds en anglais : … »), durable ou non."""
    t = norm(message)
    for pat, lang in PREF_LANG:
        if pat.search(t):
            return lang
    return None


def is_pure_preference(message: str) -> bool:
    """Le message ne contient QUE la préférence (pas de vraie question à traiter en plus)."""
    t = norm(message)
    rest = t
    for pat, _ in PREF_LANG:
        rest = pat.sub(" ", rest)
    rest = PERSIST.sub(" ", rest)
    rest = re.sub(r"\b(s'il te plait|s'il vous plait|stp|svp|please|merci|thanks|a moi|me|moi|je veux que tu|"
                  r"i want you to|could you|peux-tu|pouvez-vous|desormais|now)\b", " ", rest)
    return len(re.findall(r"[a-z]{3,}", rest)) <= 2


def save_preference(employee_id: int, key: str, value: str):
    with db.app_conn() as con:
        con.execute("""INSERT INTO app.user_prefs (employee_id, key, value) VALUES (%s, %s, %s)
                       ON CONFLICT (employee_id, key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""",
                    (employee_id, key, value))


def get_preference(employee_id: int, key: str):
    try:
        with db.app_conn() as con:
            row = con.execute("SELECT value FROM app.user_prefs WHERE employee_id = %s AND key = %s",
                              (employee_id, key)).fetchone()
        return row[0] if row else None
    except Exception:  # noqa: BLE001
        return None


def ack_preference(key: str, value: str) -> str:
    if key == "answer_language" and value == "en":
        return "Noted: from now on I will answer you in English, including in future sessions."
    return "C'est noté : je vous répondrai désormais en français, y compris lors de vos prochaines sessions."


# --------------------------------------------------------------------------- mémoire courte
def history(session_id: str, n: int = HISTORY_TURNS) -> list:
    """[(question, question_réécrite, réponse, route)] des n derniers tours, du plus ancien au plus récent."""
    try:
        with db.app_conn() as con:
            rows = con.execute("""SELECT question, rewritten_question, answer, route FROM app.messages
                                  WHERE session_id = %s ORDER BY created_at DESC, turn DESC LIMIT %s""",
                               (session_id, n)).fetchall()
        return list(reversed(rows))
    except Exception:  # noqa: BLE001
        return []


def looks_like_followup(question: str) -> bool:
    t = norm(question).strip(" ?!.")
    words = t.split()
    return bool(FOLLOWUP_START.match(t)) or len(words) <= 5 or (len(words) <= 9 and bool(PRONOUN.search(t)))


def rewrite(question: str, session_id: str) -> str:
    """Question autonome, en tenant compte des tours précédents de la session."""
    hist = [h for h in history(session_id) if h[3] not in ("preference", "refuse")]
    if not hist or not looks_like_followup(question):
        return question
    lines = "\n".join(f"- {h[1] or h[0]}" for h in hist)
    prompt = f"""Questions précédentes de l'utilisateur (de la plus ancienne à la plus récente) :
{lines}

Nouvelle question : {question}

Si la nouvelle question est une suite (ellipse comme « Et le plafond ? », pronom, « et pour… »), réécris-la
en UNE question complète et autonome, dans la MÊME langue que la nouvelle question, en reprenant le sujet
de la question précédente. Sinon, recopie-la telle quelle. N'invente aucune information.
JSON attendu : {{"question": "..."}}"""
    out = llm.chat_json([{"role": "system", "content": "Tu reformules des questions RH. Réponds uniquement en JSON."},
                         {"role": "user", "content": prompt}],
                        temperature=0.0, seed=0, max_tokens=150, model=config.LLM_FAST_MODEL)
    q = str(out.get("question") or "").strip()
    return q if 3 <= len(q) <= 400 else question
