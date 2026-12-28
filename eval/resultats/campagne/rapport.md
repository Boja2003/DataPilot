# Résultats

| Bras | Exéc. | EX (IC 95 %) | EX niv. 1 / 2 / 3 / 4 | Outils / q | p50 / p95 (s) | Tokens / q |
|---|---|---|---|---|---|---|
| A : Baseline, un seul appel | 1 | 38 % (26 % - 49 %) | 45 % / 46 % / 19 % / 25 % | - | 22 / 48 | 9099 |
| B : Agent, catalogue complet | 1 | 51 % (40 % - 62 %) | 55 % / 64 % / 38 % / 25 % | 2,8 | 40 / 209 | 29007 |
| C : Agent complet | 1 | 50 % (39 % - 61 %) | 55 % / 64 % / 19 % / 50 % | 3,9 | 58 / 212 | 19212 |
| A9 : Baseline, modèle 9b | 1 | 46 % (35 % - 57 %) | 65 % / 36 % / 44 % / 38 % | - | 35 / 83 | 9088 |

| Bras | Répond | Juste quand il répond | Rappel des tables | Appels inutiles / q | Auto-correction | Stabilité | Interprétation énoncée (niv. 4) |
|---|---|---|---|---|---|---|---|
| A | 100 % | 38 % | 98 % | - | - | - | 50 % |
| B | 96 % | 54 % | 94 % | 0,56 | 17 % de 12 | - | 0 % |
| C | 96 % | 52 % | 92 % | 0,56 | 39 % de 18 | - | 0 % |
| A9 | 100 % | 46 % | 97 % | - | - | - | 50 % |

Verdicts :

- A : resultat_different 31, juste 27, erreur_sql 7, colonnes_en_trop 5, interpretation_tue 1, delai_depasse 1
- B : juste 37, resultat_different 23, colonnes_en_trop 8, sans_reponse 3, interpretation_tue 1
- C : juste 36, resultat_different 29, colonnes_en_trop 4, sans_reponse 3
- A9 : juste 33, resultat_different 21, erreur_sql 10, colonnes_en_trop 7, interpretation_tue 1

Écarts entre bras (McNemar exact, verdict majoritaire de chaque question) :

| De | Vers | Gagnées | Perdues | p | Écart démontré à 5 % ? |
|---|---|---|---|---|---|
| A | B | 13 | 3 | 0,021 | oui |
| A | C | 15 | 6 | 0,078 | non |
| A | A9 | 15 | 9 | 0,307 | non |
| B | C | 9 | 10 | 1,000 | non |
| B | A9 | 8 | 12 | 0,503 | non |
| C | A9 | 11 | 14 | 0,690 | non |

![Résultats](rapport.png)
