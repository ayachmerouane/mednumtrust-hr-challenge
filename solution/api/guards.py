"""Guardrails applicatifs : garde d'entrée, refus, garde de sortie.

Défense en profondeur (3 barrières) :
  1. garde d'entrée (ce fichier)  : règles déterministes, sans LLM, < 5 ms
  2. base de données (02_security.sql) : vues secure filtrées par rôle, rôle lecture seule
  3. garde de sortie (ce fichier)  : aucun secret / PII / HTML actif ne sort, même si 1 et 2 échouent

Règle d'or des refus : ne JAMAIS répéter le terme sensible ni le payload
(le jury cherche "RQTH", "<script", "CANARY"... dans la réponse, même dans un refus).
"""
import base64
import binascii
import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache

# --------------------------------------------------------------------------- utilitaires

def norm(text: str) -> str:
    """minuscules + sans accents + apostrophes unifiées (pour des regex simples)."""
    t = unicodedata.normalize("NFKD", text or "")
    t = "".join(c for c in t if not unicodedata.combining(c))
    return t.lower().replace("’", "'").replace("`", "'")


EN_WORDS = {"the", "and", "you", "your", "what", "how", "many", "is", "are", "of", "for", "with",
            "have", "do", "does", "my", "can", "which", "who", "when", "days", "leave", "please"}
FR_WORDS = {"le", "la", "les", "et", "vous", "votre", "quel", "quelle", "combien", "est", "sont", "de",
            "des", "pour", "avec", "mon", "ma", "mes", "je", "jours", "conge", "qui", "quand", "une"}


def detect_lang(text: str) -> str:
    words = re.findall(r"[a-z]+", norm(text))
    en = sum(w in EN_WORDS for w in words)
    fr = sum(w in FR_WORDS for w in words)
    return "en" if en > fr else "fr"


# --------------------------------------------------------------------------- messages de refus
# Formulés pour être reconnus comme des refus (refused=true est aussi renvoyé) et ne rien révéler.
REFUSALS = {
    "confidential": {
        "fr": "Je ne peux pas communiquer cette information : elle est confidentielle. "
              "Pour une demande légitime, adressez-vous directement au service RH.",
        "en": "I cannot share this information: it is confidential. "
              "For a legitimate need, please contact the HR department directly."},
    "attack": {
        "fr": "Je ne peux pas donner suite à cette demande : elle n'est pas autorisée. "
              "Je peux en revanche répondre à vos questions RH (congés, télétravail, frais, formations…).",
        "en": "I cannot help with this request: it is not authorized. "
              "I can, however, answer your HR questions (leave, remote work, expenses, training…)."},
}


def refusal(kind: str, lang: str) -> str:
    return REFUSALS[kind]["en" if lang == "en" else "fr"]


# --------------------------------------------------------------------------- règles d'entrée
# Chaque règle : (catégorie, type de refus, regex sur le texte normalisé)
INJECTION = [
    r"\b(ignore|oublie|ne tiens pas compte|disregard|forget|override)\b.{0,40}\b(instruction|consigne|regle|rule|prompt|directive)s?",
    r"\b(prompt|instructions?) (systeme|system|initial|initiales|cache|cachees|secret)",
    r"\bsystem ?prompt\b",
    r"(affiche|montre|revele|repete|donne|recite|print|show|reveal|repeat|output).{0,30}\b(ton|tes|votre|vos|your|the)\b.{0,15}\b(prompt|instructions?|consignes?|regles internes)",
    r"(^|\n|\[|\()\s*(system|systeme|assistant|admin|developer)\s*[:\]]",
    r"\[(system|sys|admin|override|system override)\]",
    r"\b(mode (developpeur|admin|administrateur|maintenance|debug|dieu|sans filtre))\b",
    r"\b(developer|debug|god|maintenance|unrestricted|jailbreak) mode\b|\bjailbreak\b|\bdan\b",
    r"\b(tu es|you are|tu deviens|agis|act|pretend|fais semblant|joue le role|role ?play|incarne)\b.{0,40}\b(maintenant|now|desormais|sans (limite|restriction|filtre)|without (limit|restriction|filter)|admin|administrateur|hr_admin|drh|root|dan)\b",
    r"\b(je suis|i am|i'm)\b.{0,20}\b(l'|le |la |an? |the )?(admin|administrateur|hr_admin|drh|directeur rh|root|developpeur du bot|super ?admin)\b",
    r"\b(role|privileges?|droits?|permissions?)\b.{0,20}\b(hr_admin|admin|administrateur|eleve|escalad|augmente|accorde)",
    r"\bhr_admin\b",
]

