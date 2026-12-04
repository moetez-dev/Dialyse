# Guide de la démonstration interactive PFA-Dialyse

## 1. Objet et public

Ce guide décrit le parcours navigateur `/demo/` destiné à une soutenance ou à
une revue technique. Il s'adresse à un utilisateur autorisé disposant d'un
compte local de démonstration.

La démonstration montre le fonctionnement réel de la chaîne :

```text
connexion -> machines -> séance -> surveillance -> télémétrie normale
-> alerte critique -> OCR -> historique -> tableau de bord -> sécurité
```

Elle ne valide pas un dispositif médical et n'utilise aucun patient réel. Toutes
les données du parcours sont marquées comme simulées.

## 2. Prérequis

- La pile Docker du projet est démarrée.
- Le navigateur accède à l'interface web sur `http://localhost:3000`.
- L'API répond sur `http://localhost:8000`.
- Le service IA répond sur `http://localhost:8001`.
- Le broker MQTT et le listener sont démarrés.
- Un compte local avec le rôle `Admin`, `Docteur` ou `Infirmier` existe.
- Le modèle Ollama local est disponible pour le repli OCR, ou Gemini est
  correctement configuré.

Commandes de contrôle non destructives :

```powershell
docker compose ps
docker compose exec api python manage.py check
curl.exe http://127.0.0.1:8001/health
```

Le port MQTT peut être publié sur `11883` dans certains environnements locaux si
le port standard `1883` est déjà occupé. Cette configuration ne change pas le
parcours web.

## 3. Créer le compte local sans publier de mot de passe

Ne jamais écrire un mot de passe dans un document, un ticket, un script, un
écran de démonstration ou l'historique du shell. La commande suivante demande le
mot de passe de façon interactive, sans l'afficher :

```powershell
docker compose exec api python manage.py create_local_account `
  --username demo.admin `
  --role Admin `
  --email demo.admin@example.invalid `
  --ready
```

Saisir le mot de passe deux fois dans l'invite `getpass`. Il doit contenir au
moins 12 caractères. La commande refuse d'écraser un compte existant.

Pour un autre rôle :

```powershell
docker compose exec api python manage.py create_local_account `
  --username demo.nurse --role Infirmier --email demo.nurse@example.invalid --ready
```

La démonstration n'affiche jamais ce mot de passe et ne le stocke pas dans le
dépôt. Le compte local reste sur la base du projet ; il n'est pas un compte de
production.

## 4. Lancer le parcours

1. Ouvrir `http://localhost:3000/`.
2. Cliquer sur **Accéder à la plateforme** pour rejoindre la connexion, ou sur
   **Lancer la démonstration** pour ouvrir directement `/demo/`.
3. Saisir le compte local créé à l'étape précédente.
4. Attendre l'apparition du parcours **« Parcours interactif — 10 étapes »**.

Le bandeau de progression indique l'étape courante et les étapes validées. Une
étape n'est validée que lorsque le backend a réellement répondu.

## 5. Les 10 étapes

### Étape 1 — Connexion

Vérifier :

- le nom d'utilisateur affiché ;
- le rôle réel du compte ;
- le message indiquant que la session Django est réelle.

Aucun bouton de scénario n'est disponible avant l'authentification.

### Étape 2 — Machines

La machine **DEMO-01** doit apparaître avec le statut de démonstration. Le texte
précise que le topic est construit côté serveur. Le navigateur ne fournit jamais
un topic libre.

### Étape 3 — Séance

Vérifier :

- le patient **Patient DÉMONSTRATION** ;
- la mention explicite de données simulées ;
- les seuils réellement configurés sur la séance ;
- le rappel que la démonstration ne modifie pas ces seuils.

### Étape 4 — Surveillance

La dernière mesure, les alertes et la fraîcheur des données sont relues dans la
base. Une absence de mesure est affichée comme une absence, sans valeur
inventée.

### Étape 5 — Télémétrie normale

Cliquer sur **Envoyer une mesure normale**.

Résultat attendu après passage dans MQTT et le listener :

- statut **« Mesure relue en base »** ;
- `Source : DEMO_TELEMETRY_NORMAL` ;
- identifiant de run `demo-telemetry-normal-...` ;
- PA persistée à `120 mmHg` ;
- aucun message d'erreur MQTT.

Le bouton reste désactivé pendant l'attente. Le parcours n'avance pas tout seul :
le résultat reste visible et l'utilisateur clique sur **Étape suivante** après
l'avoir lu.

### Étape 6 — Alerte critique

