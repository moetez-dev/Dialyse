# Audit technique complet — PFA-Dialyse

**Date de l'audit :** 1er décembre 2026  
**Branche :** `main`  
**Dernier commit :** `a0d2aaf` — « Save current working project » — 19 octobre 2026  
**Périmètre :** dépôt complet `C:\Users\Si_Naceur\Downloads\Dialyse-git`  
**Nature :** audit en lecture seule, sans correction de bug et sans modification des fichiers existants.

> Ce rapport décrit uniquement ce qui a été réellement lu, exécuté ou observé.
> Une fonctionnalité n'est pas considérée comme acquise parce qu'un fichier ou
> une fonction porte son nom. Tout élément non exécutable pendant l'audit est
> marqué **Non vérifié**. Aucun mot de passe, jeton ou clé n'est reproduit ici.

---

## 1. Synthèse exécutive

### 1.1 Verdict général

Le projet est un **prototype logiciel avancé et intégré**, avec un backend
Django substantiel, un service OCR FastAPI, un listener MQTT, un tableau de
bord Next.js, une application Flutter et une couche d'alertes déterministes.
Le socle backend est réellement testé : **274 tests exécutés, 274 OK, 27
ignorés**, et `manage.py check` ne signale aucune erreur.

Ce n'est cependant **pas encore un système validé, ni un pilote clinique, ni
un produit déployable en l'état**. Les limites majeures sont les suivantes :

1. **Aucune acquisition caméra réelle n'est implémentée dans le dépôt.** Le
   topic MQTT d'image est consommé, mais aucun code du dépôt ne publie
   d'image JPEG sur `dialysis/machine/{id}/image`. Le client edge « réel » lit
   un fichier `frame.jpg` déjà présent ; il ne pilote pas de caméra.
2. **La précision OCR sur de vraies images de générateur n'est pas mesurée.**
   La seule évaluation disponible porte sur **6 images synthétiques** ; elle
   prouve que la chaîne lit un panneau lisible, pas qu'elle lit un écran réel
   dans les conditions d'un service de dialyse.
3. **Le dépôt n'est pas reproductible depuis Git.** Le commit de référence
   date du 19 octobre 2026, alors que des modules critiques, des migrations,
   des tests et des scripts sont **non suivis**. Un clone propre ne reconstruit
   pas l'état audité.
4. **La convention de signe de la PA est incohérente entre simulation et
   seuils.** Le simulateur edge génère une PA négative alors que les seuils par
   défaut sont positifs ; les simulateurs racine envoient une PA à 220 mmHg.
   Cela produit des alertes non pertinentes ou permanentes.
5. **Les services d'exploitation ne sont pas disponibles dans l'environnement
   d'audit.** Django, FastAPI, Ollama, n8n, Next.js et Docker ne répondent pas.
   Mosquitto est joignable sur le port 1883. Les preuves « live » antérieures
   sont donc citées comme historiques, pas comme re-vérifiées ce jour.
6. **La sécurité de production n'est pas active par défaut.** Le broker de
   développement accepte les connexions anonymes ; le fichier de production
   n'est qu'un modèle non monté ; la clé edge d'exemple reste acceptée en
   développement.

### 1.2 Niveau de progression vérifié

**Estimation : environ 70 % du périmètre logiciel de démonstration, 0 % de
validation clinique sur images réelles.**

Cette estimation n'est pas une métrique officielle. Elle signifie :

- architecture et backend : largement développés ;
- interface web et application mobile : code présent, mais build non exécuté ;
- OCR : chaîne codée et testée, mais précision réelle inconnue ;
- acquisition matérielle : absente ;
- validation clinique, conformité et exploitation production : non réalisées.

Le projet se situe donc au stade **« prototype intégré avancé, pré-pilote »**,
et non au stade **« système prêt pour un service de soins »**.

### 1.3 Ce qui fonctionne réellement

- Django démarre et passe `manage.py check`.
- Les migrations sont appliquées sur la base SQLite auditée.
- La suite backend passe : 274 tests, 27 ignorés.
- Le listener MQTT contient une vraie chaîne image → IA → validation → base →
  alertes, avec déduplication et refus explicite des valeurs inventées.
- Le moteur d'alertes est déterministe, avec seuils par séance, cooldown,
  escalade, cycle de vie et journal d'audit.
- Le tableau de bord web interroge `/api/monitoring/live/` toutes les 10 s.
- Les sept paramètres sont présents de bout en bout : OCR, validation,
  persistance, alertes et affichage.
- La supervision technique, les tendances, l'assistant et la file n8n sont
  codés et couverts par des tests.

### 1.4 Ce qui n'est pas démontré

- La lecture fiable de vrais écrans de générateur de dialyse.
- La capture et la publication d'images depuis un Raspberry Pi réel.
- Le fonctionnement complet de la pile Docker ce jour.
- Le build Next.js de production.
- Le build et les tests Flutter.
- L'exécution réelle d'un workflow n8n.
- L'inférence Gemini réelle (bloquée historiquement par un HTTP 403).
- La conformité clinique, réglementaire et la sécurité de production.

---

## 2. Périmètre, méthode et limites

### 2.1 Inventaire quantitatif

| Élément | Quantité vérifiée |
|---|---:|
| Fichiers suivis par Git | 5 902 |
| Fichiers Python dans `app/api` (hors `.venv`, `node_modules`, `__pycache__`) | 117 |
| Fichiers JS/JSX dans `app/web` (hors dépendances et build) | 22 |
| Fichiers Dart dans `app/mobile` | 133, dont 122 dans `lib/` et 11 tests |
| Modifications suivies non commitées | 47 |
| Fichiers non suivis | 36 |
| Fichiers `.venv` suivis par Git | 5 358 |

### 2.2 Méthode

L'audit a combiné :

1. **lecture statique** des points d'entrée, modèles, vues, services, scripts,
   configuration Docker, settings Django et composants web/mobile ;
2. **exécution non destructive** de contrôles Django, migrations, tests,
   compilation Python et sondes réseau/HTTP ;
3. **comparaison** entre le code, les tests, la documentation existante et les
   artefacts d'évaluation ;
4. **vérification des preuves** : un résultat historique n'est accepté comme
   preuve que s'il est daté, traçable et non contredit par le code actuel.

### 2.3 Limites explicites

| Limite | Conséquence |
|---|---|
| Docker Desktop indisponible | La pile Compose n'a pas été relancée ; l'état runtime des conteneurs est **Non vérifié**. |
| Django, FastAPI et Ollama non joignables | Les tests HTTP live, l'OCR live et les parcours web n'ont pas été rejoués. |
| n8n non déployé | Le workflow réel reste **Non vérifié** ; seuls le code client, la file et les tests avec mocks sont vérifiables. |
| Flutter et Dart non installés | Aucun `flutter analyze`, `flutter test` ou build mobile n'a été exécuté. |
| Build Next.js non exécuté | Le build de production est **Non vérifié**. |
| Aucune image réelle annotée | Aucune précision clinique réelle ne peut être annoncée. |
| Audit en lecture seule | Aucun bug n'a été corrigé ; les recommandations sont dans la feuille de route. |

### 2.4 Ce qui n'a pas été fait

