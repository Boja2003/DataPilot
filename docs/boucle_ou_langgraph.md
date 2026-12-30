# Boucle maison ou LangGraph ?

L'agent existe en deux versions : une boucle `for` ([agent.py](../src/datapilot/agent.py)) et un
graphe LangGraph ([graphe.py](../src/datapilot/graphe.py)). Les outils, les consignes et les
garde-fous sont les mêmes. Les tests de l'agent passent sur les deux.

## Ce que LangGraph m'apporte

- **Une pause qui dure.** Une requête trop coûteuse attend l'accord d'un humain. L'état est dans
  SQLite : la réponse peut arriver après un redémarrage. Avec la boucle, il aurait fallu écrire
  moi-même la sauvegarde et la reprise au bon endroit.
- **La reprise après une panne du modèle**, sans refaire les requêtes déjà exécutées.
- **Des étapes faciles à ajouter.** La relecture du SQL est un nœud et une arête, sans toucher au
  reste.

## Ce que j'y perds

- **De la lisibilité.** La boucle se lit de haut en bas. Dans le graphe, il faut suivre des nœuds, des
  arêtes et un dictionnaire d'état.
- **Des pièges nouveaux.** À la reprise, un nœud en pause est réexécuté depuis le début : il ne doit
  donc rien faire d'autre que poser sa question. Et tout l'état doit pouvoir être enregistré.
- **Des dépendances en plus**, à suivre et à mettre à jour.

## Ce que ça ne change pas

La qualité des réponses. Le framework enchaîne les étapes, il ne rend pas le modèle meilleur.

## Ma décision

LangGraph pour l'API, parce que l'approbation humaine demande un état durable. Pour un script ou une
évaluation sans interruption, la boucle suffit.

Je n'ai pas utilisé `ToolNode`, le nœud d'outils tout fait : mes outils renvoient déjà leurs erreurs
avec un conseil, et je refuse les appels répétés, ce qu'il aurait fallu réécrire autour.
