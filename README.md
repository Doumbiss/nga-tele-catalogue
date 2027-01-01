# Catalogue NGA TELE

Chaînes gratuites de l'application Android TV **NGA TELE**, mises à jour et testées automatiquement toutes les 6 heures.

| Fichier | Rôle |
|---|---|
| `channels.json` | Catalogue lu par l'application |
| `playlist.m3u` | La même liste pour VLC, Kodi, TiviMate, etc. |
| `update_channels.py` | Construit et teste le catalogue |
| `data/verification-mali.csv` | Flux testés depuis le Mali le 28 décembre 2026, avec la page officielle qui les contient |
| `data/etat.json` | Mémoire du robot : numéros des chaînes, échecs, preuves trouvées |
| `.github/workflows/update.yml` | Lance la mise à jour toutes les 6 heures |

## Quelles chaînes sont acceptées ?

Les listes publiques [iptv-org](https://github.com/iptv-org/iptv) et [Free-TV](https://github.com/Free-TV/IPTV) mêlent des flux officiels et des copies.
Une chaîne n'entre donc dans le catalogue que si son flux est rattaché à son diffuseur :

- il est servi depuis le domaine de son site officiel ;
- ou son hébergeur ou son domaine a été vérifié à la main (`REVIEWED` et `OWN_DOMAINS` dans le script) ;
- ou il est servi par un hébergeur réservé aux télévisions publiques locales (`PUBLIC_ACCESS`) ;
- ou son site officiel (une page, son lecteur ou ses scripts) contient l'adresse du flux, ou le nom d'hôte que l'hébergeur a donné à cette seule chaîne.

Quand un dossier sert plusieurs chaînes, c'est l'adresse complète du flux qui doit figurer sur le site.

Sont toujours écartés : les chaînes pour adultes, payantes, fermées, signalées par des ayants droit ou sous sanctions, et les flux à jeton ou à mot de passe.

À chaque passage, le robot cherche une preuve pour 400 autres flux au plus. Le catalogue s'enrichit donc peu à peu.

## Comment les chaînes sont-elles testées ?

Le robot ouvre chaque flux (délai de 5 secondes) puis sa première variante. Il tourne sur les serveurs de GitHub, hors d'Afrique :

- un flux **vérifié au Mali** est retiré après 2 échecs de suite si son adresse a disparu, ou 4 s'il ne répond pas. Un simple refus d'accès ne le retire pas, car il peut viser le robot et non les téléspectateurs ;
- un flux **jamais testé au Mali** doit répondre à chaque passage ;
- un flux qui ne répondait pas au Mali n'est pas publié, ni les autres qualités de la même chaîne rangées dans le même dossier ;
- une page web donnée à la place d'un flux est refusée.

Si moins de la moitié des flux répondent, ou si le catalogue perd d'un coup plus de 30 % de ses chaînes, rien n'est publié et la tâche échoue : l'ancienne version reste en ligne.

## Catégories et numéros

Ordre : Mali & Afrique, Sport, Information, Cinéma & Séries, Musique, Documentaires, Jeunesse, Culture & Religion, Généraliste.
Le numéro d'une chaîne ne change jamais, même si elle disparaît puis revient.

Une chaîne sans logo n'a pas de champ `logo` : l'application affiche alors ses initiales.

## Lancer une mise à jour à la main

Onglet **Actions** > **Mise à jour du catalogue** > **Run workflow**.

Le champ « Recherche complète » reprend tous les flux sans preuve pendant la durée indiquée (60 minutes par exemple).
Les preuves trouvées servent à la mise à jour suivante.

Sur un ordinateur :

```
pip install -r requirements.txt
python update_channels.py
```

## Demander un retrait

Un diffuseur peut demander le retrait de sa chaîne en ouvrant un ticket dans l'onglet **Issues**.