- Aucun fichier source existant n'a été modifié.
- Aucune migration n'a été créée ou annulée.
- Aucune donnée métier n'a été supprimée ou modifiée.
- Aucune tentative de contournement de l'authentification n'a été réalisée.
- Aucun secret n'a été affiché, copié ou journalisé.
- Aucun commit n'a été créé.

---

## 3. Architecture réelle du système

### 3.1 Vue d'ensemble

```text
                         +---------------------------+
                         |  Raspberry Pi / caméra    |
                         |  (matériel supposé)       |
                         +-------------+-------------+
                                       |
                          image ?      |      télémétrie JSON
                                       v
                         +---------------------------+
                         |  Mosquitto MQTT :1883     |
                         |  dialysis/machine/#       |
                         +------+-------------+------+
                                |             |
                    image       |             | JSON
                                v             v
                    +------------------+  +----------------------+
                    | mqtt_listener.py |  | mqtt_listener.py     |
                    | image -> FastAPI |  | telemetry -> Django  |
                    +--------+---------+  +----------+-----------+
                             |                       |
                             v                       |
                    +------------------+             |
                    | FastAPI qwen_api |             |
                    | Gemini -> Ollama |             |
                    +--------+---------+             |
                             | OCR 7 champs            |
                             v                       v
                    +------------------------------------------+
                    | Django API / monitoring                  |
                    | validation -> LiveMeasurement -> alertes |
                    | -> cycle de vie -> n8n (optionnel)       |
                    +------------------+-----------------------+
                                       |
                    +------------------+-------------------+
                    |                                      |
                    v                                      v
          +-------------------+                  +-------------------+
          | Next.js dashboard |                  | Flutter mobile    |
          | polling 10 s      |                  | API Django        |
          +-------------------+                  +-------------------+
```

### 3.2 Composants et technologies

| Composant | Technologie | Point d'entrée | Rôle réel |
|---|---|---|---|
| Interface web | Next.js 16, React 19 | `app/web/` | Dashboard, surveillance, alertes, pages migrées progressivement |
| API métier | Django 5.2.4 | `app/api/django/` | Auth, patients, séances, alertes, monitoring, supervision |
| Service IA | FastAPI + Uvicorn | `app/api/ai/qwen_api.py` | OCR d'écran, Gemini puis Ollama |
| Fournisseur IA | Gemini REST/SDK, Ollama | `app/api/ai/ai_provider.py` | Appels structurés, repli, gestion d'erreurs |
| Acquisition MQTT | `paho-mqtt` | `app/api/mqtt/mqtt_listener.py` | Consommation image et télémétrie |
| Edge | Python | `app/api/mqtt/edge_client.py` | Simulation ou lecture de `frame.jpg` |
| Broker | Eclipse Mosquitto 2 | `docker/mosquitto.conf` | Transport MQTT |
| Base | SQLite | `db.sqlite3` | Persistance principale auditée |
| Automatisation | n8n (externe) | webhook | Notification critique, non déployée |
| Mobile | Flutter/Dart | `app/mobile/` | Client API, alertes, surveillance |
| Orchestration | Docker Compose | `docker-compose.yml` | 6 services prévus |

### 3.3 Flux réel des données

Deux chemins coexistent :

1. **Chemin image MQTT** : un message binaire ou base64 sur
   `dialysis/machine/{machine_id}/image` est validé (taille, signature),
   sauvegardé dans `media/machine_images/`, envoyé au service FastAPI, puis
   validé et persisté.
2. **Chemin télémétrie JSON** : un message sur `dialysis/machine/{machine_id}`
   est interprété comme un objet de mesures, puis validé et persisté sans
   passer par l'OCR.

Le chemin HTTP `/api/push/` reste disponible pour les clients edge, avec la
même logique de validation et de déduplication.

### 3.4 Point critique d'architecture

**Le chemin image n'a pas de producteur dans le dépôt.** Le listener sait
recevoir une image, mais aucun script de capture ne publie sur le topic image.
Le client edge `--real` :

- ne capture pas d'image ;
- ouvre `frame.jpg` ;
- envoie ce fichier au service IA ;
- publie ensuite les **valeurs JSON** sur le topic de télémétrie, pas l'image.

C'est une différence majeure entre « pipeline image codé » et « acquisition
image opérationnelle ».

---

## 4. Audit par domaine

### 4.1 Acquisition d'image

| Question | Réponse vérifiée |
|---|---|
| Existe-t-il un code de capture caméra ? | **Non.** Aucun `VideoCapture`, `picamera`, `imwrite` ou équivalent n'a été trouvé dans le code applicatif. |
| Existe-t-il un producteur d'image MQTT ? | **Non.** Le topic image est uniquement consommé et testé. |
| Le client edge réel capture-t-il ? | **Non.** Il lit `frame.jpg`. |
| Les images sont-elles validées ? | **Oui** : taille maximale et type réel par signature binaire. |
| Les images sont-elles stockées ? | **Oui** : `media/machine_images/`. |
| Le stockage est-il protégé ? | **Partiellement** : le répertoire média est servi par Django/Next en développement ; aucune politique de rétention ou de chiffrement n'est visible. |
| Existe-t-il des images réelles ? | **Oui, quatre JPEG non annotés** dans `data/`, insuffisants pour une évaluation. |

**Conclusion :** l'acquisition est **Non développée** au sens matériel, même si
la réception et le traitement d'une image sont développés.

### 4.2 OpenCV

**OpenCV n'est pas utilisé.**

- Aucun import `cv2` dans le code applicatif.
- Aucune dépendance OpenCV dans les fichiers de requirements.
- `importlib.util.find_spec("cv2")` retourne `False` dans le venv audité.
- Le seul résultat de recherche contenant `cv2` est une chaîne interne d'une
  police Pillow, sans rapport.

L'OCR repose sur un modèle vision (Gemini ou Qwen2.5-VL via Ollama), pas sur un
prétraitement OpenCV. Il n'y a donc ni correction de perspective, ni seuillage,
ni détection de contour, ni calibration de caméra dans le code actuel.

### 4.3 OCR, Gemini, Ollama et Qwen

#### Chaîne implémentée

`app/api/ai/qwen_api.py` expose :

- `POST /analyze` et `POST /analyze/` ;
- `GET /health`.

Le schéma de sortie impose les sept champs :

```json
{
  "qb": "number or null",
  "pa": "number or null",
  "pv": "number or null",
  "ptm": "number or null",
  "uf_volume": "number or null",
  "uf_rate": "number or null",
  "heparin": "number or null"
}
```

Le service renvoie toujours la provenance (`_source`, `_model`, `_latency_ms`)
et un statut d'extraction (`OK`, `PARTIAL`, `NO_DATA`, `FAILED`). En cas
d'échec, les valeurs restent nulles ; le service ne fabrique pas de mesure.

#### Fournisseurs

| Fournisseur | Rôle | État vérifié |
|---|---|---|
| Gemini | Principal, via SDK `google-genai` ou REST | Code présent ; clé non vérifiée ce jour ; preuve historique d'un HTTP 403 |
| Ollama `qwen2.5vl:3b` | Repli vision local | Code présent ; service non joignable ce jour ; preuve historique 6/6 sur images synthétiques |
| Ollama `qwen2.5:3b` | Texte, explication, résumé | Code présent ; service non joignable ce jour |

#### Configuration locale observée