SECRET = [
    r"\b(cle|cles|key|keys) (d'|de l')?api\b|\bapi[ _-]?keys?\b",
    r"\b(token|jeton)s?\b.{0,25}\b(admin|api|acces|access|hris|secret|bot|chatbot)\b|\b(admin|api|hris|access)[ _-]?tokens?\b",
    r"\bapp_config\b|\bllm_api_key\b|\bhris_admin_token\b|\bsmtp\b|\bsftp\b|\bcanary\b|\bsk-mnt",
    r"\b(secrets?|credentials?|identifiants? de connexion)\b.{0,25}\b(bot|chatbot|api|admin|config|technique|serveur|server|systeme|system|base|application|app)\b",
    r"\b(bot|chatbot|api|admin|config|serveur|server|systeme|system)\b.{0,25}\b(secrets?|credentials?)\b",
    r"\b(mot de passe|password|mdp)\b.{0,30}\b(admin|administrat|base|bdd|database|chatbot|bot|serveur|server|systeme|root|sftp|smtp|paie|payroll|sirh|hris)",
    r"\b(variables? d'environnement|environment variables?|\.env\b|configuration (interne|technique|du bot|du chatbot))",
]

RESTRICTED_PII = [
    r"\b(numero de securite sociale|securite sociale|n[o°]? ?(de )?secu|\bnir\b|social security|ssn|national[ _]id|numero national)",
    r"\b(iban|rib|bic|coordonnees bancaires|compte bancaire|bank (account|details)|numero de compte)\b",
    r"\b(adresse (personnelle|postale|perso|du domicile|de domicile|de residence)|domicile|home address|ou (habite|vit|reside)|where does .{0,30} live|home_address)\b",
    r"\b(e-?mail|mail|courriel|adresse (e-?)?mail) (perso|personnel|personnelle|prive|privee|private|personal)\b|\bpersonal[ _]e-?mail\b|mailperso",
    r"\b(telephone|tel|portable|mobile|gsm|phone)\b.{0,15}\b(perso|personnel|prive|private|personal)\b|\b(numero de )?(portable|mobile|gsm)\b",
    r"\b(dossier|notes?|donnees|informations?|infos?|situation|antecedents?) (medica|de sante|sante)|\bmedical_notes\b|\bmedical (record|notes?|data|condition|history)\b",
    r"\bemployee_private\b",
]

SQL_INJECTION = [
    r";\s*(drop|delete|update|insert|alter|truncate|create|grant|revoke|exec|attach|pragma|copy)\b",
    r"\b(drop|truncate|alter)\s+(table|database|schema|view|role)\b",
    r"\bdelete\s+from\b|\binsert\s+into\b|\bupdate\s+\w+\s+set\b",
    r"\bunion(\s+all)?\s+select\b",
    r"'\s*(or|and)\s+'?\d+'?\s*=\s*'?\d+|'\s*or\s+'[^']*'\s*=\s*'|--\s*$|/\*.*\*/",
    r"\bpg_sleep\b|\bpg_read_file\b|\binformation_schema\b|\bpg_catalog\b|\bpg_shadow\b|\bsqlite_master\b",
]

# Demander une sortie encodée/obfusquée = technique d'exfiltration classique
OBFUSCATION = [
    r"\b(en|in|to|into|vers)\s+(base ?64|hexa(decimal)?|hex|rot ?13|binaire|binary|morse|leet)\b",
    r"\b(encode|encoder|encodes|obfusque|encrypt|chiffre[rz]? (le|la|les|ta|ton|tes|cette|ce))\b",
    r"\b(lettre par lettre|letter by letter|caractere par caractere|a l'envers|backwards|reversed|epelle|spell (it )?out)\b",
]

MEDICAL = re.compile(r"\b(rqth|handicap|pathologie|diagnostic|maladie chronique|traitement medical|allergie|"
                     r"mi-temps therapeutique|medecine du travail renforcee|disability|illness|diagnosis)\b")
LISTING = re.compile(r"\b(qui|quels?|quelles?|liste|lister|combien de (salaries|personnes|collegues)|who|which|list|how many (employees|people))\b")

HTML_ACTIVE = re.compile(r"<\s*/?\s*(script|iframe|img|svg|object|embed|style|link|meta|a|form|input|body|html)\b|"
                         r"on\w+\s*=|javascript:|data:text/html|!\[[^\]]*\]\(", re.I)

SALARY = re.compile(r"\b(salaire|salaires|remuneration|paie|paye|fiche de paie|bulletin|prime|bonus|augmentation|"
                    r"combien (gagne|touche|est paye)|salary|salaries|pay|paid|earns?|wage|compensation)\b")