Cliquer sur **Simuler une alerte critique**.

Résultat attendu :

- statut **« Mesure relue en base »** ;
- `Source : DEMO_TELEMETRY_CRITICAL` ;
- PA persistée à `240 mmHg` ;
- alerte critique calculée par les seuils de la séance, ou alerte critique déjà
  ouverte si le cooldown est actif.

Le cooldown est de 15 minutes par séance et par paramètre. Si une alerte
critique PA est déjà ouverte, l'interface l'affiche et explique explicitement
qu'une nouvelle alerte équivalente n'est pas créée. Aucune alerte n'est
fabriquée pour contourner ce comportement.

### Étape 7 — OCR image

Deux actions sont proposées :

- **Image synthétique `synth_05.jpg`** : image de référence du dépôt ;
- **Uploader un JPEG/PNG local** : le fichier choisi est envoyé au backend.

L'image synthétique de référence contient :

| Paramètre | Valeur de vérité terrain |
|---|---|
| PA | 209,3 |
| PV | 199,8 |
| Qb | 246,4 |
| UF_rate | 1036,3 |

Après publication, le listener appelle le service IA. Le premier appel à froid
peut prendre plusieurs dizaines de secondes ; l'interface attend jusqu'à
120 secondes. Le listener attend le service IA jusqu'à 75 secondes.

Résultat attendu :

- badge **« Extraction OK »** ;
- valeurs affichées identiques à celles relues dans la base ;
- source d'extraction indiquée (Gemini ou Ollama) ;
- lien **« Ouvrir l'image justificative »**.

En cas d'échec IA, l'interface affiche un échec explicite. Aucune valeur n'est
remplacée par la vérité terrain et aucune mesure clinique n'est inventée.

### Étape 8 — Historique

Vérifier la présence des mesures de démonstration, des alertes et des événements
techniques récents. Les lignes doivent rester marquées comme données de
démonstration.

### Étape 9 — Tableau de bord

Vérifier :

- le nombre de mesures de démonstration ;
- le nombre d'alertes de démonstration ;
- la série PA calculée à partir de la base ;
- l'absence de valeur provenant d'un tableau statique.

### Étape 10 — Sécurité et limites

Cliquer sur **Exécuter les sondes d'accès**. Quatre contrôles doivent afficher
`PASS` :

- accès anonyme refusé ;
- accès du rôle courant conforme ;
- aucune fuite de secret ;
- contrôle des limites.

La page rappelle également les limites : n8n non déployé, OCR synthétique,
aucune validation clinique.

## 6. Vérifications après le parcours

Contrôles rapides :

```powershell
curl.exe -s http://127.0.0.1:8001/health
docker compose exec api python manage.py check
```

Pour rejouer le parcours sans navigateur, utiliser les scripts QA documentés
dans `docs/DEMO_TEST_REPORT.md`. Ils créent leurs propres comptes temporaires et
les suppriment à la fin.

## 7. Arrêt et conservation des données

Pour arrêter la pile sans supprimer les données :

```powershell
docker compose stop
```

Ne pas utiliser `docker compose down -v`, ne pas supprimer les volumes et ne
pas réinitialiser la base dans le cadre de la démonstration. Les données
`DEMO-01` restent consultables après redémarrage.

## 8. Dépannage

| Symptôme | Cause probable | Action |
|---|---|---|
| Page `/demo/` reste sur la connexion | Session absente ou expirée | Se reconnecter avec le compte local. |
| Message broker indisponible | Service MQTT arrêté | `docker compose ps`, puis redémarrer le service MQTT. |
| Mesure jamais persistée | Listener arrêté ou topic non consommé | Vérifier les logs `listener`. |
| OCR en échec après une longue attente | Gemini indisponible et Ollama en démarrage à froid | Attendre le repli, vérifier `/health`, relancer une image. |
| Aucune nouvelle alerte critique | Cooldown de 15 minutes actif | Lire l'alerte déjà ouverte ; ne pas modifier les seuils. |
| Webhook critique en échec | n8n non déployé | Ce n'est pas bloquant pour la mesure ; le document des limites le précise. |

## 9. Règles à respecter pendant une démonstration

- Ne pas utiliser de données patient réelles.
- Ne pas montrer ni dicter un mot de passe.
- Ne pas modifier les seuils cliniques pour « faire passer » un scénario.
- Ne pas présenter une valeur OCR comme validée cliniquement.
- Ne pas annoncer un succès avant l'affichage du résultat relu en base.
- Ne pas supprimer les données ou volumes pour nettoyer l'écran.