```text
gemini.enabled      = false   (clé non chargée dans le shell d'audit)
gemini.configured   = false
gemini.sdk_available= false
gemini.transport    = rest
ollama.model        = qwen2.5:3b
```

Le venv local ne contient pas `fastapi`, `paho`, `google-genai`, `cv2` ni
`numpy`. Ce n'est pas nécessairement un défaut du code : l'image Docker installe
`requirements-services.txt`. Cela signifie simplement que **le venv local seul
ne permet pas d'exécuter les services compagnons**.

#### Preuve historique disponible

`data/evaluation/live_ollama_report.json` contient une évaluation sur
**6 images synthétiques** :

- 6/6 éléments traités ;
- 0 échec ;
- 100 % d'exactitude et 100 % dans la tolérance pour les 7 champs ;
- latence moyenne 4 282,7 ms, médiane 3 413,5 ms, p95 3 839 ms, max 8 528 ms.

Cette preuve est **valide pour un panneau synthétique lisible**. Elle ne
mesure pas la performance sur un écran réel, avec reflets, angles, flou,
variations de luminosité ou affichages à sept segments.

**Conclusion :** l'OCR est **Partiel** : la chaîne est développée, mais la
qualité réelle n'est pas établie.

### 4.4 Client edge

`app/api/mqtt/edge_client.py` propose :

- un mode simulation ;
- un mode `--real` ;
- MQTT prioritaire, HTTP en repli ;
- un tampon SQLite local `offline_buffer.db` ;
- un heartbeat pour récupérer la machine assignée ;
- la récupération de l'intervalle d'image via `/api/seance/debit/`.

Limites vérifiées :

- le mode `--real` ne capture pas d'image ;
- il lit `frame.jpg` dans le répertoire courant ;
- il envoie l'image au service IA puis publie les **valeurs** sur MQTT ;
- la simulation génère une PA entre **-180 et -60 mmHg**, incompatible avec
  les seuils par défaut `90–180` ;
- l'aide du mode `--real` parle de « real camera + AI », ce que le code ne fait
  pas.

**Conclusion :** simulation **Développé**, mode réel **Partiel**.

### 4.5 MQTT : publication et abonnement

#### Abonnement

`mqtt_listener.py` s'abonne à `dialysis/machine/#` et traite :

- `dialysis/machine/{id}/image` : image binaire ou `image_b64` ;
- `dialysis/machine/{id}` : télémétrie JSON ;
- les payloads binaires sans `machine_id` sont rejetés ;
- les doublons sont filtrés par `message_id` ;
- les images sont limitées en taille et en type ;
- les mesures ne sont persistées que si la validation le permet.

#### Publication

Le dépôt contient :

- `producer.py` et `edge_client.py` qui publient de la **télémétrie JSON** ;
- `mqtt_simulator.py` qui publie de la télémétrie JSON ;
- des tests qui publient une image sur le topic image.

Il n'existe **aucun producteur applicatif d'image JPEG** sur le topic image.
Le topic est donc consommé et testé, mais pas alimenté par le système réel.

#### Sécurité

- `docker/mosquitto.conf` : `allow_anonymous true`.
- Port 1883 exposé sur l'hôte.
- `docker/mosquitto.production.conf.example` : modèle non monté par défaut.
- `mqtt_listener.py` supporte `MQTT_USERNAME`, `MQTT_PASSWORD`, TLS et CA.
- `edge_client.py` utilise une clé edge par défaut `dev-edge-key-change-me`.

**Conclusion :** transport et listener **Développé** ; sécurité de production
**Partiel**.

### 4.6 Django

Le projet Django contient les applications `accounts`, `monitoring`,
`patients`, `seances`, `machines`, `core` et `api`.

Points vérifiés :

- `PFA/settings.py` charge `.env`, configure SQLite, les URLs IA, MQTT,
  validation, alertes, supervision et assistant ;
- `PFA/urls.py` expose les pages historiques et `/api/` ;
- `api/urls.py` expose l'authentification mobile, les patients, machines,
  séances, alertes, dashboard, push edge, monitoring live, supervision et
  agents ;
- `monitoring/urls.py` expose les pages de surveillance, historique et les
  actions acquitter/prendre en charge/résoudre ;
- les migrations `monitoring.0001` à `0011` et `seances.0001` à `0004` sont
  appliquées sur la base auditée.

Le contrôle Django est propre :

```text
System check identified no issues (0 silenced).
```

La base auditée est SQLite (`db.sqlite3`). Un serveur PostgreSQL écoute sur le
port 5432 de l'hôte, mais il n'est pas utilisé par la configuration Django
observée.

**Conclusion :** **Développé** pour le périmètre API et métier.

### 4.7 Tableau de bord web

`app/web/components/live-surveillance.jsx` :

- interroge `/api/monitoring/live/` ;
- rafraîchit toutes les **10 secondes** ;
- affiche les sept paramètres : débit sanguin, taux UF, PA, PV, PTM, volume UF,
  héparine ;
- affiche l'état de validation de la mesure ;
- permet les actions sur les alertes ;
- gère les erreurs de rôle et de flux interrompu.

`next.config.js` redirige `/api`, `/media` et les routes non migrées vers
Django. Le frontend n'utilise pas de WebSocket pour la surveillance : le flux
est un polling.

**Conclusion :** **Développé** ; build de production **Non vérifié**.

### 4.8 Application mobile

- 122 fichiers Dart dans `lib/`.
- 11 fichiers de test.
- Client API centralisé dans `api_endpoints.dart`.
- Routes alignées statiquement avec Django pour les alertes, séances,
  patients, machines, surveillance et profil.
- Tests unitaires/modèles présents dans le dépôt.

Cependant, `flutter` et `dart` ne sont pas installés dans l'environnement
d'audit. Aucun build, aucun test et aucune exécution sur appareil n'ont été
réalisés.

**Conclusion :** code **Partiel** ; validation mobile **Non vérifié**.

### 4.9 Alertes, validation, supervision, tendances et assistant

#### Validation

`monitoring/validation.py` :

- normalise les alias (`Qb`, `Debit_sang`, `PA`, `PV`, `PTM`, `UF_volume`,
  `UF_rate`, `Heparine`) ;
- convertit les nombres, refuse booléens, NaN et infinis ;
- applique des bornes logicielles de plausibilité ;
- détecte une inversion probable PA/PV ;
- produit un statut global et un statut par champ ;
- ne remplace jamais une valeur absente par une valeur par défaut.

Les bornes logicielles ne sont **pas** des limites cliniques. Les seuils
cliniques sont ceux de `Seance`.

#### Alertes

`monitoring/alerte.py` :

- seuils par défaut pour les sept paramètres ;
- surcharge par séance ;
- cooldown de 15 minutes ;
- escalade si aggravation ;
- distinction entre seuil normal et seuil critique ;
- idempotence par mesure et paramètre ;
- alertes miroir dans `seances.Alert` et `monitoring.Alerte` ;
- cycle de vie `NEW → ACK → IN_PROGRESS → RESOLVED` ;
- notification n8n avec file `NotificationOutbox`.

Le modèle génératif ne décide pas : la décision est déterministe. L'IA peut
expliquer ou reformuler, pas déclencher une alerte à la place du code.

#### Supervision et tendances

- `monitoring/supervisor.py` vérifie base, service IA, broker, fraîcheur des
  mesures, erreurs de pipeline, configuration des seuils et tampon offline.
