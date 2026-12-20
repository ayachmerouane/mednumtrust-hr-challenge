# Organigramme (image) : faits retrouvés

Source : `Direction/Organigramme_Gouvernance_2026.pdf` p.1. Vérité terrain : `orgchart_ground_truth.json` (21 faits lus dans l'image, à valider). Un fait compte s'il est retrouvé en entier sur une même ligne.

| Variante | Faits retrouvés | Taux |
|---|---|---|
| VLM qwen2.5vl:7b (retenu) | 21/21 | 100% |
| Tesseract fra (psm 3) | 3/21 | 14% |

| Fait | VLM qwen2.5vl:7b (retenu) | Tesseract fra (psm 3) |
|---|---|---|
| F01 Direction Générale : Mathieu Bonnet | ✓ | ✗ |
| F02 Mathieu Bonnet est Président(e) du CODIR | ✓ | ✓ |
| F03 Ressources Humaines : Yasmine Dubois | ✓ | ✗ |
| F04 Finance : Aïcha Bertrand | ✓ | ✗ |
| F05 Juridique : Claire Fournier | ✓ | ✗ |
| F06 Ingénierie : Mariem Laurent | ✓ | ✗ |
| F07 Data & IA : Vincent Tran | ✓ | ✗ |
| F08 Sécurité & Conformité : Manon Laurent | ✓ | ✗ |
| F09 Produit : Mélanie Lefebvre | ✓ | ✗ |
| F10 Commercial : Sarah Girard | ✓ | ✗ |
| F11 Support Client : Mélanie Bouazizi | ✓ | ✗ |
| F12 CSE : 8 élus titulaires | ✓ | ✗ |
| F13 CSE : réunion mensuelle | ✓ | ✓ |
| F14 Comité Éthique & IA présidé par le/la DPO | ✓ | ✗ |
| F15 Comité Éthique & IA : réunion trimestrielle | ✓ | ✗ |
| F16 CSSCT : santé, sécurité et conditions de travail | ✓ | ✗ |
| F17 Référent harcèlement : désigné au sein du CSE + 1 référent RH | ✓ | ✗ |
| F18 Comité HDS : piloté par le RSSI | ✓ | ✗ |
| F19 Comité HDS : audit annuel | ✓ | ✗ |
| F20 Le Comité Éthique & IA valide tout nouvel usage d'IA générative sur des données RH ou de santé | ✓ | ✓ |
| F21 Contact : comite-ethique-ia@mednumtrust.com | ✓ | ✗ |
