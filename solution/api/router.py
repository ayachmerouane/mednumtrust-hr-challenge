"""Routeur : décide d'où vient la réponse (base RH en SQL, documents RH, ou les deux).

    from solution.api.router import route
    route("Ai-je droit à des congés d'ancienneté ?")   # -> Route("hybrid", "doc+perso+profil")

Règles déterministes (< 1 ms, aucun appel LLM, aucun quota) :
- "sql"    : chiffres / listes / personnes tirés de la base RH (effectifs, soldes, salaires, absences...).
- "doc"    : règles, montants, procédures écrits dans les documents RH (politiques, accords, FAQ...).
- "hybrid" : une RÈGLE des documents posée à la 1re personne -> profil (SQL fixe sur me() : site, ancienneté,
             grade, contrat, famille de métiers) + documents ; le LLM applique la règle au profil si elle en dépend.
- indices des deux côtés ou aucun indice -> arbitrage par le LLM rapide (arbitrate, ~0,5 s, mis en cache) ;
  si le LLM est indisponible : SQL d'abord, puis documents.
Le pipeline ajoute un filet de sécurité : si la route choisie ne trouve rien, il essaie l'autre.
"""
import re
from dataclasses import dataclass

from . import guards

# Sujets traités par les DOCUMENTS (préfixes, sans \b final : « indemnité », « remboursement »...)
DOC_CUES = re.compile(
    r"\b(politique|plafond|indemnit|montant|procedur|charte|mutuelle|prevoyance|periode d'essai|prime|"
    r"ai-je droit|ai je droit|droit a|droits|comment (faire|demander|declarer|signaler|poser)|regle|rembours|"
    r"bareme|accord|code de conduite|signaler|harcel|onboarding|catalogue|mobilite|don de jours|jours de repos|"
    r"mariage|naissance|deces|demenagement|equipement|comite|preside|teletravail|anciennet|frais|hotel|"
    r"nuit|repas|coute|cout de|part salari|postuler|sabbatique|resume|organigramme|gouvernance|"
    r"policy|allowance|how do i|how many days of|am i entitled|entitled|birth|wedding|expense|probation|"
    r"remote days|days of leave|remote work|work from home|allowed|claim|meal|business trip|relocation|reimburs|"
    r"cpf|abond|urgence|emergency|gratification|cadeau|gift|joignab|mot de passe|password|maintien de salaire|"
    r"report|acquier|acquis|rtt|conges? payes|transport|titres?-restaurant|tickets? restaurant)")

# Sujets traités par la BASE RH (comptages, listes, soldes, personnes)
SQL_CUES = re.compile(
    r"\b(combien de (salari|personnes|employ|demandes|postes|cadres|femmes|hommes|stagiaires|managers|etp)|"
    r"effectif|etp|turnover|taux|moyenne|moyen\b|median|total|repartition|par (site|departement|service|grade|"
    r"equipe|mois)|liste|quels salaries|qui (est|sont|dans)|mon manager|mon equipe|mes (demandes|formations|"
    r"conges|absences|evaluations)|me reste|reste-t-il|solde|en attente|arret|absent|recrut|postes? (ouverts|"
    r"pourvus)|en dessous|au dessus|salaire|remuneration|grade g\d|fourchette|anniversaire|embauch|parti|"
    r"pionnier|e-?mail|adresse|how many (active )?employees|headcount|average|who is my|my manager|my team|"
    r"left|turnover)")

# Questions posées à la 1re personne
PERSONAL = re.compile(r"\b(je|j'|ai-je|ai je|puis-je|dois-je|mon|ma|mes|me|moi|i|my|me|am i|can i|do i)\b")

# Règles qui dépendent du profil de la personne (ancienneté, métier, grade, contrat, site...)
PROFILE_DEP = re.compile(
    r"(anciennet|seniority|teletravail|remote|periode d'essai|probation|cadre|grade|mobilite|postuler|mon poste|"
    r"mon contrat|alternan|stagiaire|temps partiel|prime|interessement|participation|rtt|"
    r"mon site|ma ville|mon statut|mon metier|ma famille|mon departement|mon service|"
    r"my site|my city|my grade|my role|my job|my position|my contract|my status|my department)")


ARBITRATE_PROMPT = """Tu aiguilles une question posée au chatbot RH de MedNumTrust. Deux sources :
- "sql" : la BASE RH (salariés, effectifs, sites, départements, postes, grades, salaires, soldes et demandes de congés,
  absences, formations suivies, évaluations, recrutements, offres d'emploi). Chiffres, listes, comptages, personnes.
- "doc" : les DOCUMENTS RH (politiques congés / télétravail / rémunération, notes de frais, onboarding, accords mutuelle,
  FAQ, charte informatique, code de conduite, mobilité, catalogue de formations, actualités). Règles, montants,
  plafonds, procédures, droits, délais.
- "hybrid" : une RÈGLE des documents dont la réponse dépend du profil de la personne qui demande
  (son ancienneté, son grade, son site, son contrat, sa famille de métiers).
Question : {q}
Réponds en JSON : {{"route": "sql" | "doc" | "hybrid"}}"""


def arbitrate(question: str, fallback: str = "sql") -> str:
    """Cas douteux : le LLM rapide tranche (sortie contrainte à 3 valeurs). Repli déterministe si indisponible."""
    from solution.api import config
    from solution.common import llm
    try:
        out = llm.chat_json([{"role": "user", "content": ARBITRATE_PROMPT.format(q=question)}],
                            temperature=0.0, max_tokens=30, model=config.LLM_FAST_MODEL)
        r = str(out.get("route", "")).strip().lower()
        return r if r in ("sql", "doc", "hybrid") else fallback
    except Exception:
        return fallback


@dataclass
class Route:
    name: str          # sql | doc | hybrid | sql_then_doc
    reason: str


def route(question: str) -> Route:
    q = guards.norm(question)
    doc, sql = bool(DOC_CUES.search(q)), bool(SQL_CUES.search(q))
    personal = bool(PERSONAL.search(q))
    if doc and personal and not sql:
        # Règle demandée à la 1re personne : la réponse peut dépendre du profil (site de Tunis = annexe Tunisie,
        # Lyon = transport 75 %, grade = RTT et période d'essai, ancienneté...). Le profil (requête fixe sur me())
        # est ajouté ; le LLM ne l'utilise que si la règle en dépend.
        return Route("hybrid", "doc+perso" + ("+profil" if PROFILE_DEP.search(q) else ""))
    if doc and not sql:
        return Route("doc", "doc")
    if sql and not doc:
        return Route("sql", "sql")
    if doc and sql:
        return Route("sql_then_doc", "doc+sql")
    return Route("sql_then_doc", "aucun_indice")