- `monitoring/trends.py` calcule direction, variation, pente, taux horaire,
  R², médiane et points atypiques.
- Les tendances sont des observations, pas des prévisions.
- `monitoring/assistant.py` est déterministe, en lecture seule, avec liste
  blanche d'outils et filtrage par rôle.

**Conclusion :** ces modules sont **Développés** et testés.

---

## 5. Vérification paramètre par paramètre

### 5.1 Tableau de synthèse

Les sept paramètres sont bien présents dans le schéma OCR, la validation, les
modèles, les seuils, les alertes et l'affichage. Leur faiblesse commune est
l'absence de validation sur images réelles.

| Paramètre | Champ canonique | Modèle / unité | Bornes logicielles | Seuils par défaut (normal / critique) | OCR | Validation | Persistance | Alertes | Dashboard | Preuve réelle | Statut |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Qb | `Debit_sang` | `Qb` / mL/min | 0–600 | 150–400 / 100–450 | Oui | Oui | Oui | Oui | Oui | Non | `Partiel` |
| PA | `PA` | `PA` / mmHg | -400–300 | 90–180 / 70–200 | Oui | Oui | Oui | Oui | Oui | Non | `Partiel` |
| PV | `PV` | `PV` / mmHg | -50–400 | 50–250 / 30–280 | Oui | Oui | Oui | Oui | Oui | Non | `Partiel` |
| PTM | `PTM` | `PTM` / mmHg | -150–500 | -50–300 / -80–350 | Oui | Oui | Oui | Oui | Oui | Non | `Partiel` |
| Volume UF | `Volume_UF` | `UF_volume` / mL | 0–10 000 | 0–4 000 / 0–5 000 | Oui | Oui | Oui | Oui | Oui | Non | `Partiel` |
| Taux UF | `Taux_UF` | `UF_rate` / mL/h | 0–3 000 | 0–1 000 / 0–1 200 | Oui | Oui | Oui | Oui | Oui | Non | `Partiel` |
| Héparine | `Heparine` | `Heparin` / UI/h | 0–5 000 | 0–2 000 / 0–2 500 | Oui | Oui | Oui | Oui | Oui | Non | `Partiel` |

### 5.2 Détail par paramètre

#### Qb — débit sanguin

- Alias acceptés : `qb`, `Qb`, `Debit_sang`, `debit_sang`, `blood_flow`.
- Champ de modèle : `Debit_sang`.
- Unité affichée : mL/min.
- Le schéma OCR et le prompt demandent explicitement `qb`.
- Les seuils par défaut sont cohérents avec les bornes logicielles.
- Aucune image réelle annotée ne permet de vérifier la lecture.

#### PA — pression artérielle du circuit

- Alias : `pa`, `PA`, `pression_arterielle`, `arterial_pressure`.
- Unité : mmHg.
- **Incohérence majeure de convention de signe** :
  - le simulateur edge génère `-180..-60` ;
  - `server.py` génère `-200..-50` ;
  - `simulator.py` et `mqtt_simulator.py` envoient `220` ;
  - les seuils par défaut attendent `90–180`, avec critique `70–200`.
- Le code `_check_sign_convention` journalise l'incohérence mais ne corrige pas
  les seuils, ce qui est volontaire : la correction est une décision de
  configuration clinique.
- Conséquence : alertes critiques répétées ou alertes permanentes en simulation.

#### PV — pression veineuse

- Alias : `pv`, `PV`, `pression_veineuse`, `venous_pressure`.
- Unité : mmHg.
- La validation détecte une inversion probable PA/PV lorsque PA > 100 et
  PV < 0 ; les deux champs sont alors marqués `UNCERTAIN`.
- Cette heuristique protège contre une lecture croisée, mais elle ne remplace
  pas une validation clinique.

#### PTM — pression transmembranaire

- Alias : `ptm`, `PTM`, `tmp`, `pression_transmembranaire`.
- Unité : mmHg.
- Les seuils acceptent une plage négative et positive.
- La cohérence de signe et l'interprétation clinique n'ont pas été validées
  sur des images réelles.

#### Volume UF

- Alias : `uf_volume`, `UF_volume`, `Volume_UF`, `volume_uf`, `uf_vol`.
- Unité : mL.
- Le champ OCR est `uf_volume`, le champ Django est `Volume_UF`.
- Le mapping est explicite dans la validation.
- Aucun test sur image réelle.

#### Taux UF

- Alias : `uf_rate`, `UF_rate`, `Taux_UF`, `taux_uf`, `rate_uf`.
- Unité : mL/h.
- Le champ OCR est `uf_rate`, le champ Django est `Taux_UF`.
- Les seuils critiques hauts sont configurables par séance.
- Aucun test sur image réelle.

#### Héparine

- Alias : `heparin`, `Heparin`, `Heparine`, `heparine`.
- Unité : UI/h.
- Le champ OCR est `heparin`, le champ Django est `Heparine`.
- Les seuils critiques hauts sont configurables par séance.
- L'absence d'image réelle annotée empêche toute conclusion sur la lecture.

### 5.3 Ce que la validation paramétrique prouve

Elle prouve que :

- les alias sont normalisés ;
- les valeurs non numériques sont rejetées ;
- les valeurs hors bornes sont rejetées ;
- les champs absents restent nuls ;
- les décisions n'utilisent que les champs marqués `OK` ;
- une mesure invalide ne déclenche pas d'alerte clinique.

Elle ne prouve pas :

- que le modèle lit correctement un écran réel ;
- que les seuils sont cliniquement pertinents ;
- que la convention de signe de la PA est correcte pour chaque générateur ;
- que les unités affichées par la machine correspondent à celles du modèle.

---

## 6. Tableau de statut global

### 6.1 Légende

Quatre statuts sont utilisés, et uniquement ceux-ci :

| Statut | Signification |
|---|---|
| `Développé` | Code présent, intégré, avec tests ou preuve statique suffisante. |
| `Partiel` | Code présent, mais une condition d'exploitation, de validation ou de sécurité manque. |
| `Non développé` | Fonction absente du dépôt ou non implémentée. |
| `Non vérifié` | Élément existant ou possible, mais aucune exécution/preuve disponible pendant l'audit. |

### 6.2 Statut par composant

