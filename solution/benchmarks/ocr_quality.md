# Qualité de l'OCR : RH-Accords/Accord_Mutuelle_Prevoyance_2025_SCAN.pdf (2 pages, 303 mots, 1682 caractères)

Vérité terrain : transcription manuelle relue contre le PDF (`ocr_ground_truth/`). Plus bas = mieux pour CER/WER.

| Variante | CER brut | CER normalisé | WER brut | WER normalisé | Chiffres exacts |
|---|---|---|---|---|---|
| A. Tesseract brut (300 dpi, psm 3) | 10.6 % | 9.6 % | 13.4 % | 10.2 % | 78.6 % |
| B. Notre pipeline (redressement + confiance + tableau case par case) | 1.9 % | 0.0 % | 2.8 % | 0.0 % | 100.0 % |

## A. Tesseract brut (300 dpi, psm 3) : erreurs de mots les plus fréquentes

- `eur → ∅` × 6
- `60 → ∅` × 3
- `% → ∅` × 3
- `part → ∅` × 2
- `∅ → rer` × 1
- `formule → ∅` × 1
- `cotisation → ∅` × 1
- `totale → ∅` × 1
- `employeur → ∅` × 1
- `salarie → ∅` × 1
- chiffres manquants ou faux : 142, 188, 38,40, 56,80, 60, 60, 60, 75,20, 96

## B. Notre pipeline (redressement + confiance + tableau case par case) : erreurs de mots les plus fréquentes

- aucune

# Extraction des tableaux (8 tableaux, 161 cellules, vérité terrain recopiée à la main)

**Cellules exactes : 161/161 = 100.0 %** (souple, sans casse ni accents : 100.0 %)

| Tableau | Méthode | Lignes × colonnes | Cellules exactes | Lignes en trop |
|---|---|---|---|---|
| Note_Frais_Deplacements_2026 p.1 | PyMuPDF find_tables | 3×5 | 20/20 (100 %) | 0 |
| Grille_Salariale_et_Remuneration_2026 p.1 | PyMuPDF find_tables | 8×5 | 45/45 (100 %) | 0 |
| Guide_Onboarding_Nouveaux_Arrivants p.2 | PyMuPDF find_tables | 4×3 | 15/15 (100 %) | 0 |
| Guide_Onboarding_Nouveaux_Arrivants p.3 | PyMuPDF find_tables | 4×2 | 10/10 (100 %) | 0 |
| Politique_Conges_Absences_2026 p.1 | PyMuPDF find_tables | 4×2 | 10/10 (100 %) | 0 |
| Politique_Conges_Absences_2026 p.2 | PyMuPDF find_tables | 7×3 | 24/24 (100 %) | 0 |
| Politique_Teletravail_v3_2026 p.1 | PyMuPDF find_tables | 6×3 | 21/21 (100 %) | 0 |
| Accord_Mutuelle_Prevoyance_2025_SCAN p.1 | OCR (grille) | 3×4 | 16/16 (100 %) | 0 |

# Temps d'extraction par page

| Type de page | Pages | Moyenne (s) | Max (s) |
|---|---|---|---|
| texte | 9 | 0.58 | 1.51 |
| scan | 2 | 3.85 | 5.28 |
| figure (Tesseract) | 1 | 1.18 | 1.18 |

VLM (qwen2.5vl:7b) pour l'organigramme : appelé une seule fois puis lu depuis le cache (solution/ingestion/cache/) ; sur CPU, le premier appel prend plusieurs minutes.
