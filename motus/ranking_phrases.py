"""Phrases de clôture personnalisées par identifiant Discord."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RankingPhrases:
    first: str = ""
    last: str = ""


DAILY_PHRASES: dict[int, RankingPhrases] = {
    1017459963850928230: RankingPhrases(  # Mehdi
        first="On disait que Mehdi avait le melon. Vu le classement, on va appeler ça de la lucidité.",
        last="Mehdi a ouvert le classement pour se regarder en haut. Il a fallu scroller.",
    ),
    356379630640562177: RankingPhrases(  # Julien
        first="Julien a bossé son Motus comme un partiel. Aujourd’hui, le major de promo, c’est lui.",
        last="Julien a bien révisé toutes les lettres. Il reste à les mettre dans le bon ordre.",
    ),
    417034282461036545: RankingPhrases(  # Macéo
        first="Macéo vient de nous rappeler qu’un dictionnaire, ça peut aussi avoir un pseudo Discord.",
        last="Macéo connaît la réponse à tout. Le piège, c’est qu’aujourd’hui on n’avait qu’une question.",
    ),
    298071133876649984: RankingPhrases(  # Thomas
        first="Thomas a tellement de culture qu’il aurait pu nous donner l’étymologie du mot en bonus.",
        last=(
            "Thomas a mis les lettres vertes de côté pour pouvoir les utiliser demain. Aujourd’hui, il est "
            "dernier."
        ),
    ),
    522058015852068865: RankingPhrases(  # Evan
        first="Beau, sympa et premier. Evan, laisse au moins une stat aux autres.",
        last="Evan a joué à Motus comme à CS. Sept tirs, zéro impact.",
    ),
    728346023419969588: RankingPhrases(  # Elisa
        first="Elisa a dit « je suis nulle », puis elle a pris la première place. On s’est tous fait avoir.",
        last="Pour une fois, Elisa a trouvé la chute. Elle est tout en bas du classement.",
    ),
    280801318044565505: RankingPhrases(  # Maxime
        first="Maxime est passé, a posé un classique et a laissé les autres faire la première partie.",
        last="Maxime avait le flow de Slim Shady et le classement de son stagiaire.",
    ),
    1392277725468819489: RankingPhrases(  # Marie
        first=(
            "Marie joue au même Motus que nous. C’est franchement la seule explication qu’il nous reste à "
            "vérifier."
        ),
        last="Le bot a affiché Marie en dernière position. Le bot souhaite présenter ses excuses.",
    ),
    239845123528065025: RankingPhrases(  # Mathis
        first="Mathis a forcé le passage jusque sur la première marche. Personne n’a réussi à le déloger.",
        last="Mathis est arrivé chaud. Les cases grises avaient déjà bouclé le périmètre.",
    ),
}
WEEKLY_PHRASES: dict[int, RankingPhrases] = {
    1017459963850928230: RankingPhrases(  # Mehdi
        first=(
            "Une journée, c’est un coup de chance. Une semaine, c’est la raison pour laquelle Mehdi va être "
            "insupportable jusqu’à lundi prochain."
        ),
        last=(
            "Mehdi avait préparé son discours de champion. Il peut quand même le lire, on est tous descendus "
            "l’écouter."
        ),
    ),
    356379630640562177: RankingPhrases(  # Julien
        first="Toute la semaine, Julien a fait ses gammes. Dimanche soir, c’est nous qui prenons des notes.",
        last="Julien a passé sept jours à travailler son alphabet. La semaine prochaine, on attaque les syllabes.",
    ),
    417034282461036545: RankingPhrases(  # Macéo
        first="Sur sept jours, Macéo nous a rappelé pourquoi on évite de le prendre en face au quiz.",
        last="Macéo savait absolument tout cette semaine, sauf les réponses aux questions posées.",
    ),
    298071133876649984: RankingPhrases(  # Thomas
        first=(
            "Thomas vient de transformer le classement de la semaine en rubrique culture générale. On a tous pris "
            "un abonnement forcé."
        ),
        last=(
            "Thomas a fini dernier et dit qu’il faisait exprès pour prendre de l’élan. Ça fait sept jours qu’il "
            "recule."
        ),
    ),
    522058015852068865: RankingPhrases(  # Evan
        first="Evan a porté la semaine entière. On aimerait voir le même carry sur Mirage, juste une fois.",
        last="Evan avait sept rounds pour se refaire. Il a quand même réussi à finir en éco le dimanche.",
    ),
    728346023419969588: RankingPhrases(  # Elisa
        first=(
            "Elisa a passé la semaine à dire qu’elle était nulle. Bravo pour le titre et pour la plus belle intox "
            "du serveur."
        ),
        last=(
            "Elisa nous avait promis de nous faire rire un jour. Le classement a finalement fait le boulot à sa "
            "place."
        ),
    ),
    280801318044565505: RankingPhrases(  # Maxime
        first=(
            "Maxime a plié la semaine. Même Mehdi a reconnu qu’il avait bon goût en matière de mots. Pour le "
            "Tasty Crousty, il maintient que c’est de la merde."
        ),
        last=(
            "Maxime est dernier. Il dit que le classement manque de sauce. Mehdi lui rappelle que la sauce ne "
            "sauve déjà pas le Tasty Crousty."
        ),
    ),
    1392277725468819489: RankingPhrases(  # Marie
        first="Marie a gagné la semaine. Pour la deuxième place, en revanche, la compétition était très ouverte.",
        last="Sept jours de données donnent Marie dernière. Sept jours de données vont être revérifiés.",
    ),
    239845123528065025: RankingPhrases(  # Mathis
        first=(
            "Mathis a passé la semaine à gagner du terrain. Dimanche, il ne restait plus que son drapeau en haut "
            "du classement."
        ),
        last=(
            "Mathis avait prévu de tenir la ligne jusqu’à dimanche. Dimanche, la ligne était juste au-dessus de "
            "son pseudo."
        ),
    ),
}


def closing_lines(phrases: dict[int, RankingPhrases], first: int | None, last: int | None) -> str:
    lines = []
    if first is not None and (entry := phrases.get(first)) and entry.first:
        lines.append(f"**Première place ·** <@{first}>\n{entry.first}")
    if last is not None and (entry := phrases.get(last)) and entry.last:
        lines.append(f"**Dernière place ·** <@{last}>\n{entry.last}")
    return "\n\n".join(lines)