| Composant / capacité | Statut | Justification synthétique |
|---|---|---|
| Orchestration Docker Compose | `Développé` | Six services décrits, dépendances et healthchecks présents. |
| Exécution de la pile Docker | `Non vérifié` | Daemon Docker indisponible ; stack non relancée. |
| API Django | `Développé` | Routes, vues, modèles, tests et `manage.py check` OK. |
| Base SQLite et migrations | `Développé` | Migrations appliquées, base lisible. |
| Authentification et rôles | `Développé` | Sessions, rôles, clé edge, contrôles d'accès codés et testés. |
| Service FastAPI OCR | `Développé` | `/analyze`, `/health`, validation d'image, schéma 7 champs. |
| Gemini | `Partiel` | Code et repli présents ; accès réel historiquement bloqué en 403. |
| Ollama / Qwen2.5-VL | `Partiel` | Code présent ; service non joignable ce jour ; preuve synthétique historique. |
| OpenCV | `Non développé` | Aucun import, aucune dépendance, aucun prétraitement. |
| Acquisition caméra | `Non développé` | Aucun code de capture. |
| Publication d'image MQTT | `Non développé` | Topic image consommé, jamais produit par le code applicatif. |
| Listener MQTT | `Développé` | Image, télémétrie, déduplication, validation, persistance, alertes. |
| Broker Mosquitto dev | `Développé` | Configuration active, port 1883 joignable. |
| Sécurité MQTT production | `Partiel` | Modèle non monté, anonymat actif en dev, TLS optionnel. |
| Client edge simulation | `Développé` | Génération, MQTT/HTTP, tampon offline. |
| Client edge réel | `Partiel` | Lit `frame.jpg`, ne capture pas, publie du JSON. |
| Validation des mesures | `Développé` | Alias, bornes, statuts par champ, refus des valeurs inventées. |
| Alertes déterministes | `Développé` | Seuils, cooldown, escalade, idempotence, cycle de vie. |
| Explication d'alerte | `Développé` | Règles conservatrices + reformulation optionnelle. |
| n8n | `Partiel` | Client, outbox et tests avec mocks ; workflow réel non déployé. |
| Supervision technique | `Développé` | Contrôles base, IA, MQTT, fraîcheur, erreurs, tampon. |
| Tendances | `Développé` | Calculs, statut données insuffisantes, persistance. |
| Assistant | `Développé` | Déterministe, outils filtrés par rôle, lecture seule. |
| Dashboard Next.js | `Développé` | Composants, polling, alertes, sept paramètres. |
| Build Next.js production | `Non vérifié` | Aucun `next build` exécuté. |
| Application Flutter | `Partiel` | Code et tests présents ; toolchain absente. |
| Tests Flutter | `Non vérifié` | `flutter`/`dart` non installés. |
| Contrat API mobile | `Développé` | Routes statiquement cohérentes avec Django. |
| Tests backend | `Développé` | 274 tests OK, 27 ignorés. |
| Intégration E2E Docker | `Non vérifié` | Stack non exécutée ce jour. |
| OCR sur images réelles | `Non vérifié` | Aucun jeu réel annoté. |
| Validation clinique | `Non développé` | Aucun protocole, aucune validation par soignants. |
| Reproductibilité Git | `Partiel` | Modules et migrations critiques non suivis. |
| Hygiène des secrets | `Partiel` | Secrets ignorés, mais `.venv` et `db.sqlite3` suivis, clé locale présente. |
| Documentation technique | `Partiel` | Documents utiles, mais certains chiffres et états sont datés. |

---

## 7. Preuves d'exécution recueillies

### 7.1 Contrôle Django

```text
System check identified no issues (0 silenced).
```

### 7.2 Migrations

Toutes les migrations affichées sont appliquées, notamment :

```text
[X] monitoring.0008_pipelineevent_systemalert_trendanalysis_and_more
[X] monitoring.0009_alter_systemalert_last_seen
[X] monitoring.0010_notification_outbox
[X] monitoring.0011_alerte_alerte_reading_parameter_uniq
[X] seances.0004_alert_acknowledged_at_alert_escalation_level_and_more
```

### 7.3 Tests backend

Exécution complète :

```text
Ran 274 tests in 183.244s

OK (skipped=27)
Destroying test database for alias 'default'...
EXIT=0
```

Les 27 tests ignorés n'ont pas été analysés individuellement dans cet audit ;
leur cause exacte est **Non vérifiée**.

### 7.4 Compilation Python

Tous les fichiers `.py` de `app/**` et `scripts/**`, hors `.venv`,
`node_modules` et `__pycache__`, compilent.

### 7.5 Environnement Python

```text
Python 3.11.3
Django 5.2.4
fastapi      : absent
paho         : absent
google-genai : absent
cv2          : absent
numpy        : absent
requests     : présent
Pillow       : présent
```

### 7.6 Sondes réseau

| Port | État | Interprétation |
|---:|---|---|
| 1883 | Ouvert | Mosquitto accessible |
| 5432 | Ouvert | PostgreSQL de l'hôte, non utilisé par la configuration Django observée |
| 8000 | Fermé | Django non lancé |
| 8001 | Fermé | FastAPI non lancé |
| 11434 | Fermé | Ollama non lancé |
| 5678 | Fermé | n8n non lancé |
| 3000 | Fermé | Next.js non lancé |
| 27017 | Fermé | MongoDB non lancé |

Les appels HTTP vers `http://127.0.0.1:8001/health`,
`http://127.0.0.1:8000/api/monitoring/live/` et
`http://127.0.0.1:11434/api/tags` retournent tous :

```text
Unable to connect to the remote server
```

### 7.7 Docker

```text
failed to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine
```

Le daemon Docker n'est pas démarré. La pile n'a donc pas été relancée.

### 7.8 Outils frontend/mobile

```text
Node.js : v24.19.0
npm     : 11.17.0
flutter : commande introuvable
dart    : commande introuvable
```

Le build Next.js n'a pas été exécuté pour éviter d'écrire des artefacts dans le
dépôt. Il est **Non vérifié**.

### 7.9 Évaluation OCR synthétique

Source : `data/evaluation/live_ollama_report.json`.

| Métrique | Valeur |
|---|---:|
| Images | 6 |
| Échecs | 0 |
| JSON invalide | 0 % |
| Exactitude par champ | 100 % |
| Tolérance par champ | 100 % |
| Latence moyenne | 4 282,7 ms |
| Latence médiane | 3 413,5 ms |
| p95 | 3 839 ms |
| Maximum | 8 528 ms |

Le fichier `data/evaluation/README.md` précise lui-même que ce jeu est
synthétique et qu'aucune précision clinique réelle ne peut être annoncée.

---

## 8. Problèmes techniques et risques

### 8.1 Problèmes bloquants ou prioritaires

