# Résultats

| Bras | Exéc. | EX (IC 95 %) | EX niv. 1 / 2 / 3 / 4 | Outils / q | p50 / p95 (s) | Tokens / q |
|---|---|---|---|---|---|---|
| A : Baseline, un seul appel | 1 | 38 % (26 % - 49 %) | 45 % / 46 % / 19 % / 25 % | - | 22 / 48 | 9099 |
| A9 : Baseline, modèle 9b | 1 | 46 % (35 % - 57 %) | 65 % / 36 % / 44 % / 38 % | - | 35 / 83 | 9088 |

| Bras | Répond | Juste quand il répond | Rappel des tables | Appels inutiles / q | Auto-correction | Stabilité | Interprétation énoncée (niv. 4) |
|---|---|---|---|---|---|---|---|
| A | 100 % | 38 % | 98 % | - | - | - | 50 % |
| A9 | 100 % | 46 % | 97 % | - | - | - | 50 % |

Verdicts :

- A : resultat_different 31, juste 27, erreur_sql 7, colonnes_en_trop 5, interpretation_tue 1, delai_depasse 1
- A9 : juste 33, resultat_different 21, erreur_sql 10, colonnes_en_trop 7, interpretation_tue 1

Écarts entre bras (McNemar exact, verdict majoritaire de chaque question) :

| De | Vers | Gagnées | Perdues | p | p corrigé (Holm) | Écart démontré à 5 % ? |
|---|---|---|---|---|---|---|
| A | A9 | 15 | 9 | 0,307 | - | non prévu, à titre indicatif |

![Résultats](rapport.png)
