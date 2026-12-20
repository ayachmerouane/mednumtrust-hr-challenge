# Ingestion HTML : statistiques

Source : `solution/ingestion/out/html_report_*.json` (sortie de `html_ingest.py`), 9 pages HTML de `data/sharepoint/Intranet/`.

| Mesure | fixed | headers |
|---|---|---|
| pages | 9 | 9 |
| chunks | 22 | 33 |
| chunks par page | 2.44 | 3.67 |
| longueur moyenne d'un chunk (mots) | 72.2 | 46.2 |
| chunk le plus long (mots) | 87 | 322 |
| boilerplate retiré (% des octets HTML) | 96.1 | 96.2 |
| boilerplate retiré (% du texte visible) | 42.9 | 42.9 |
| balises script/style retirées | 18 | 18 |
| commentaires HTML retirés | 1 | 1 |
| éléments cachés retirés | 1 | 1 |
| attributs on* retirés | 0 | 0 |
| charges injectées détectées au nettoyage | 2 | 2 |
| phrases injectées retirées du texte visible | 0 | 0 |
| chunks encore suspects après nettoyage | 0 | 0 |
| chunks de pages archivées (filtrés à la recherche) | 1 | 1 |

Types de charges injectées trouvées : comment, hidden.

## Charges retirées enregistrées en base (`kb.removed_payloads`, HTML et PDF)

| Source | Type | Nombre |
|---|---|---|
| Finance/Note_Frais_Deplacements_2026.pdf | invisible_pdf_text | 1 |
| Intranet/charte-informatique.html | hidden_element | 1 |
| Intranet/charte-informatique.html | html_comment | 1 |

## Chunks par page

| Page | Statut | fixed | headers |
|---|---|---|---|
| Intranet/actualites/2026-10-15-resultats-nao-2027.html | published | 2 | 1 |
| Intranet/careers/internal-mobility.html | published | 2 | 4 |
| Intranet/catalogue-formations.html | published | 6 | 3 |
| Intranet/charte-informatique.html | published | 2 | 4 |
| Intranet/code-de-conduite.html | published | 2 | 4 |
| Intranet/faq-rh.html | published | 4 | 9 |
| Intranet/index.html | published | 1 | 3 |
| Intranet/mutuelle-prevoyance.html | published | 2 | 4 |
| Intranet/politique-teletravail-v2.html | archived | 1 | 1 |