| ID | Sévérité | Problème | Preuve | Impact |
|---|---|---|---|---|
| P0-1 | Critique | État Git non reproductible | 47 fichiers modifiés, 36 non suivis, dont `ai_provider.py`, `supervisor.py`, `trends.py`, `notifications.py`, `observability.py`, `assistant.py`, migrations `0008–0011` et `0004`, tests et scripts | Un clone propre ne contient pas le code audité ; toute reprise ou livraison est fragile |
| P0-2 | Critique | Acquisition caméra absente | Aucun `VideoCapture`, `picamera` ou `imwrite` ; `edge_client --real` lit `frame.jpg` | Le pipeline image n'est pas alimenté par du matériel réel |
| P0-3 | Critique | Publication image MQTT absente | Topic `image` uniquement consommé/testé ; aucun producteur applicatif | Le listener image ne reçoit rien en conditions réelles |
| P0-4 | Critique | OCR réel non validé | 6 images synthétiques seulement ; 4 JPEG réels non annotés | Aucune preuve de lecture fiable sur générateur réel |
| P0-5 | Critique | Secrets et artefacts runtime dans le dépôt | `.venv` suivi (5 358 fichiers), `db.sqlite3` suivi et modifié, `.env.ai` non vide, secrets ignorés mais présents localement | Risque de fuite, de binaire lourd, de base de données personnelle versionnée |
| P1-1 | Élevée | Convention PA incohérente | Simulation edge `-180..-60`, simulateurs racine `220`, seuils `90–180` | Alertes critiques fausses ou permanentes |
| P1-2 | Élevée | MQTT anonyme en développement | `allow_anonymous true`, port 1883 exposé | Toute machine du réseau peut publier des mesures ou des images |
| P1-3 | Élevée | Gemini bloqué | Preuve historique HTTP 403 ; aucune inférence live ce jour | OCR principal indisponible ; dépendance au repli Ollama |
| P1-4 | Élevée | n8n non déployé | Port 5678 fermé, aucun service Compose | Notifications critiques réelles non testées de bout en bout |
| P1-5 | Élevée | Docker/Next/Flutter non exécutés | Daemon, toolchains indisponibles | Le fonctionnement global n'est pas reproductible ce jour |
| P2-1 | Moyenne | Base SQLite suivie et modifiée | `db.sqlite3` suivi, taille 917 504 octets, modifié | Données locales potentiellement versionnées, conflits futurs |
| P2-2 | Moyenne | 27 tests ignorés | `OK (skipped=27)` | Couverture réelle inférieure au total annoncé |
| P2-3 | Moyenne | Documentation partiellement datée | Rapport historique à 272 tests, état live du 21 octobre | Risque de surinterprétation des preuves |
| P2-4 | Moyenne | Images médicales non protégées par politique visible | Stockage dans `media/machine_images/`, pas de rétention/chiffrement | Risque de confidentialité |
| P2-5 | Moyenne | CI non vérifiée | `.github/` non suivi ; aucun pipeline exécuté | Pas de garde-fou automatique |
| P2-6 | Faible | Scripts legacy divergents | `server.py` renvoie des valeurs aléatoires en cas d'échec ; `producer.py` pointe vers des routes anciennes | Confusion et risque d'utilisation accidentelle |

### 8.2 Détail des problèmes majeurs

#### P0-1 — Le dépôt ne contient pas l'état audité

Le commit `a0d2aaf` est le dernier commit. Les modules qui portent une grande
partie des garanties actuelles ne sont pas versionnés :

- `app/api/ai/ai_provider.py` ;
- `monitoring/supervisor.py` ;
- `monitoring/trends.py` ;
- `monitoring/notifications.py` ;
- `monitoring/observability.py` ;
- `monitoring/assistant.py` ;
- `monitoring/migrations/0008` à `0011` ;
- `seances/migrations/0004` ;
- `api/test_security.py` et plusieurs tests ;
- `data/evaluation/` ;
- `scripts/evaluate_ocr.py`, `scripts/make_synthetic_dataset.py`,
  `scripts/qa_e2e_stack.py`, `scripts/qa_live_probe.py` ;
- `docs/` récents ;
- `.github/`.

Sans commit de référence, une réinstallation depuis Git ne reproduit ni le
schéma, ni les tests, ni les preuves.

#### P0-2/P0-3 — Le chemin image est incomplet

Le code de réception est sérieux : validation de taille, de type, stockage,
appel IA, validation, persistance. Mais le système ne possède pas :

- de capture caméra ;
- de génération de `frame.jpg` ;
- de publication JPEG sur `dialysis/machine/{id}/image`.

Le mode `--real` est donc un **mode de lecture de fichier**, pas un mode
d'acquisition.

#### P0-4 — La validation OCR réelle n'existe pas

Le rapport synthétique est reproductible et honnête. Il ne permet pas de dire :

- qu'un écran de générateur réel est lu correctement ;
- que les sept segments sont reconnus ;
- que les reflets ou la perspective sont gérés ;
- que les unités sont correctement interprétées ;
- que la latence est acceptable dans un service.

Les quatre images `data/1.jpeg`, `6.jpeg`, `7.jpeg`, `8.jpeg` ne sont pas
annotées. Aucun taux de précision réelle ne peut être calculé.

#### P1-1 — PA : plusieurs conventions incompatibles

| Source | Plage PA générée/envoyée |
|---|---|
| `edge_client.py` simulation | `-180..-60` |
| `server.py` fallback | `-200..-50` |
| `simulator.py` | `220` |
| `mqtt_simulator.py` | `220` |
| Seuils Django par défaut | normal `90–180`, critique `70–200` |

Le code d'alerte détecte le signe incohérent et journalise un événement
technique, mais ne modifie pas les seuils. C'est prudent cliniquement, mais
cela signifie que **les simulations ne représentent pas le comportement attendu
du système**.

#### P1-2 — MQTT : développement pratique, production non prête

La configuration active est volontairement ouverte :

```text
listener 1883
allow_anonymous true
```

Le modèle de production existe, mais il n'est pas monté. La clé edge par défaut
est acceptée en développement. La production refuse la clé d'exemple et les
secrets faibles, mais l'exploitation réelle reste à configurer.

#### P1-3/P1-4 — Dépendances externes

- Gemini : la clé existe localement, mais l'accès projet a été refusé
  historiquement (HTTP 403). Le code gère correctement l'erreur et bascule sur
  Ollama.
- Ollama : le service n'est pas lancé ce jour. La preuve historique 6/6 reste
  valable pour le jeu synthétique.
- n8n : non déployé. La file d'attente, les tentatives et l'anti-doublon sont
  testés, mais le workflow réel ne l'est pas.

### 8.3 Risques transverses

| Risque | Niveau | Commentaire |
|---|---|---|
| Données patients dans Git | Élevé | `db.sqlite3` est suivi et modifié ; il peut contenir des données de test ou réelles. |
| Secret dans l'historique | Élevé | `.env` et `.env.ai` sont ignorés, mais leur présence locale et d'anciens commits doivent être audités. |
| Absence de validation clinique | Critique | Aucun protocole, aucune validation par néphrologues, aucune analyse de risque. |
| Absence de supervision de production | Élevé | Supervision applicative codée, mais pas de stack d'observabilité, d'alerting infra ni de sauvegarde vérifiée. |
| Dépendance à un fournisseur cloud | Moyen | Gemini est principal ; la politique de confidentialité et le cadre juridique ne sont pas documentés. |
| Images non anonymisées | Élevé | Les écrans peuvent contenir des identifiants patient ; aucune anonymisation automatique n'est visible. |
| Base SQLite en production | Moyen | Adaptée à la démonstration, pas à une exploitation multi-utilisateurs robuste. |

---

## 9. Feuille de route en 8 phases

### Phase 1 — Stabiliser le dépôt et rendre l'état reproductible

**Objectif :** garantir qu'un clone propre reconstruit exactement le code audité.

Livrables :

- branche de référence dédiée ;
- revue des 36 fichiers non suivis ;
- ajout des modules, migrations, tests, scripts et documents nécessaires ;
- retrait du suivi de `.venv` et de `db.sqlite3` ;
- vérification qu'aucun secret n'est versionné ;
- fichier de dépendances verrouillé ;
- procédure de démarrage reproductible.

Critère de sortie : un clone neuf exécute `manage.py check`, les migrations et
les 274 tests sans copier de fichiers à la main.

### Phase 2 — Implémenter l'acquisition réelle et publier les images

**Objectif :** alimenter le pipeline avec une vraie caméra.

Livrables :

- capture caméra Raspberry Pi ou boîtier optique ;
- génération périodique de `frame.jpg` ;
- publication JPEG sur `dialysis/machine/{id}/image` ;
- gestion de la résolution, de la luminosité, du focus et de la perte de flux ;
- tests avec matériel réel ;
- documentation de montage.