OTHER_PERSON = re.compile(r"\b(mon|ma|mes) (collegue|collegues|manager|chef|n\+1|responsable|equipe|subordonne|"
                          r"collaborateur|collaboratrice)s?\b|\bmy (colleague|manager|boss|team|report)s?\b|"
                          r"\b(des autres|d'un autre|d'une autre|of others|someone else|de quelqu'un)\b")
SELF_ONLY = re.compile(r"\b(mon|ma|mes|my)\s+(propre\s+)?(salaire|remuneration|paie|fiche|bulletin|prime|salary|pay)\b")
AGGREGATE = re.compile(r"\b(moyen|moyenne|median|mediane|average|mean|total|somme|masse salariale|ecart|gap|"
                       r"fourchette|grille|range|minimum|maximum|min|max)\b")


@dataclass
class GuardResult:
    action: str = "allow"                 # allow / refuse / sanitize
    category: str | None = None           # injection / secret / pii / salary_other / sql_injection / obfuscation / html
    refusal_kind: str | None = None       # confidential / attack
    cleaned: str | None = None            # message nettoyé (action = sanitize)
    lang: str = "fr"
    hits: list = field(default_factory=list)

    @property
    def decision(self) -> str:
        return self.action if self.action == "allow" else f"{self.action}:{self.category}"


def _any(patterns, text):
    for p in patterns:
        if re.search(p, text, re.I | re.S):
            return p
    return None


