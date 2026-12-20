"""Clarification : détecter une question ambiguë et poser UNE question de précision au lieu de deviner.

    from solution.api import clarify
    q = clarify.check("Combien gagne l'équipe ?", role="hr_admin", has_history=False, lang="fr")
    -> "Pouvez-vous préciser : de quelle équipe parlez-vous (...) ? Et souhaitez-vous ... ?"   (sinon None)

Principe : on ne clarifie que si plusieurs interprétations donneraient des réponses VRAIMENT différentes.
Règles (instantanées, sans LLM) :
  1. groupe non précisé : « l'équipe », « le service »... sans département / site / personne nommé
     (« mon équipe » d'un manager est précise : ses rapports, règle R12)
  2. mesure salariale non précisée pour un groupe : « combien gagne l'équipe » -> moyenne ? total ?
  3. pronom sans antécédent : « son salaire », « leur solde » en début de conversation
  4. critère flou : « les meilleurs salariés », « top performers » sans critère (note, ancienneté...)
"""
import re

from solution.api.guards import norm
from solution.nl2sql.values import link_values

GROUP = re.compile(r"\b(l' ?equipe|l equipe|cette equipe|leur equipe|son equipe|the team|that team|this team|le service|"
                   r"ce service|le departement|ce departement|le pole|the department|the service|le groupe|ce groupe)\b")
MY_TEAM = re.compile(r"\b(mon equipe|my team|ma direction|mes collaborateurs|mes rapports)\b")
EARN = re.compile(r"\b(combien (gagne|gagnent|touche|touchent|coute|coutent|est payee?|sont payes)|salaires? de|"
                  r"remuneration de|how much (does|do|is) .{0,30}(earn|make|paid|cost)|salary of|salaries of|pay of)\b")
MEASURE = re.compile(r"\b(moyen|moyenne|median|mediane|total|totale|masse salariale|somme|average|mean|sum|"
                     r"fourchette|minimum|maximum|min|max|range|par personne|each|chacun)\b")
PRONOUN_START = re.compile(r"^(et |and |aussi |also )?(son|sa|ses|leur|leurs|il|elle|ils|elles|his|her|their|"
                           r"he|she|they)\b")
PRONOUN_ATTR = re.compile(r"\b(son|sa|ses|leur|leurs|his|her|their)\s+(salaire|manager|responsable|solde|conges?|"
                          r"poste|equipe|anciennete|contrat|adresse|e-?mail|note|evaluation|salary|leave|team|"
                          r"contract|seniority|review|rating|balance)\b")
# tournures impersonnelles : « il me reste », « il y a », « il faut »... (pas de personne visée)
IMPERSONAL = re.compile(r"^(et |aussi )?il (me |m'|nous |vous |te |t'|lui |leur )?(reste|restait|y a|y aura|faut|"
                        r"existe|manque|est possible|est interdit|est obligatoire|s'agit)")
VAGUE = re.compile(r"\b(meilleurs?|meilleures?|pires?|top|plus performants?|moins performants?|best|worst|"
                   r"top performers?|high performers?|low performers?|les plus forts|les plus faibles)\b")
PEOPLE = re.compile(r"\b(salaries?|employes?|collaborateurs?|personnes|profils|employees?|people|staff|equipes?|"
                    r"managers?|performers?)\b")
CRITERION = re.compile(r"\b(note|notes|evaluation|evaluations|rating|ratings|objectifs?|objectives?|anciennete|"
                       r"seniority|salaire|salary|formation|training|score|absence|conges?|ventes?|sales)\b")


def _specified_group(question: str) -> bool:
    """Un département, un site ou une personne précise est nommé(e)."""
    hints = " ".join(link_values(question)["hints"])
    return bool(re.search(r"departments\.code|sites\.city|first_name", hints))


def check(question: str, role: str, has_history: bool, lang: str = "fr"):
    t = norm(question)
    en = lang == "en"
    asks = []

    group_vague = bool(GROUP.search(t)) and not MY_TEAM.search(t) and not _specified_group(question)
    if group_vague:
        asks.append("which team do you mean (a department, a site, or a manager's team)?" if en else
                    "de quelle équipe parlez-vous (un département, un site, ou l'équipe d'un manager) ?")
    if EARN.search(t) and (group_vague or (GROUP.search(t) and not MY_TEAM.search(t))) and not MEASURE.search(t):
        asks.append("do you want the average salary, the total payroll, or the salary range?" if en else
                    "souhaitez-vous le salaire moyen, la masse salariale totale, ou la fourchette (min-max) ?")
    pronoun_start = PRONOUN_START.search(t) and not IMPERSONAL.search(t)
    if not has_history and (pronoun_start or PRONOUN_ATTR.search(t)) and not _specified_group(question):
        asks.append("who are you referring to (name of the person)?" if en else
                    "de quelle personne parlez-vous (nom et prénom) ?")
    if VAGUE.search(t) and PEOPLE.search(t) and not CRITERION.search(t):
        asks.append("according to which criterion (annual review rating, objectives met, seniority...)?" if en else
                    "selon quel critère (note d'entretien annuel, objectifs atteints, ancienneté…) ?")
    if not asks:
        return None
    if en:
        return "Could you clarify: " + " And ".join(asks)
    return "Pouvez-vous préciser : " + " Et ".join(asks)