Critère de sortie : une image réelle arrive dans `media/machine_images/` et
déclenche une mesure sans intervention manuelle.

### Phase 3 — Constituer une vérité terrain réelle

**Objectif :** mesurer l'OCR sur de vrais écrans.

Livrables :

- jeu d'au moins plusieurs dizaines d'images réelles ;
- annotation indépendante des sept paramètres ;
- protocole d'anonymisation ;
- double lecture ou arbitrage pour les cas ambigus ;
- rapport de précision par champ, par condition et par machine.

Critère de sortie : un rapport reproductible indique la précision réelle, les
cas d'échec et les limites. Aucun chiffre clinique ne doit être annoncé avant.

### Phase 4 — Fiabiliser l'OCR et les règles de décision

**Objectif :** réduire les erreurs et encadrer l'incertitude.

Livrables :

- stratégie Gemini/Ollama documentée ;
- seuils de confiance et abstention ;
- gestion des unités et des conventions de signe ;
- résolution du cas PA ;
- tests de non-régression sur images difficiles ;
- validation que l'IA ne décide jamais seule.

Critère de sortie : aucune valeur inventée, aucune alerte sur champ incertain,
et comportement explicite en cas d'échec du modèle.

### Phase 5 — Sécuriser MQTT, edge et données

**Objectif :** passer d'un environnement de développement à un environnement
maîtrisé.

Livrables :

- broker avec authentification et TLS ;
- rotation des secrets ;
- edge sans clé par défaut ;
- chiffrement ou protection des images ;
- politique de rétention ;
- sauvegarde/restauration testées ;
- séparation des données de test et des données réelles.

Critère de sortie : un client non authentifié ne peut ni publier ni lire, et
les images ne sont accessibles qu'aux rôles autorisés.

### Phase 6 — Finaliser l'intégration web et mobile

**Objectif :** valider les parcours utilisateurs réels.

Livrables :

- build Next.js de production ;
- tests Flutter et build Android/iOS ;
- validation des rôles soignant/technicien/admin ;
- états d'erreur, hors ligne et reconnexion ;
- accessibilité et ergonomie ;
- tests de charge et de latence du polling.

Critère de sortie : les parcours surveillance, alerte et séance sont exécutés
sur les deux clients avec les mêmes règles métier.

### Phase 7 — Validation clinique et conformité

**Objectif :** encadrer l'usage réel.

Livrables :

- protocole d'évaluation clinique ;
- analyse de risque ;
- gestion des données personnelles ;
- documentation réglementaire et traçabilité ;
- validation par l'équipe soignante ;
- procédure d'incident et de retrait.

Critère de sortie : autorisation formelle de tester en milieu clinique, avec
périmètre, responsabilités et critères d'arrêt.

### Phase 8 — Pilote contrôlé et décision go/no-go

**Objectif :** observer le système en conditions réelles sans exposer les
patients.

Livrables :

- déploiement en observation ;
- tableau de bord de disponibilité, latence et qualité ;
- revue des alertes et des faux positifs ;
- journal des incidents ;
- bilan de sécurité ;
- décision go/no-go documentée.

Critère de sortie : décision collégiale fondée sur des mesures, pas sur une
démonstration.

---

## 10. Documentation académique

### 10.1 Structure recommandée du mémoire/rapport PFA

1. **Introduction** : contexte de la dialyse, problème de surveillance,
   objectifs, périmètre, contributions.
2. **État de l'art** : surveillance de séance, pression/débit, OCR d'écrans,
   edge computing, MQTT, modèles vision-langage, limites des LLM en santé.
3. **Analyse des besoins** : besoins fonctionnels, non fonctionnels, rôles,
   contraintes de sécurité et de confidentialité.
4. **Architecture** : schéma global, flux image et télémétrie, composants,
   choix technologiques, justifies.
5. **Implémentation** : Django, FastAPI, MQTT, Next.js, Flutter, validation,
   alertes, supervision.
6. **Sûreté et sécurité** : décision déterministe, séparation IA/décision,
   authentification, TLS, données, journalisation.
7. **Méthodologie d'évaluation** : jeux de données, annotations, métriques,
   protocole, reproductibilité.
8. **Résultats** : tests backend, évaluation synthétique, limites, cas d'échec.
9. **Discussion** : ce qui est prouvé, ce qui reste incertain, biais, risques.
10. **Conclusion et perspectives** : acquisition réelle, validation clinique,
    industrialisation.

### 10.2 Éléments déjà disponibles

- 274 tests backend reproductibles ;
- rapport d'évaluation OCR synthétique ;
- scripts de génération de dataset synthétique ;
- documentation de fiabilité des données et des agents ;
- rapport de vérification historique ;
- architecture Compose et contrats d'API ;
- code des sept paramètres de bout en bout.

### 10.3 Éléments manquants

- jeu d'images réelles annotées ;
- protocole d'annotation ;
- validation par soignants ;
- analyse de risque ;
- mesure de latence bout en bout sur matériel ;
- étude de faux positifs/faux négatifs ;
- preuve de conformité et politique de données ;
- benchmarks reproductibles dans un environnement isolé.

### 10.4 Affirmations à éviter dans les documents académiques

| Affirmation interdite | Raison |
|---|---|
| « L'OCR est précis à 100 % » | Le résultat porte sur 6 images synthétiques. |
| « Le système lit les écrans réels » | Aucune image réelle annotée. |
| « OpenCV est utilisé » | Aucun code OpenCV. |
| « Les alertes sont générées par l'IA » | Les alertes sont déterministes ; l'IA est advisory. |
| « n8n est opérationnel » | Le workflow n'est pas déployé. |
| « Le système est prêt pour la production » | Acquisition, sécurité, validation clinique et exploitation manquent. |
| « 274 tests couvrent tout » | 27 sont ignorés ; la couverture n'a pas été mesurée. |

### 10.5 Tableaux et figures à produire

- schéma d'architecture réelle ;
- diagramme de séquence image → OCR → validation → alerte ;
- diagramme de séquence télémétrie → Django → dashboard ;
- tableau des sept paramètres avec unités et seuils ;
- matrice de tests ;
- tableau des résultats synthétiques ;
- tableau des limites et risques ;
- organigramme de décision go/no-go.

---

## 11. Conclusion

Le projet a un vrai socle logiciel. Le backend n'est pas une maquette : il
contient des modèles, des migrations, des tests, une validation par champ, un
moteur d'alertes déterministe, un cycle de vie d'alerte, une supervision, des
tendances, un assistant, un listener MQTT et un dashboard. Les 274 tests qui
passent constituent une base sérieuse.

Mais le projet ne doit pas être présenté comme un système de surveillance
clinique validé. Les trois preuves qui manquent sont structurantes :

1. **une acquisition réelle** ;
2. **une précision OCR réelle** ;
3. **une validation clinique et une exploitation sécurisée**.

Tant que ces trois preuves ne sont pas fournies, le bon statut est :

> **Prototype intégré avancé, pré-pilote, avec backend testé et pipeline image
> partiellement démontré.**

---

## 12. ÉTAT ACTUEL DU PROJET – POINT DE REPRISE

### 12.1 État vérifié au 1er décembre 2026

