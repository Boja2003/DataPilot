# Résultats

| Bras | Exéc. | EX (IC 95 %) | EX niv. 1 / 2 / 3 / 4 | Outils / q | p50 / p95 (s) | Tokens / q |
|---|---|---|---|---|---|---|
| A : Baseline, un seul appel | 1 | 38 % (26 % - 49 %) | 45 % / 46 % / 19 % / 25 % | - | 22 / 48 | 9099 |
| B : Agent, catalogue complet | 1 | 53 % (42 % - 64 %) | 55 % / 68 % / 38 % / 25 % | 2,5 | 39 / 202 | 26078 |
| C : Agent complet | 1 | 51 % (40 % - 62 %) | 60 % / 57 % / 38 % / 38 % | 3,8 | 79 / 510 | 18733 |
| E : L avec relecture du SQL | 1 | 56 % (44 % - 67 %) | 55 % / 68 % / 38 % / 50 % | 4,1 | 85 / 314 | 43543 |
| A9 : Baseline, modèle 9b | 1 | 46 % (35 % - 57 %) | 65 % / 36 % / 44 % / 38 % | - | 35 / 83 | 9088 |

| Bras | Répond | Juste quand il répond | Rappel des tables | Appels inutiles / q | Auto-correction | Stabilité | Interprétation énoncée (niv. 4) |
|---|---|---|---|---|---|---|---|
| A | 100 % | 38 % | 98 % | - | - | - | 50 % |
| B | 99 % | 54 % | 97 % | 0,10 | 10 % de 10 | - | 100 % |
| C | 99 % | 52 % | 93 % | 0,10 | 45 % de 20 | - | 100 % |
| E | 100 % | 56 % | 98 % | 0,22 | 25 % de 20 | - | 100 % |
| A9 | 100 % | 46 % | 97 % | - | - | - | 50 % |

Verdicts :

- A : resultat_different 31, juste 27, erreur_sql 7, colonnes_en_trop 5, interpretation_tue 1, delai_depasse 1
- B : juste 38, resultat_different 26, colonnes_en_trop 7, sans_reponse 1
- C : juste 37, resultat_different 30, colonnes_en_trop 4, sans_reponse 1
- E : juste 40, resultat_different 25, colonnes_en_trop 7
- A9 : juste 33, resultat_different 21, erreur_sql 10, colonnes_en_trop 7, interpretation_tue 1

Écarts entre bras (McNemar exact, verdict majoritaire de chaque question) :

| De | Vers | Gagnées | Perdues | p | Écart démontré à 5 % ? |
|---|---|---|---|---|---|
| A | B | 15 | 4 | 0,019 | oui |
| A | C | 18 | 8 | 0,076 | non |
| A | E | 20 | 7 | 0,019 | oui |
| A | A9 | 15 | 9 | 0,307 | non |
| B | C | 11 | 12 | 1,000 | non |
| B | E | 7 | 5 | 0,774 | non |
| B | A9 | 9 | 14 | 0,405 | non |
| C | E | 13 | 10 | 0,678 | non |
| C | A9 | 10 | 14 | 0,541 | non |
| E | A9 | 10 | 17 | 0,248 | non |

![Résultats](rapport.png)
