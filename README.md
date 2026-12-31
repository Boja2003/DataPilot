# DataPilot

Agent qui répond à des questions en français sur les accidents de la route en France (données
officielles BAAC, 2019 à 2025) : il écrit le SQL, l'exécute et montre la requête utilisée.

## Utiliser les outils depuis Claude Desktop (MCP)

Le serveur [serveur_mcp.py](src/datapilot/serveur_mcp.py) expose les quatre outils de l'agent
(`search_schema`, `run_sql`, `make_chart`, `search_docs`) et le catalogue des tables.

Ouvrir le fichier `claude_desktop_config.json` depuis les paramètres de Claude Desktop (rubrique
Développeur, ou Application de bureau selon la version), puis ajouter (en adaptant le chemin) :

```json
{
  "mcpServers": {
    "datapilot-baac": {
      "command": "C:\\chemin\\vers\\datapilot\\.venv\\Scripts\\python.exe",
      "args": ["-m", "datapilot.serveur_mcp"]
    }
  }
}
```

Quitter complètement Claude Desktop, puis le rouvrir.

### Function calling ou MCP ?

- **Function calling** : le format dans lequel un modèle demande l'appel d'une fonction. C'est mon
  programme qui décrit les outils au modèle et qui exécute l'appel.
- **MCP** : un protocole qui sépare les outils de l'application. J'écris le serveur une fois, et tout
  client compatible peut découvrir les outils et les appeler.

Les deux se complètent : un client MCP transmet en général les outils à son modèle par function calling.

### Les mêmes garde-fous

Les contrôles sont dans les outils et dans la connexion à la base, pas dans l'agent. Ils s'appliquent
donc aussi à un client extérieur : lecture seule, tables du catalogue uniquement, 10 secondes et 1 000
lignes au maximum. Les tests rejouent les attaques SQL à travers le protocole et vérifient que le refus
est le même que pour l'agent.

Ce que MCP ne reprend pas : le nombre d'étapes limité et l'approbation humaine des requêtes lourdes,
qui appartiennent à l'agent. Une requête trop lourde est arrêtée par le délai.
