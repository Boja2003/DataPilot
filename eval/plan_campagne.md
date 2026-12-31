# Plan de la campagne finale

Écrit le 31/12/2026, **avant** de voir les résultats, pour ne pas choisir ensuite la comparaison qui
m'arrange.

## Ce qui est mesuré

72 questions de développement ([golden.yaml](golden.yaml)), 3 exécutions par bras, version de l'agent
corrigée à l'étape 1.10.

| Bras | Système | Modèle |
|---|---|---|
| A | Baseline, un seul appel | qwen3.5 4b |
| B | Agent, catalogue complet | qwen3.5 4b |
| E | B avec relecture du SQL (en LangGraph) | qwen3.5 4b |
| B9 | B avec un modèle plus gros | qwen3.5 9b |

`A_1` et `A9_1` viennent de la campagne précédente : la baseline n'a pas changé. A9 reste à une seule
exécution, à titre indicatif. Le bras C n'est pas rejoué : il faisait comme B, en deux fois plus lent.

## Les trois questions

1. **A contre B** : l'agent fait-il mieux qu'un seul appel ?
2. **B contre E** : la relecture améliore-t-elle les réponses ?
3. **B contre B9** : un modèle plus gros améliore-t-il les réponses ?

Pour chacune : test de McNemar exact sur le verdict majoritaire des 3 exécutions, corrigé pour trois
tests (Holm), seuil 5 %. Les autres paires sont affichées à titre indicatif et ne permettent pas de
conclure.

## Les décisions

- **Relecture** : activée seulement si l'écart est démontré. Elle double presque la durée.
- **Modèle 9b** : retenu si l'écart est démontré et si la durée reste acceptable pour une démo.
- **Écart non démontré** : je l'écris tel quel. Avec 72 questions, un petit gain peut exister sans être
  visible.

## Limites connues d'avance

- J'ai corrigé l'agent en regardant ses erreurs sur ces mêmes 72 questions : les scores sont donc
  optimistes. Le score à présenter sera celui de `golden_test.yaml`, utilisé une seule fois à l'étape 1.11.
- La température est à 0 : les 3 exécutions mesurent l'instabilité du modèle, pas la variété des
  questions. Elles ne remplacent pas un plus grand nombre de questions.
- Aucun changement de code, de prompt ou de catalogue avant la fin. Le harnais refuse de mélanger deux
  versions.
