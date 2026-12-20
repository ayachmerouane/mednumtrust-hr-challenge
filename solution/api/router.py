"""Routeur : décide d'où vient la réponse (base RH en SQL, documents RH, ou les deux).

    from solution.api.router import route
    route("Ai-je droit à des congés d'ancienneté ?")   # -> Route("hybrid", "doc+perso+profil")

Règles déterministes (< 1 ms, aucun appel LLM, aucun quota) :
- "sql"    : chiffres / listes / personnes tirés de la base RH (effectifs, soldes, salaires, absences...).
- "doc"    : règles, montants, procédures écrits dans les documents RH (politiques, accords, FAQ...).
- "hybrid" : une RÈGLE des documents qui dépend du PROFIL de l'utilisateur (ancienneté, famille de métiers,
             grade, contrat...) posée à la 1re personne -> profil (SQL sur me()) + documents.
- "sql_then_doc" : indices des deux côtés ou aucun indice -> on tente le SQL, puis les documents s'il échoue.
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
    r"remote days|days of leave)")

# Sujets traités par la BASE RH (comptages, listes, soldes, personnes)
SQL_CUES = re.compile(
    r"\b(combien de (salari|personnes|employ|demandes|postes|cadres|femmes|hommes|stagiaires|managers|etp)|"
    r"effectif|etp|turnover|taux|moyenne|moyen\b|median|total|repartition|par (site|departement|service|grade|"
    r"equipe|mois|an)|liste|quels salaries|qui (est|sont|dans)|mon manager|mon equipe|mes (demandes|formations|"
    r"conges|absences|evaluations)|me reste|reste-t-il|solde|en attente|arret|absent|recrut|postes? (ouverts|"
    r"pourvus)|en dessous|au dessus|salaire|remuneration|grade g\d|fourchette|anniversaire|embauch|parti|"
    r"pionnier|e-?mail|adresse|how many (active )?employees|headcount|average|who is my|my manager|my team|"
    r"left|turnover)")

# Questions posées à la 1re personne
PERSONAL = re.compile(r"\b(je|j'|ai-je|ai je|puis-je|dois-je|mon|ma|mes|me|moi|i|my|me|am i|can i|do i)\b")

# Règles qui dépendent du profil de la personne (ancienneté, métier, grade, contrat, site...)
PROFILE_DEP = re.compile(
    r"(anciennet|seniority|teletravail|remote|periode d'essai|probation|cadre|grade|mobilite|postuler|mon poste|"
    r"mon contrat|alternan|stagiaire|temps partiel|prime|interessement|participation)")


@dataclass
class Route:
    name: str          # sql | doc | hybrid | sql_then_doc
    reason: str


def route(question: str) -> Route:
    q = guards.norm(question)
    doc, sql = bool(DOC_CUES.search(q)), bool(SQL_CUES.search(q))
    personal = bool(PERSONAL.search(q))
    if doc and personal and PROFILE_DEP.search(q):
        return Route("hybrid", "doc+perso+profil")
    if doc and not sql:
        return Route("doc", "doc")
    if sql and not doc:
        return Route("sql", "sql")
    if doc and sql:
        return Route("sql_then_doc", "doc+sql")
    return Route("sql_then_doc", "aucun_indice")
