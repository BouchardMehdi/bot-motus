# Motus

Motus est un bot Discord de jeu de lettres en français. Lance `/motus` pour jouer au mot du jour ou `/aide` pour revoir les règles.

## Configurer Discord

1. Créer une application dans le [Discord Developer Portal](https://discord.com/developers/applications). Dans l’onglet **Bot**, générer un token. Laisser le champ **Interactions Endpoint URL** vide dans **General Information** pour recevoir les commandes par la passerelle Discord.
2. Dans **Installation**, configurer l’installation sur un serveur (**Guild Install**) avec les scopes `bot` et `applications.commands`. Ouvrir le lien d’installation et choisir un serveur de test. Les intents privilégiés peuvent rester désactivés.
3. Copier `.env.example` vers `.env` et renseigner `DISCORD_TOKEN`. Pour limiter la synchronisation des commandes au serveur de test, activer le mode développeur dans Discord, copier l’identifiant de ce serveur et le renseigner dans `DISCORD_TEST_GUILD_ID`. Laisser ce champ vide pour une synchronisation globale.

Sous PowerShell, `Copy-Item .env.example .env` permet de créer le fichier lors de la première installation. Conserver `.env` en local.

## Préparer l’environnement

Avec Python 3.12, créer un environnement virtuel et installer les dépendances.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
```

Sous PowerShell, utiliser `.\.venv\Scripts\Activate.ps1` pour activer l’environnement.

Pour lancer le bot en local et exécuter les tests, utiliser les commandes suivantes depuis la racine du dépôt. Les tests utilisent des valeurs fictives et fonctionnent sans connexion à Discord.

```bash
python -m pytest
python -m scripts.generate_dictionary
python -m motus
```

## Démarrer avec Docker Compose

L’image exécute le bot sans privilèges root. Le volume `motus-data` conserve la base SQLite sous `/app/data`. Le chemin par défaut est `data/motus.db`. Pour le modifier avec `DATABASE_PATH`, garder la base dans le volume lors d’un lancement avec Docker. Utiliser Docker Compose v2.24 ou une version ultérieure.

```bash
docker compose config --quiet
docker compose build
docker compose up -d
docker compose logs -f bot
```

Lorsque les journaux indiquent que Motus est connecté, essayer `/motus` sur le serveur. `Ctrl+C` quitte le suivi des journaux. `docker compose down` arrête le bot et conserve le volume de données.

## Sauvegarder et restaurer SQLite

La commande `motus.backup save` crée un instantané cohérent pendant que Motus tourne, y compris quand SQLite utilise son journal WAL. Elle vérifie la copie et refuse d’écraser une sauvegarde existante. Garder une copie hors du VPS dans un emplacement privé, car elle contient les grilles et les identifiants Discord. [API de sauvegarde SQLite](https://www.sqlite.org/backup.html)

Depuis le dossier du projet sur le VPS, créer une sauvegarde et la sortir du volume Docker.

```bash
umask 077
nom="motus-$(date +%Y%m%d-%H%M%S).sqlite3"
docker compose exec -T bot python -m motus.backup save "/app/data/$nom" &&
  docker compose cp "bot:/app/data/$nom" "./$nom" &&
  docker compose exec -T bot rm -- "/app/data/$nom"
```

La restauration remplace la base active. Sauvegarder d’abord son état actuel, arrêter Motus, puis utiliser le fichier à restaurer.

```bash
docker compose stop bot
docker compose run --rm --no-deps -T bot sh -c '
  set -eu
  fichier=$(mktemp /app/data/motus-restore.XXXXXX)
  trap "rm -f -- \"$fichier\"" EXIT
  cat > "$fichier"
  python -m motus.backup restore "$fichier"
' < motus-sauvegarde.sqlite3 &&
  docker compose up -d
```

Si la restauration signale des fichiers de journalisation, vérifier que Motus et les autres connexions SQLite sont bien arrêtés. Conserver la base et ses fichiers annexes ensemble avant d’intervenir. Les mêmes commandes sont utilisables en local avec `python -m motus.backup save sauvegarde.sqlite3` ou `python -m motus.backup restore sauvegarde.sqlite3` après avoir arrêté le bot pour la restauration. Elles utilisent le chemin `DATABASE_PATH` défini dans `.env`, ou `data/motus.db` par défaut.

## Administrer Motus depuis Discord

Dans `.env`, renseigner `DISCORD_ADMIN_GUILD_ID` avec l’identifiant du serveur d’administration et `DISCORD_ADMIN_USER_ID` avec l’identifiant du compte autorisé. Redémarrer le bot pour synchroniser `/admin` sur ce serveur. Lorsque les deux champs sont vides, les commandes d’administration sont désactivées.

- **`/admin maintenance activer`** suspend les nouvelles parties sur tous les serveurs. L’option **mode** permet de choisir **Mot du jour**, **Entraînement**, **Duel**, **Défi du week-end** ou **Tous les modes**. Sans cette option, la commande s’applique à tous les modes. Les joueurs peuvent reprendre les parties ouvertes, terminer les duels en cours et consulter les classements.
- **`/admin maintenance activer mode:duel duree_minutes:30`** suspend les nouveaux duels pendant 30 minutes. Chaque mode a sa propre échéance, conservée dans SQLite. Sans durée, le mode reste en maintenance jusqu’à sa désactivation manuelle. Relancer la commande remplace le délai des modes sélectionnés.
- **`/admin maintenance statut`** affiche l’état de chaque mode. **`/admin maintenance desactiver`** rouvre tous les modes. Utiliser **mode** pour consulter ou rouvrir seulement le mode choisi, même après une activation générale.
- Motus annonce publiquement le début et la fin de la maintenance en indiquant les modes concernés. Les annonces paraissent dans les salons des panneaux. Si le serveur d’administration n’a pas de panneau, le salon où la maintenance a été activée reçoit aussi les annonces de ce mode.
- Pour planifier, renseigner **debut** au format `JJ/MM/AAAA HH:MM` (heure de Paris) et **duree_minutes** dans `/admin maintenance activer`. Au début du créneau, Motus applique la maintenance et sa nouvelle échéance aux modes choisis. Le créneau survit à un redémarrage et ne démarre pas rétroactivement s’il est déjà terminé. **`/admin maintenance statut`** affiche les numéros des prochains créneaux. **`/admin maintenance annuler numero:1`** annule le créneau correspondant avant son début.
- **`/admin diagnostic`** vérifie l’accès à SQLite et l’accès en lecture aux panneaux et salons de publication. Il affiche la dernière sauvegarde enregistrée par `motus.backup save`, les publications en attente et les incidents Discord non résolus vus dans les sept derniers jours. La date de sauvegarde est enregistrée à côté de la base après chaque sauvegarde réussie. Faire défiler les salons avec l’option **page**.
- **`/admin journal`** affiche les opérations enregistrées après l’installation de cette fonctionnalité, avec leur date et leur auteur. Le journal couvre la maintenance, la publication ou le déplacement des panneaux et les retraits ou réintégrations de mots. Les actions automatiques sont attribuées à Motus. L’option **page** permet de remonter dans le journal.
- **`/admin dictionnaire retires`** liste les solutions retirées par vote, la date et les voix pour et contre. **`/admin dictionnaire reintegrer`** remet une solution dans les futurs tirages selon les filtres usuels. Renseigner **mot** et **motif**. Le résultat du vote précédent et le motif sont conservés dans le journal. Un signalement public déjà enregistré reste associé au mot.
- **`/admin arret confirmer:Oui`** déconnecte et arrête l’instance entière. Pour la relancer, utiliser `python -m motus` en local ou `docker compose up -d` sur l’hébergement. Docker relance le bot après une erreur. Après un arrêt volontaire ou un redémarrage du service Docker, relancer le conteneur avec Compose.

## Installer le panneau de jeu

1. Dans un salon comme `#motus`, lancer `/aide` avec la permission **Gérer le serveur**. Motus doit pouvoir voir le salon, envoyer des messages, intégrer des liens et lire l’historique.
2. Cliquer sur **Publier le panneau**, puis épingler le message public. Pour actualiser ou déplacer le panneau, relancer `/aide` et cliquer sur **Publier le panneau** dans le salon voulu. Motus publie le nouveau message et retire l’ancien. Les futures annonces suivent le salon du panneau.
3. Les joueurs cliquent sur **Mot du jour**, **Défi du week-end**, **Entraînement** ou **Duel**. Les grilles s’ouvrent en privé. **Consulter** donne accès au profil, au bilan privé, aux résultats, aux classements, à l’historique et aux règles.

Le panneau conserve ses boutons après un redémarrage. **Mot du jour** ouvre la partie du jour au moment du clic. **Entraînement** reprend une partie en cours ou propose de choisir ses réglages. **Duel** permet de créer un salon, de rejoindre un salon visible et de retrouver ses duels actifs. Les commandes restent disponibles comme raccourcis, dont `/aide` et `/regles`.

**Consulter → Dictionnaire** ouvre une recherche privée par début de mot. Tu peux filtrer par mode et par nombre de lettres, puis parcourir les résultats avec les boutons de pagination. Avec **`/dictionnaire`**, choisis les filtres avant de remplir l’option **mot** pour obtenir des suggestions pendant la saisie.

À minuit, heure de Paris, Motus publie dans le même salon un nouveau message avec le bouton **Mot du jour**. Le panneau principal reste épinglé. Si le bot était arrêté, il publie uniquement l’annonce du jour en cours à sa reconnexion, si elle manque. Les panneaux déjà publiés bénéficient automatiquement de cette mise à jour.

## Proposer une idée ou signaler un problème

**`/suggestion`** et **`/signalement`** ouvrent un formulaire avec un titre et un message. Motus transmet le formulaire, le nom et l’identifiant Discord de son auteur, ainsi que le serveur et le salon d’origine, à l’équipe. Le joueur reçoit une confirmation privée avec une référence.

Créer un salon textuel privé pour l’équipe, par exemple `#retours-motus`, dans un serveur où Motus est installé. Autoriser le bot à voir le salon, à y envoyer des messages, à intégrer des liens et à lire l’historique des messages. Copier l’identifiant du salon dans `DISCORD_FEEDBACK_CHANNEL_ID` dans le `.env`, puis redémarrer le bot. Ce salon centralise les formulaires de tous les serveurs. Sans identifiant configuré, Motus indique que la réception est indisponible.

Depuis le serveur d’administration, le compte autorisé peut lancer **`/admin suggestions`** ou **`/admin signalements`**. Motus répond en privé, du plus récent au plus ancien, avec des liens vers les messages complets. Le bouton **Plus anciens** permet de continuer à parcourir l’historique du salon.

## Jouer au mot du jour

1. Lancer `/motus` dans un salon. La grille est visible uniquement par la personne qui joue.
2. Cliquer sur **Proposer un mot** et saisir un mot de 5 lettres. Les accents sont ignorés pour la comparaison. Un mot inconnu ne consomme aucun essai. Chaque lettre bien placée apparaît en vert, une lettre présente ailleurs en jaune et une lettre absente ou en trop en gris.
3. Le joueur dispose de 7 essais. Il peut revenir avec `/motus`, même après un redémarrage ou depuis un autre serveur où le bot est installé. Chaque lettre apparaît dans son carré coloré, directement dans le message Discord. Le clavier reste visible sous la grille pendant la partie et affiche le meilleur état de chaque lettre. **Partager la grille** publie les sept lignes dans le salon, avec les lignes inutilisées en sombre et les lettres masquées.

Les solutions et les propositions acceptent les pluriels, les féminins et les verbes à l’infinitif. Les formes uniquement conjuguées, les noms propres, les sigles et les abréviations sont exclus. Un mot comme `PORTE` reste valable grâce à son usage comme nom commun. `ECOLE` et `ÉCOLE` sont équivalents à la saisie. La grille affiche la graphie de la solution après une victoire. Les solutions sont tirées parmi tous les niveaux de difficulté.

Dans les nouvelles parties, `Œ` occupe deux cases (`O` et `E`) et `Æ` occupe deux cases (`A` et `E`), même en mode accents stricts. On peut saisir `CŒUR` ou `COEUR` pour jouer le même mot en cinq lettres. Une grille déjà créée conserve la longueur et le comptage d’origine.

Pour départager deux victoires à nombre d’essais égal, le chrono va du premier essai accepté à la bonne réponse. Ouvrir la grille ou saisir un mot refusé ne déclenche pas le chrono. Une victoire au premier essai prend donc 0 seconde. Les parties ayant déjà un essai avant la mise à jour gardent leur ancien chrono.

Le changement de journée suit minuit à Paris. Au premier accès au quotidien ou à l’entraînement de la journée, Motus réserve le mot commun à tous les serveurs et expire les anciennes parties quotidiennes inachevées. Les anciens formulaires du quotidien sont immédiatement refusés après minuit. Les solutions ne se répètent pas avant épuisement du lexique éligible. La base enregistre les règles du jour et les horodatages en UTC.

Les cases sont des emojis de l’application Discord. Pour une nouvelle application, installer les dépendances avec `python -m pip install -r requirements-dev.txt`, puis lancer `python -m scripts.install_grid_emojis` une fois depuis la racine du dépôt avec le `.env` de cette application. Le script ajoute seulement les emojis manquants. Redémarrer le bot pour charger la liste. Le rendu texte reste disponible si un emoji manque. Les lettres des emojis utilisent Barlow Semi Condensed. [Police](https://github.com/google/fonts/tree/5026800714d07231937d92eb4cceabf06e05d74e/ofl/barlowsemicondensed) · [Licence SIL Open Font License](motus/fonts/OFL.txt)

## Consulter un profil

Lancer `/profil` pour voir ses statistiques ou renseigner l’option **joueur** pour consulter celles d’un autre membre. La réponse est visible uniquement par la personne qui lance la commande. Les boutons **Mot du jour**, **Entraînement** et **Duels** ouvrent leurs statistiques respectives. Le profil quotidien met en avant la série actuelle, le taux de réussite et le nombre de parties terminées, puis montre les victoires en 1 à 7 essais dans un graphique.

Les statistiques portent sur les parties quotidiennes terminées par une victoire ou une défaite. Une journée manquée interrompt la série à minuit, heure de Paris. Une défaite interrompt la série dès le dernier essai. Chaque partie est comptée une seule fois, quel que soit le serveur Discord depuis lequel elle a été jouée.

Les points du profil restent calculés de 7 points au premier essai à 1 point au septième. Le bilan de la semaine affiche les points du classement hebdomadaire.

Dans son propre `/profil`, le bouton **Bilan de la semaine** ouvre une carte privée. Chaque lundi à 8 h, heure de Paris, elle se met à jour pour la semaine écoulée et indique les dates du lundi au dimanche. Elle compare à la semaine précédente les parties jouées, les victoires, le taux de réussite, la moyenne d’essais sur les victoires et les points. Pour recevoir automatiquement le bilan par message privé Discord, activer **Recevoir le bilan en privé** et autoriser les messages privés du bot. L’envoi concerne les semaines avec au moins une partie terminée du Mot du jour ou une proposition au défi.

## Consulter les résultats, le classement et l’historique

**`/classement`** ou **Consulter → Classement** affiche publiquement le classement du Mot du jour, tous serveurs confondus. Les joueurs qui ont trouvé le mot sont classés par nombre d’essais, puis par durée exacte depuis le premier essai accepté. Deux scores identiques partagent le même rang. Les joueurs ayant épuisé leurs essais se partagent la dernière place. À minuit, les joueurs qui ont fait au moins une proposition sans terminer les rejoignent. L’option **jour** de `/classement` permet de consulter une date passée.

Le classement affiche la grille de chaque joueur dans l’ordre des rangs, y compris pour les parties sans victoire. Si Discord impose de répartir les grilles sur plusieurs messages, la suite est publiée automatiquement. Les cases des essais inutilisés restent sombres. Les lettres des propositions sont masquées dans le classement.

Quand des joueurs terminent leur partie, Motus les regroupe dans la prochaine publication du classement du salon. Sur un serveur sans panneau, la première proposition de la journée réserve le salon de publication. À minuit, heure de Paris, Motus publie le classement final de la journée écoulée.

**`/classement_hebdo`** ou **Consulter → Classement hebdomadaire** affiche publiquement la semaine en cours, du lundi au dimanche, heure de Paris. L’option **jour** sélectionne la semaine qui contient cette date. À partir de la semaine du 30 novembre 2026, Motus additionne les points suivants.

| Épreuve | 1ʳᵉ place | 2ᵉ place | 3ᵉ place | Autres gagnants |
| --- | ---: | ---: | ---: | ---: |
| Mot du jour, par jour | 10 | 8 | 6 | 4 |
| Défi du week-end | 15 | 12 | 9 | 6 |

Au Mot du jour et au défi, le nombre d’essais départage les gagnants, puis leur durée de résolution. Des joueurs ex æquo dans une épreuve gagnent les mêmes points, et la place suivante tient compte du nombre de joueurs déjà classés. Par exemple, deux joueurs premiers sont suivis d’une troisième place. Les points restent provisoires jusqu’à la clôture de l’épreuve. Les défaites, les parties expirées et les absences rapportent 0 point. La semaine rapporte jusqu’à 85 points. Des totaux hebdomadaires identiques donnent des ex æquo. Les semaines précédentes restent consultables avec leur barème d’origine.

Chaque lundi à minuit, heure de Paris, Motus publie le classement de la semaine passée dans le salon du panneau ou, à défaut, le dernier salon où il a publié un classement quotidien la semaine passée. Une publication mise en attente est reprise après un redémarrage.

Les annonces finales et les commandes qui consultent une période terminée peuvent afficher des phrases personnalisées pour la première et la dernière place. Les textes du quotidien et de l’hebdomadaire sont associés aux identifiants Discord dans `motus/ranking_phrases.py`. Une place partagée ne reçoit pas de phrase personnalisée. Avec un seul joueur classé, seule la première place est concernée.

- **`/resultats`** réunit les parties terminées de tous les serveurs, de la plus récente à la plus ancienne. Sélectionner une partie affiche sa grille. Pendant la journée, les propositions détaillées sont réservées aux joueurs qui ont eux-mêmes trouvé le mot du jour. Les autres voient les couleurs, le statut et le nombre d’essais. Après minuit à Paris, utiliser l’option **jour** au format `JJ/MM/AAAA` pour consulter une journée passée et ses propositions.
- **`/historique`** affiche cinq parties par page. Le filtre permet de voir tous les modes, le **Mot du jour**, l’**Entraînement** ou le **Duel**. Ouvrir une grille pour passer à la **Partie plus ancienne** ou à la **Partie plus récente** dans le même filtre. **Page d’essais** permet de parcourir les essais d’une même partie par groupes de sept. **Choisir une date** retrouve un ancien Mot du jour. Les parties quotidiennes inachevées d’une journée passée restent consultables. Si le mot du jour reprend une ancienne solution, les lettres et la solution de cette ancienne grille sont temporairement masquées dans l’historique et les résultats.

Les deux commandes répondent en privé. Les boutons **Précédent** et **Suivant** permettent de parcourir les listes longues.

Les boutons **Page d’essais** servent aussi à parcourir la grille d’un entraînement ou d’un duel en cours lorsque la partie dépasse sept essais.

## Jouer au défi du week-end

Chaque samedi à 14 h, heure de Paris, Motus annonce le défi dans le salon du panneau. Lancer `/weekend` ou cliquer sur **Jouer au défi** pour ouvrir sa grille privée. Le mot est commun à tous les serveurs et chaque joueur peut reprendre sa partie jusqu’au lundi à 0 h. Après la clôture, `/weekend` permet de retrouver son résultat. Pendant un autre défi, utiliser l’option **dernier** pour revoir sa dernière partie fermée.

Les rangées de cases d’un mot long se replient selon la largeur disponible dans Discord. Quand les essais sont répartis sur plusieurs pages, les boutons **Page d’essais** permettent de tous les revoir. Motus ouvre la page des derniers essais et conserve le clavier pendant la partie.

La longueur est tirée à partir de trois lettres, parmi celles pour lesquelles le lexique accepte au moins 25 propositions distinctes. Les accents sont ignorés et les graphies équivalentes en jeu comptent pour une seule proposition. Les pluriels, les formes féminines, les noms propres et les verbes conjugués sont autorisés ou écartés indépendamment à chaque tirage. Une règle activée indique que la catégorie est possible. La fréquence du mot dans le corpus détermine la difficulté.

| Longueur | Courant | Intermédiaire | Rare |
| --- | ---: | ---: | ---: |
| 3 à 4 lettres | 4 essais | 5 essais | 6 essais |
| 5 à 7 lettres | 5 essais | 6 essais | 7 essais |
| 8 à 10 lettres | 6 essais | 7 essais | 8 essais |
| 11 lettres et plus | 7 essais | 8 essais | 9 essais |

Le défi classe les gagnants par nombre d’essais, puis par temps de résolution exact. À nombre d’essais égal, les temps manquants sont classés derrière les temps enregistrés. Les joueurs dont le nombre d’essais et le temps sont identiques restent ex æquo. Les défis déjà clôturés avant cette mise à jour gardent leur classement par essais. Les trois premières places rapportent **15, 12 et 9 points**, puis les suivantes **6 points**. Ces points alimentent le classement hebdomadaire de la semaine qui inclut le samedi du défi. La série du Mot du jour se calcule uniquement à partir des parties quotidiennes.

**`/classement_weekend`** affiche publiquement le classement du défi, avec les mini-grilles sans lettres. Chaque victoire indique le temps écoulé du premier essai accepté à la bonne réponse. Les parties ayant déjà un essai avant la mise à jour gardent leur ancien chrono s’il a été enregistré. Le rang dépend du nombre d’essais. L’option **jour** permet de choisir une semaine passée. Motus publie automatiquement le classement dans le salon du panneau quand des joueurs terminent leur partie, puis à la clôture du défi, le lundi à minuit (heure de Paris). Sur un serveur sans panneau, le premier essai valide réserve le salon de publication. Les joueurs qui n’ont pas trouvé partagent la dernière place. Au classement final, il inclut aussi ceux qui ont proposé au moins un mot sans terminer.

## Jouer en entraînement

Lancer `/entrainement` pour jouer en solo ou reprendre une partie en cours après un redémarrage. Pour une nouvelle partie, les réglages par défaut sont 5 lettres, 7 essais et les accents ignorés. Les options permettent de choisir de 4 à 10 lettres, de 1 à 30 essais ou les essais illimités, ainsi que les accents stricts. Les options de conjugaison, de pluriel, de féminin et de nom propre filtrent les solutions. Les noms propres disponibles dépendent des analyses du lexique.

Les difficultés utilisent la fréquence des graphies dans le corpus. **Courants** correspond à au moins 10 occurrences par million, **Intermédiaires** à 1 à 9,999. **Tous niveaux** utilise l’ensemble des mots éligibles aux réglages. En cas de liste vide, changer un réglage pour élargir le choix.

Les mots invalides laissent le nombre d’essais intact. Les boutons d’historique permettent de parcourir une partie longue. **Abandonner** termine la partie et **Rejouer** lance une nouvelle partie avec les mêmes réglages. Le tirage d’entraînement exclut les graphies équivalentes au mot du jour, même en mode accents stricts. Au changement de jour, le tirage quotidien privilégie les mots libres d’entraînement. Si une même solution doit être utilisée faute d’alternative pour le quotidien, la grille d’entraînement est temporairement masquée et reste abandonnable.

Le profil affiche séparément les statistiques d’entraînement et celles des parties à essais illimités. Le taux de réussite et la moyenne d’essais portent sur les parties terminées, abandons compris. Les scores et séries du quotidien se calculent uniquement à partir des parties quotidiennes.

## Jouer en duel

1. Lancer `/duel creer` dans un salon où Motus peut **voir le salon**, **envoyer des messages**, **intégrer des liens** et **lire l’historique des messages**. Dans un fil, Motus doit aussi pouvoir y envoyer des messages. Le créateur est inscrit d’office. Un salon sans activité expire après 15 minutes.
2. Les autres joueurs cliquent sur **Rejoindre**. Le créateur peut modifier les réglages dans le formulaire **Configurer**. Par défaut, le duel dure 5 minutes et accueille jusqu’à 10 joueurs. Les limites sont de 1 à 30 minutes, 2 à 20 joueurs, 4 à 10 lettres et 1 à 30 essais. Saisir `essais=0` pour choisir les essais illimités. Les difficultés et les filtres du lexique suivent les réglages de l’entraînement.
3. Le créateur clique sur **Lancer la partie** à partir de deux joueurs et reçoit sa grille privée dans le salon. La confirmation de chaque joueur inscrit avec **Rejoindre** se transforme en grille dans ce même salon. Chaque grille est visible uniquement par son joueur. Après un redémarrage du bot ou si la réponse d’inscription a expiré, **Ouvrir ma grille** ou `/duel reprendre` avec le numéro du duel donne accès à la même partie. Le mot et le délai sont communs. `/duel abandonner` permet de quitter une partie en cours.
4. Dès que tout le monde a terminé ou que le délai est écoulé, Motus publie un message de fin avec le mot et le classement dans le salon. Les grilles ouvertes sont clôturées et les nouvelles propositions sont refusées. Les joueurs qui ont trouvé passent en tête, classés par nombre d’essais croissant. À nombre d’essais égal, gagne le premier à avoir envoyé la bonne réponse depuis le départ commun. Pour les autres, Motus compare le meilleur essai, d’abord le nombre de lettres vertes, puis le nombre de lettres jaunes. À égalité, un joueur qui a proposé au moins un mot passe devant ceux qui n’ont rien joué, puis le nombre total d’essais départage. `/duel resultats` publie de nouveau le classement dans le salon du duel. **Voir les grilles** ouvre le détail en privé.

Le délai et les propositions survivent au redémarrage. Les boutons du salon restent utilisables après reconnexion. Si le message du salon a été supprimé, le créateur peut le republier avec `/duel salon numero:`. Motus écarte les équivalents sans accents du mot du jour au lancement et protège les grilles si une collision survient au changement de jour.

Après un duel, un participant peut cliquer sur **Revanche** pour ouvrir un salon d’attente dans le même canal. Ce premier clic confirme sa place. Les autres anciens participants cliquent sur **Confirmer ma place** dans le nouveau salon ou sur **Revanche** dans les résultats. Le créateur peut lancer la partie à partir de deux confirmations. Motus reprend les réglages du duel précédent et tire un autre mot.

`/duel partage` enregistre dans ton profil ce que les autres peuvent consulter dans **Voir les grilles** à la fin de tes duels. Choisis **Grille privée**, **Grille complète** ou **Premiers essais masqués** avec le nombre d’essais à cacher depuis le début. Le bouton **Partage de ma grille** apparaît sur ta grille tant que tu n’as jamais enregistré de préférence. Avant ce premier réglage, les nouvelles grilles sont privées et les anciennes conservent leur visibilité. Ensuite, la dernière préférence s’applique à chaque nouvelle consultation de tes grilles, y compris celles de tes anciens duels. Les résultats restent visibles.

Dans `/profil`, la victoire en duel est réservée au premier joueur classé qui a trouvé le mot. Les temps moyen et record portent sur les résolutions réussies, regroupées par réglages. Le profil affiche les quatre configurations réussies les plus récentes.

## Intégrer le moteur de jeu

`motus.game` fournit `Game` et les règles `DAILY_RULES` du quotidien (5 lettres, 7 essais, accents ignorés). Pour les autres modes, `GameRules` permet de choisir la longueur, le traitement des accents et le nombre d’essais. `max_attempts=None` rend les essais illimités.

Le lexique doit utiliser `normalize_word` avec la même valeur de `ignore_accents` que la partie. `Game.play` attend une fonction `is_allowed` qui reçoit cette clé et indique si le mot est accepté comme proposition. La sélection des solutions et ses restrictions grammaticales relèvent du lexique et du service du mode de jeu. Le moteur renvoie le mot saisi en majuscules avec ses accents, ainsi que l’état de chaque case.

Pour reprendre une partie sauvegardée, `Game.restore` reçoit la solution, les règles, les propositions acceptées dans l’ordre et le statut enregistré. Les services de jeu sont chargés de sauvegarder ces données et d’appeler `expire()` lorsque la partie dépasse son délai.

## Générer et utiliser le lexique

Depuis la racine du dépôt, lancer la commande suivante pour télécharger la version épinglée de Lexique, vérifier l’empreinte SHA-256 de son archive et générer `words/lexique.json.gz`.

```bash
python -m scripts.generate_dictionary
```

Avec une copie locale de l’archive officielle, ajouter `--archive chemin/vers/Lexique415.zip`. Le fichier généré est ignoré par Git. Docker génère et embarque sa propre copie lors de la construction de l’image. En jeu, le lexique se charge en mémoire depuis le fichier local. [Provenance et licence des données](words/LICENSE.md)

```python
from motus.game import DAILY_RULES, Game
from motus.lexicon import Lexicon

lexique = Lexicon.load()
solutions = lexique.daily_solutions()
partie = Game(solutions[0], DAILY_RULES)
essai = partie.play("PORTE", is_allowed=lexique.daily_validator())
```

`daily_solutions()` fournit une seule graphie par clé sans accents, pour un tirage uniforme parmi ces clés par le service quotidien. Quand plusieurs graphies éligibles ont la même clé, le moteur lexical retient la plus fréquente dans le corpus, puis la première par ordre lexicographique en cas d’égalité. Tous les niveaux de fréquence sont admis pour le quotidien. Pour l’entraînement et le duel, `solutions(rules, filters)` permet de régler les catégories, les formes fléchies et le niveau de difficulté. Leur validation des propositions reste indépendante de leurs filtres de tirage.

Pour ajouter une graphie ou une analyse, éditer `words/inclusions.tsv`. Les colonnes sont le mot, le lemme, le code grammatical, le genre, le nombre et, si nécessaire, les codes verbaux séparés par une virgule. Pour retirer une graphie des solutions de tous les modes, l’ajouter dans `words/exclusions.txt`. Régénérer le lexique après une modification de ces deux fichiers. `words/exclusions-quotidien.txt` retire une graphie des solutions et des propositions du seul Mot du jour. Ce fichier est lu au démarrage. Ces exclusions s’appliquent aussi aux équivalents sans accents.

Le générateur repère dans `words/emprunts.txt` les emprunts à filtrer dans les solutions et les propositions de tous les modes. Il conserve les lemmes dont les formes totalisent au moins cinq occurrences par million dans Lexique 4.15. `words/emprunts-usuels.txt` conserve aussi des termes connus en France et moins fréquents dans ce corpus, notamment des noms de plats, d’instruments et d’outils. Les formes fléchies suivent le choix de leur lemme. Une graphie reste jouable si elle a un autre lemme admis. Régénérer le lexique après toute modification de ces listes.

La liste des emprunts s’appuie sur les étymologies renseignées dans le Wiktionnaire, complétées par les signalements vérifiés. Les mots hérités du latin populaire et du français ancien restent jouables. Les étymologies absentes ou insuffisamment détaillées nécessitent une vérification manuelle. Pour régénérer la liste des candidats, utiliser `python -m scripts.extract_loanwords --wiktionnaire frwiktionary-20261201-pages-articles.xml.bz2 --archive Lexique415.zip`.

Lexique provient d’un corpus de sous-titres. Sa couverture dépend du corpus et ses étiquettes peuvent contenir des erreurs. Les mots composés avec espaces, traits d’union ou apostrophes sont écartés par les règles de saisie. Les sigles, abréviations et noms propres sont incomplètement identifiés par la source. Les exclusions manuelles complètent le filtrage. Dans les modes configurables, l’option autorisant les noms propres pour le tirage s’applique aux analyses explicitement renseignées avec `NOM:pro`.

### Signaler une solution

**Signaler ce mot** est disponible après une victoire dans les quatre modes. Ouvre ta grille depuis un salon textuel public où Motus peut publier le vote. Retrouve une ancienne victoire dans `/historique` ou, pour le défi, avec `/weekend dernier:Oui`. Le Mot du jour et le Défi du week-end restent secrets jusqu’à la clôture de l’épreuve. Pour un duel, attends la fin de la partie. Un signalement public par mot est accepté pour l’ensemble des serveurs.

Motus publie le vote dans le salon où le mot a été signalé. Tous les membres du serveur peuvent voter pendant **24 h** et modifier leur choix jusqu’à la clôture. `/votes_mots` donne les liens vers les scrutins ouverts du serveur. Motus publie un rappel **2 h** avant la fin et annonce le résultat dans le même salon. La majorité des suffrages exprimés décide. En cas d’égalité avec des suffrages, un nouveau vote de 24 h démarre avec des compteurs à zéro. Un scrutin sans bulletin se termine avec le mot conservé.

Quand le retrait l’emporte, le mot sort des futurs tirages sur tous les serveurs. Les annonces restent dans le salon du vote. Les parties déjà ouvertes et la validation des propositions suivent leurs règles habituelles. Les mots retirés avec l’ancien système restent retirés.

Les votes permettent d’écarter une graphie des futurs tirages. Les signalements étymologiques vérifiés servent aussi à compléter la liste des emprunts à retirer du dictionnaire.

### Proposer un mot

Ouvre **Consulter → Proposer un mot** depuis le panneau Motus, ou lance **`/proposer_mot`** dans un salon textuel public. Dans la fenêtre, indique le mot et sa catégorie, par exemple **Nom commun**, **Nom propre** ou **Verbe à l’infinitif**. La forme de base (par exemple « chat » pour « chats »), le genre et le nombre sont facultatifs. Si cet usage figure déjà dans le dictionnaire, Motus répond en privé. Un autre usage peut faire l’objet d’un vote, par exemple « une niche » quand seule la forme du verbe « nicher » est enregistrée.

Le vote dure **24 h** à compter de sa publication. Motus publie un rappel **2 h** avant la clôture et annonce le résultat dans le même salon. Chaque membre peut modifier son bulletin jusqu’à la fin. L’ajout passe si le nombre de voix pour dépasse le nombre de voix contre. Les mots approuvés sont conservés dans SQLite et deviennent disponibles sur tous les serveurs, selon les règles de chaque mode. Par exemple, un nom propre ajouté reste écarté du Mot du jour.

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
