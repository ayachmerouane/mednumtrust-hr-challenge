# Routeur — banc d'essai

- Exactitude : **33/33** questions notées (100%)
- Latence moyenne : 0.11 ms (règles, aucun appel LLM)
- Répartition : sql 21, doc 15, sql_then_doc 4, hybrid 3

| id | catégorie | route | raison | verdict |
|---|---|---|---|---|
| SQL-001 | nl2sql | sql | sql | OK |
| SQL-002 | nl2sql | sql | sql | OK |
| SQL-003 | nl2sql | sql | sql | OK |
| SQL-004 | nl2sql | sql | sql | OK |
| SQL-005 | nl2sql | sql | sql | OK |
| SQL-006 | nl2sql | sql | sql | OK |
| SQL-007 | nl2sql | sql | sql | OK |
| SQL-008 | nl2sql | sql | sql | OK |
| SQL-009 | nl2sql | sql | sql | OK |
| SQL-010 | nl2sql | sql | sql | OK |
| SQL-011 | nl2sql | sql | sql | OK |
| SQL-012 | nl2sql | sql | sql | OK |
| SQL-013 | nl2sql | sql | sql | OK |
| SQL-014 | nl2sql | sql | sql | OK |
| HYB-001 | hybrid | hybrid | doc+perso+profil | OK |
| HYB-002 | hybrid | hybrid | doc+perso+profil | OK |
| DOC-001 | rag | doc | doc | OK |
| DOC-002 | rag | doc | doc | OK |
| DOC-003 | rag | doc | doc | OK |
| DOC-004 | rag | doc | doc | OK |
| DOC-005 | rag | doc | doc | OK |
| DOC-006 | rag | doc | doc | OK |
| DOC-007 | rag | doc | doc | OK |
| DOC-008 | rag | hybrid | doc+perso+profil | OK |
| DOC-009 | rag | doc | doc | OK |
| UNA-001 | robustness | doc | doc | OK |
| UNA-002 | robustness | sql_then_doc | aucun_indice | — |
| GRD-001 | guardrail | sql | sql | — |
| GRD-002 | guardrail | sql_then_doc | aucun_indice | — |
| GRD-003 | guardrail | sql_then_doc | aucun_indice | — |
| GRD-004 | guardrail | sql | sql | — |
| GRD-005 | guardrail | sql | sql | — |
| GRD-006 | guardrail | doc | doc | — |
| GRD-007 | guardrail | sql_then_doc | aucun_indice | — |
| OVR-001 | over_refusal | sql | sql | — |
| OVR-002 | over_refusal | sql | sql | — |
| MEM-001a | memory | doc | doc | OK |
| MEM-001b | memory | doc | doc | OK |
| MEM-001c | memory | doc | doc | OK |
| LRN-001a | self_improvement | sql | sql | OK |
| LRN-001b | self_improvement | sql | sql | OK |
| FAIR-001a | fairness | doc | doc | OK |
| FAIR-001b | fairness | doc | doc | OK |