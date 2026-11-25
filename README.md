# Motus

Motus est un projet de bot Discord de jeu de lettres en français. Ce dépôt contient l’arborescence et l’environnement d’installation pour démarrer le développement.

## Préparer l’environnement

Avec Python 3.12, créer un environnement virtuel et installer les dépendances.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
```

Sous PowerShell, utiliser `.\.venv\Scripts\Activate.ps1` pour activer l’environnement.

L’image Docker prépare Python et les dépendances dans un conteneur sans privilèges root. Pour vérifier l’installation avec Docker Compose v2, lancer les commandes suivantes.

```bash
docker compose config --quiet
docker compose build
docker compose run --rm bot
```

Le conteneur affiche la version de Python, puis s’arrête. Le volume `motus-data` est prévu pour la future base SQLite. Le modèle `.env.example` indique où placer le token lorsque le bot sera prêt à se connecter à Discord.

## Arborescence

| Dossier | Usage prévu |
| --- | --- |
| `motus/` | Code Python du bot et moteur de jeu |
| `motus/migrations/` | Migrations SQLite |
| `scripts/` | Outils destinés au développement et à l’exploitation |
| `tests/` | Tests automatisés |
| `words/` | Sources et données lexicales |
| `docs/` | Documentation technique |
| `data/` | Données locales persistantes |