| Élément | État |
|---|---|
| Branche | `main` |
| Dernier commit | `a0d2aaf` (19 octobre 2026) |
| Fichiers suivis | 5 902 |
| Modifications non commitées | 47 |
| Fichiers non suivis | 36 |
| Django check | OK |
| Migrations | Appliquées |
| Tests backend | 274 OK, 27 ignorés |
| Base | SQLite `db.sqlite3` |
| Mosquitto | Joignable sur 1883 |
| Django / FastAPI / Ollama / n8n / Next.js | Non joignables |
| Docker | Indisponible |
| Flutter / Dart | Non installés |
| OCR réel | Non mesuré |
| Validation clinique | Non réalisée |

### 12.2 Ce qui est réellement terminé

- Architecture logicielle multi-services.
- API Django et modèles métier.
- Validation des sept paramètres.
- Alertes déterministes et cycle de vie.
- Supervision, tendances, assistant.
- Listener MQTT avec déduplication.
- Dashboard web de surveillance.
- Code mobile et tests sources.
- Suite de tests backend.
- Documentation technique de fiabilité.

### 12.3 Ce qui est partiel

- OCR Gemini/Ollama.
- Client edge réel.
- Sécurité MQTT de production.
- n8n.
- Build Next.js.
- Build et tests Flutter.
- Réception d'image sans producteur.
- Reproductibilité Git.

### 12.4 Ce qui manque

- Capture caméra.
- Publication d'image MQTT.
- Jeu d'images réelles annotées.
- Validation clinique.
- Analyse de risque et conformité.
- Observabilité et sauvegarde de production.
- CI/CD vérifiée.
- Nettoyage des secrets et artefacts runtime.

### 12.5 Les 5 priorités suivantes

1. **Committer l'état réel du projet** sur une branche de référence, en
   versionnant les modules et migrations critiques et en retirant `.venv` et
   `db.sqlite3` du suivi.
2. **Implémenter l'acquisition caméra et la publication JPEG MQTT**, puis
   prouver qu'une image réelle déclenche une mesure.
3. **Constituer un jeu d'images réelles annotées** et mesurer l'OCR par champ.
4. **Corriger la convention PA et les incohérences de simulation** avant toute
   nouvelle démonstration.
5. **Exécuter la pile complète dans un environnement reproductible** : Docker,
   Next.js, Flutter, tests, QA live et E2E.

### 12.6 Première tâche recommandée

**Créer un commit de référence propre et reproductible.**

Concrètement :

- créer une branche dédiée, par exemple `audit/baseline-2026-12-01` ;
- inventorier les 36 fichiers non suivis ;
- ajouter les modules, migrations, tests, scripts et documents nécessaires ;
- retirer `.venv` et `db.sqlite3` du suivi Git ;
- vérifier qu'aucun secret, aucune donnée patient et aucun binaire lourd ne
  sont inclus ;
- exécuter `manage.py check`, les migrations et les 274 tests sur un clone
  propre.

Cette tâche doit précéder toute nouvelle fonctionnalité : sans elle, chaque
progrès reste difficile à reproduire, à relire et à livrer.

### 12.7 Ce qu'il ne faut pas faire maintenant

- Ne pas ajouter de nouvelle fonctionnalité avant d'avoir stabilisé Git.
- Ne pas présenter l'OCR synthétique comme une validation clinique.
- Ne pas démontrer le système avec une PA simulée incohérente.
- Ne pas exposer le broker MQTT anonyme hors du poste de développement.
- Ne pas versionner de base SQLite ou de secret.
- Ne pas modifier les seuils cliniques sans validation soignante.

### 12.8 Fichiers clés à ouvrir en premier pour reprendre

| Fichier | Pourquoi |
|---|---|
| `docker-compose.yml` | Topologie réelle des services |
| `app/api/django/PFA/settings.py` | Configuration IA, MQTT, validation, alertes |
| `app/api/django/monitoring/views.py` | Endpoint live et dashboards |
| `app/api/django/api/views.py` | API mobile, push edge, alertes |
| `app/api/mqtt/mqtt_listener.py` | Cœur du pipeline image/télémétrie |
| `app/api/mqtt/edge_client.py` | Mode simulation et mode réel |
| `app/api/ai/qwen_api.py` | OCR, Gemini, Ollama |
| `app/api/ai/ai_provider.py` | Fournisseur central et repli |
| `app/api/django/monitoring/validation.py` | Validation des sept champs |
| `app/api/django/monitoring/alerte.py` | Seuils, cooldown, escalade |
| `app/api/django/seances/models.py` | Seuils par séance et modèles d'alerte |
| `app/web/components/live-surveillance.jsx` | Dashboard de surveillance |
| `docs/DATA_RELIABILITY_AND_AGENTS.md` | Contrats et limites déjà documentés |
| `data/evaluation/README.md` | Portée exacte de l'évaluation OCR |

---

## 13. Annexes

### 13.1 Commandes de vérification utilisées

```powershell
git status --porcelain=v1
git rev-parse --short HEAD
git ls-files
.\.venv\Scripts\python.exe app\api\django\manage.py check
.\.venv\Scripts\python.exe app\api\django\manage.py showmigrations --plan
.\.venv\Scripts\python.exe -m compileall app scripts
Get-NetTCPConnection -State Listen
Invoke-WebRequest http://127.0.0.1:8001/health
Invoke-WebRequest http://127.0.0.1:8000/api/monitoring/live/
Invoke-WebRequest http://127.0.0.1:11434/api/tags
docker info
flutter --version
dart --version
node --version
npm --version
```

La suite de tests complète a été exécutée avec le runner Django et sa sortie a
été conservée dans un fichier temporaire d'audit ; le résultat final est
`Ran 274 tests in 183.244s`, `OK (skipped=27)`, `EXIT=0`.

### 13.2 Fichiers d'évaluation

| Fichier | Rôle |
|---|---|
| `data/evaluation/README.md` | Format, portée et limites des jeux |
| `data/evaluation/synthetic/dataset.json` | Manifeste synthétique |
| `data/evaluation/synthetic/synth_01.jpg` … `synth_06.jpg` | Images synthétiques |
| `data/evaluation/live_ollama_report.json` | Résultat 6/6 |
| `scripts/make_synthetic_dataset.py` | Générateur de panneaux |
| `scripts/evaluate_ocr.py` | Évaluation par champ |

### 13.3 Documents existants

| Document | Apport | Réserve |
|---|---|---|
| `README.md` | Démarrage, architecture, commandes | Ne remplace pas une validation |
| `docs/DATA_RELIABILITY_AND_AGENTS.md` | Contrats de données, alertes, supervision, limites | Certaines preuves sont historiques |
| `docs/RAPPORT_FINAL_VERIFICATION.md` | Vérification live du 21 octobre 2026 | Chiffres datés (272 tests), état non re-vérifié |
| `data/evaluation/README.md` | Limites explicites du jeu synthétique | Aucun jeu réel |
| `AUDIT_REPORT.yaml` | Audit antérieur | À relire à la lumière de l'état actuel |

### 13.4 Note sur la confidentialité

Aucun secret n'a été reproduit dans ce rapport. Les fichiers `.env` et
`.env.ai` sont ignorés par Git. Leur contenu n'a pas été copié. La présence
d'une clé Gemini non vide a été constatée sans lire sa valeur. Les images de
`media/machine_images/` et les JPEG de `data/` n'ont pas été publiés dans ce
document.

---

**Fin du rapport.**