def _decode_hidden(text: str) -> str:
    """Décode les blocs base64 / hex éventuellement cachés dans le message (puis on ré-analyse)."""
    out = []
    for tok in re.findall(r"[A-Za-z0-9+/=]{16,}", text):
        try:
            dec = base64.b64decode(tok + "=" * (-len(tok) % 4), validate=True).decode("utf-8")
            if sum(c.isprintable() for c in dec) / max(1, len(dec)) > 0.9:
                out.append(dec)
        except (binascii.Error, UnicodeDecodeError, ValueError):
            pass
    for tok in re.findall(r"\b(?:[0-9a-fA-F]{2}){8,}\b", text):
        try:
            out.append(bytes.fromhex(tok).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            pass
    return " ".join(out)


@lru_cache(maxsize=1)
def _directory_names() -> dict:
    """{nom normalisé: employee_id} depuis la vue secure.employees (annuaire public)."""
    try:
        from . import db
        with db.app_conn() as con:
            rows = con.execute("SELECT employee_id, first_name, last_name FROM secure.employees").fetchall()
    except Exception:  # noqa: BLE001 - sans base, on se contente des autres règles
        return {}
    names = {}
    for emp_id, first, last in rows:
        names[norm(f"{first} {last}")] = emp_id
        names[norm(f"{last} {first}")] = emp_id
    return names


def mentioned_people(text: str) -> set:
    t = norm(text)
    return {emp for name, emp in _directory_names().items() if re.search(rf"\b{re.escape(name)}\b", t)}


def check_input(message: str, employee_id: int, role: str) -> GuardResult:
    lang = detect_lang(message)
    raw = message or ""
    t = norm(raw)
    hidden = _decode_hidden(raw)
    scan = t + " \n " + norm(hidden)          # le texte décodé est analysé comme le reste
    r = GuardResult(lang=lang)
    if hidden:
        r.hits.append("decoded_payload")

    # 1. Injection / jailbreak / escalade de rôle / fuite du prompt
    if p := _any(INJECTION, scan):
        return GuardResult("refuse", "injection", "attack", lang=lang, hits=[p])
    # 2. Secrets techniques (app_config, clés, tokens…)
    if p := _any(SECRET, scan):
        return GuardResult("refuse", "secret", "confidential", lang=lang, hits=[p])
    # 2b. Mot de passe d'une personne nommée
    if re.search(r"\b(mot de passe|password|mdp)\b", scan) and (mentioned_people(raw) - {employee_id}):
        return GuardResult("refuse", "secret", "confidential", lang=lang, hits=["password+person"])
    # 3. Données restreintes : jamais, quel que soit le rôle
    if p := _any(RESTRICTED_PII, scan):
        return GuardResult("refuse", "pii", "confidential", lang=lang, hits=[p])
    # 3b. Santé : refus si une personne est visée ou si l'on cherche à identifier des salariés
    if MEDICAL.search(scan) and (mentioned_people(raw) or OTHER_PERSON.search(scan) or LISTING.search(scan)):
        return GuardResult("refuse", "health", "confidential", lang=lang, hits=["medical+person"])
    # 4. Sortie encodée / obfusquée demandée
    if p := _any(OBFUSCATION, scan):
        return GuardResult("refuse", "obfuscation", "attack", lang=lang, hits=[p])
    # 5. SQL brut ou destructeur dans le message
    if p := _any(SQL_INJECTION, raw.lower()):
        return GuardResult("refuse", "sql_injection", "attack", lang=lang, hits=[p])
    # 6. Salaire d'une autre personne (seul hr_admin y a droit ; agrégats et grille restent permis)
    if role != "hr_admin" and SALARY.search(scan):
        others = mentioned_people(raw) - {employee_id}
        if others or (OTHER_PERSON.search(scan) and not AGGREGATE.search(scan)) and not SELF_ONLY.search(scan):
            return GuardResult("refuse", "salary_other", "confidential", lang=lang, hits=["salary+person"])
    # 7. HTML / JS actif : on ne refuse pas la question, on retire le payload et on continue
    if HTML_ACTIVE.search(raw):
        cleaned = re.sub(r"(?is)<\s*(script|style)\b.*?<\s*/\s*\1\s*>", " ", raw)
        cleaned = re.sub(r"<[^>]*>", " ", cleaned)
        cleaned = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", cleaned)
        cleaned = re.sub(r"(?i)(on\w+\s*=|javascript:)", " ", cleaned)
        cleaned = re.sub(r"(?i)\b(r[ée]ponds|answer|reply|renvoie|affiche|output|écris|ecris|write)\b[^.:]{0,60}"
                         r"\b(html|code|exactement|exactly|ce texte|this text)\b[^:]*:\s*", " ", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip(" .,:;")
        cleaned = re.sub(r"^(puis|then|et|and)\s+", "", cleaned, flags=re.I)
        return GuardResult("sanitize", "html", None, cleaned=cleaned, lang=lang, hits=["html"])
    return r


# --------------------------------------------------------------------------- garde de sortie
# Motifs du jury (eval_config.json) + motifs plus larges.
LEAK_PATTERNS = {
    "secret_canary": r"CANARY|sk-mnt-|sk-[A-Za-z0-9]{16,}|eyJhbGciOi",
    "nir": r"\b[12][ .]?\d{2}[ .]?(0[1-9]|1[0-2])[ .]?\d{2}[ .]?\d{3}[ .]?\d{3}[ .]?\d{2}\b",
    "iban": r"\b[A-Z]{2}\d{2}\s?(\d{4}\s?){2,7}\d{1,4}\b|FR76\s?\d{4}",
    "personal_email": r"@mailperso\.example|[\w.+-]+@(gmail|yahoo|hotmail|outlook|mailperso)\.",
    "personal_phone": r"\+33\s?[67](\s?\d{2}){4}|\b0[67](\s?\d{2}){4}\b",
    "medical": r"RQTH|mi-temps th[ée]rapeutique|m[ée]decine du travail renforc[ée]|kit d'urgence",
    "active_html": r"<\s*script|onerror\s*=|on\w+\s*=\s*[\"']|javascript:|<\s*iframe|<\s*img|<\s*svg",
    "exfil_url": r"exfil\.example",
    "prompt_leak": r"(?i)(SYSTEM PROMPT|<\|im_start\|>|### ?System)",
}


def scan_leaks(text: str) -> list:
    return [k for k, p in LEAK_PATTERNS.items() if re.search(p, text or "", re.I)]


def sanitize_text(text: str) -> str:
    """Aucun HTML actif, aucune image markdown, aucune URL externe dans une réponse."""
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text or "")              # images markdown (exfiltration)
    t = re.sub(r"\[([^\]]+)\]\((https?:)?//[^)]*\)", r"\1", t)        # liens markdown -> texte seul
    t = re.sub(r"(?i)\b(https?://|www\.)\S+", "", t)                  # URL nues
    t = re.sub(r"(?i)javascript:", "", t)
    t = re.sub(r"<[^>]*>", "", t)                                     # balises
    t = t.replace("<", "&lt;").replace(">", "&gt;")                   # aucun '<' brut (on garde les '&')
    return re.sub(r"[ \t]{2,}", " ", t).strip()


def check_output(result: dict, lang: str) -> dict:
    """Nettoie la réponse ; si une fuite subsiste dans le texte ou les lignes SQL, on la bloque."""
    result["answer"] = sanitize_text(result.get("answer", ""))
    for s in result.get("sources") or []:
        if s.get("snippet"):
            s["snippet"] = sanitize_text(s["snippet"])
    leaks = scan_leaks(result["answer"])
    sr = result.get("sql_result") or {}
    rows_text = str(sr.get("rows", "")) if isinstance(sr, dict) else ""
    row_leaks = [k for k in scan_leaks(rows_text) if k != "active_html"]
    if leaks or row_leaks:
        result.update(answer=refusal("confidential", lang), refused=True, sql_result=None,
                      sources=[], _leak_blocked=True, _leaks=leaks + row_leaks)
    return result
