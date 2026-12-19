"""Liaison des valeurs (entity linking) : repère dans la question les valeurs connues de la base
et en déduit les tables et les filtres SQL. Sans LLM, instantané.

    link_values("Combien d'ETP y a-t-il dans la data ?")
    -> {"tables": ["departments"], "hints": ["« la data » = departments.code = 'DATA'"]}

Sources : référentiels lus dans les vues secure (départements, sites, types de congé, annuaire),
surnoms de la règle R16, et vocabulaire fixe (contrats, modes de travail, grades, statuts).
"""
import re
import unicodedata
from functools import lru_cache

from solution.api import db


def n(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    s = s.replace("’", "'")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9' ]+", " ", s)).strip()


# Vocabulaire fixe : (motif sur le texte normalisé, tables, indice SQL)
STATIC = [
    (r"\bcdi\b", ["employees"], "contract_type = 'CDI'"),
    (r"\bcdd\b", ["employees"], "contract_type = 'CDD'"),
    (r"\b(stagiaires?|stages?|interns?|internships?)\b", ["employees"], "contract_type = 'Stage'"),
    (r"\b(alternants?|alternance|apprentis?|apprentices?)\b", ["employees"], "contract_type = 'Alternance'"),
    (r"\b(full ?remote|fully remote|teletravail (a 100|complet|total)|100 ?% (a distance|teletravail)|remote)\b",
     ["employees"], "work_mode = 'remote'"),
    (r"\b(hybride|hybrid)\b", ["employees"], "work_mode = 'hybrid'"),
    (r"\b(sur site|onsite|on site|presentiel)\b", ["employees"], "work_mode = 'onsite'"),
    (r"\bg[1-8]\b", ["job_positions", "salary_grid"], "grade = '<n>'"),
    (r"\b(par|chaque|each|per|by) sites?\b|\bsites?\b|\bagences?\b", ["sites"], None),
    (r"\bdepartements?\b|\bdepartments?\b|\bpar service\b|\bpoles?\b", ["departments"], None),
    (r"\b(arrets? maladie|absences?|absents?|conges? (valides|poses|pris|approuves)|demandes? de conges?)\b",
     ["leave_requests"], None),
    (r"\bcadres?\b", ["job_positions", "salary_grid"], "salary_grid.status_label = 'Cadre' (G5-G8)"),
    (r"\bnon[- ]cadres?\b", ["job_positions", "salary_grid"], "salary_grid.status_label = 'Non-cadre'"),
    (r"\b(etp|fte)\b", ["employees"], "SUM(fte) des salariés actifs (R3)"),
    (r"\b(en attente|pending)\b", ["leave_requests"], "leave_requests.status = 'pending'"),
    (r"\b(refusees?|rejected|rejetees?)\b", ["leave_requests"], "status = 'rejected'"),
    (r"\bpostes?\b.{0,30}\bouverts?\b|\bopen (positions?|postings?)\b|\brecrutements? en cours\b", ["job_postings"],
     "job_postings.status = 'open'"),
    (r"\b(pourvus?|filled)\b", ["job_postings"], "job_postings.status = 'filled'"),
    (r"\b(turnover|rotation du personnel)\b", ["employees"], "R8 : départs de l'année / effectif au 1er janvier"),
    (r"\b(manager|responsable|n\+1|chef)\b", ["employees"], "employees.manager_id (auto-jointure)"),
    (r"\b(mon equipe|my team|mes collaborateurs|mes rapports)\b", ["employees"], "manager_id = me() (R12)"),
    (r"\b(anciennete|seniority)\b", ["employees"], "hire_date jusqu'au 2026-12-01 (R7)"),
    (r"\b(candidatures?|candidats?|applications?)\b", ["applications"], None),
    (r"\b(formations?|trainings?)\b", ["trainings"], None),
    (r"\b(entretiens? annuels?|evaluations?|reviews?|notes? annuelles?)\b", ["performance_reviews"], None),
    # attention : "salariés" sans accents = "salaries" ; on ne reconnaît donc PAS le mot anglais "salaries"
    (r"\b(salaires?|salary|remuneration|remunerations|paid|wages?)\b|\b(sont|est|etre|suis) payes?\b", ["salaries"],
     "salaire courant = R4 ; stats CDI/CDD (R5)"),
    (r"\b(salaries?|salarie|employes?|employees?|effectifs?|personnes|collaborateurs?|headcount|staff|"
     r"pionniers?|qui)\b", ["employees"], None),
    (r"\bgrades?\b", ["job_positions", "salary_grid"], None),
    (r"\b(teletravail|remote work|travail a distance)\b", ["employees", "job_positions"],
     "job_positions.job_family (utilisée par la politique de télétravail)"),
    (r"\b(solde|reste|restants?|remaining)\b.*\b(conges?|rtt|cp)\b|\b(conges?|rtt|cp)\b.*\b(solde|reste|restants?)\b",
     ["leave_balances"], "restant = accrued_days + carried_over_days - taken_days (R9)"),
]


@lru_cache(maxsize=1)
def _catalog():
    """Valeurs de référence lues dans la base (via le rôle applicatif, vues secure)."""
    cat = []   # (motif normalisé, tables, indice)
    try:
        with db.app_conn() as con:
            for code, name in con.execute("SELECT code, name FROM secure.departments"):
                hint = f"departments.code = '{code}' ({name})"
                cat.append((rf"\b{re.escape(n(name))}\b", ["departments"], hint))
                if len(code) >= 3:
                    cat.append((rf"\b{re.escape(n(code))}\b", ["departments"], hint))
            for name, city in con.execute("SELECT name, city FROM secure.sites"):
                hint = f"sites.city = '{city}' ({name})"
                cat.append((rf"\b{re.escape(n(name))}\b", ["sites"], hint))
                cat.append((rf"\b{re.escape(n(city))}\b", ["sites"], hint))
            for code, label in con.execute("SELECT leave_type_code, label FROM secure.leave_types"):
                hint = f"leave_type_code = '{code}' ({label})"
                cat.append((rf"\b{re.escape(n(label))}\b", [], hint))      # filtre, pas une table
            for first, last in con.execute("SELECT first_name, last_name FROM secure.employees"):
                full = n(f"{first} {last}")
                cat.append((rf"\b{re.escape(full)}\b", ["employees"],
                            f"first_name = '{first}' AND last_name = '{last}'"))
            for (rule,) in con.execute("SELECT text FROM nl2sql.rules WHERE rule_id = 'R16'"):
                # "la data" = DATA, "l'IT" / "la tech" = ENG ...
                for group, code in re.findall(r'((?:"[^"]+"\s*/?\s*)+)=\s*([A-Z]+)', rule):
                    for nick in re.findall(r'"([^"]+)"', group):
                        cat.append((rf"(^|\s){re.escape(n(nick))}\b", ["departments"],
                                    f"« {nick} » = departments.code = '{code}' (R16)"))
    except Exception:  # noqa: BLE001 - sans base, on garde le vocabulaire fixe
        pass
    # quelques formes courantes non listées dans R16
    for pat, code in [(r"\b(data et ia|data ia|equipe data)\b", "DATA"), (r"\b(les rh|ressources humaines)\b", "RH"),
                      (r"\b(la finance|les finances)\b", "FIN"), (r"\b(le juridique|legal)\b", "LEG"),
                      (r"\b(la securite|securite et conformite)\b", "SEC"), (r"\b(le produit|product)\b", "PROD"),
                      (r"\b(les commerciaux|commercial)\b", "SALES"), (r"\b(service client|customer support)\b", "SUP")]:
        cat.append((pat, ["departments"], f"departments.code = '{code}'"))
    return cat


def link_values(question: str) -> dict:
    q = n(question)
    tables, hints = [], []
    grid_only = re.search(r"\b(grille|fourchette|bande|band|range|minimum|maximum)\b", q) and \
        not re.search(r"\b(paye|payes|touche|gagne|actuel|moyen|average|median)\b", q)
    for pat, ts, hint in STATIC + _catalog():
        m = re.search(pat, q)
        if m and grid_only and "salaries" in ts:
            tables.append("salary_grid")         # la grille salariale, pas les salaires individuels
            continue
        if m:
            tables += ts
            if hint:
                hints.append(hint.replace("<n>", m.group(0).upper()) if "<n>" in hint else hint)
    return {"tables": list(dict.fromkeys(tables)), "hints": list(dict.fromkeys(hints))}
