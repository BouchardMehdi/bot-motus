# Conventions du dépôt Motus

- Écrire les messages destinés aux joueurs et la documentation en français.
- Installer les dépendances Python de développement avec `python -m pip install -r requirements-dev.txt`.
- Placer le code dans `motus/`, les migrations SQLite dans `motus/migrations/` et les tests dans `tests/`.
- Versionner le modèle `.env.example` et garder les tokens Discord ainsi que les données SQLite hors de Git.
- Vérifier l’environnement Docker avec `docker compose config --quiet` et `docker compose build`.
