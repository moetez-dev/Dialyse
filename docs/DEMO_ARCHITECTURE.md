# Architecture de la démonstration interactive PFA-Dialyse

## 1. Objet

La démonstration interactive est un parcours web en 10 étapes qui utilise la
pile réelle du projet : Django, PostgreSQL/SQLite selon l'environnement, broker
MQTT, listener MQTT, service IA et Next.js. Aucun résultat n'est fabriqué dans
le navigateur : chaque action part vers le backend, puis l'interface relit la
base et les événements du pipeline.

Le parcours est accessible sur `/demo/`. Il ne crée ni ne modifie de seuil
clinique. Il isole ses données dans un environnement explicite `DEMO-01`.

## 2. Vue d'ensemble

```text
Navigateur
  |
  |  session Django + rôle clinique
  v
Next.js /demo/  ──proxy HTTP──>  Django /api/demo/*
                                  |
                                  | scénario normal / critique
                                  | image JPEG ou image synthétique
                                  v
                         Broker MQTT (topic fixe serveur)
                         dialysis/machine/DEMO-01
                                  |
                                  v
                         Listener MQTT
                         ├─ télémétrie : validation + persistance
                         └─ image      : stockage + service IA
                                          |
                                          v
                                  Gemini (principal)
                                          |
                                          └─ repli Ollama local
                                  |
                                  v
                         Validation déterministe
                                  |
                                  v
                         Base : mesures, alertes,
                         événements de pipeline
                                  |
                                  v
Next.js relit /api/demo/runs/<id>/ et /api/demo/overview/
```

Le navigateur ne publie jamais directement sur MQTT. Il ne choisit pas le
topic et ne fournit pas de valeur de mesure pour les scénarios fixes.

## 3. Composants et responsabilités

| Composant | Responsabilité dans la démo |
|---|---|
| `app/web/app/demo/page.jsx` | Point d'entrée de la route `/demo/`. |
| `app/web/components/demo-experience.jsx` | Parcours guidé, états de chargement, résultats, erreurs, historique et sondes de sécurité. |
| `app/web/components/login-form.jsx` | Connexion embarquée, IDs DOM uniques, callback de succès. |
| `app/api/django/api/demo_views.py` | Endpoints de démonstration, environnement idempotent, publication MQTT serveur, lecture des runs. |
| `app/api/django/api/urls.py` | Routes `/api/demo/...`. |
| `app/api/mqtt/mqtt_listener.py` | Consommation MQTT, stockage d'image, appel IA, validation et persistance. |
| `app/api/ai/qwen_api.py` | OCR Gemini puis repli Ollama ; aucune valeur inventée en cas d'échec. |
| `app/api/django/monitoring/alerte.py` | Seuils déterministes, création d'alertes, cooldown et escalade. |
| Broker Mosquitto | Transport entre l'API et le listener. |
| n8n | Non déployé dans cette démonstration ; le webhook critique peut échouer sans bloquer la mesure. |

## 4. Environnement de démonstration isolé

`_ensure_demo_environment()` est idempotent. Il crée ou réutilise :

- machine `DEMO-01`, fabricant `PFA-Dialyse`, salle de démonstration ;
- patient `Patient DÉMONSTRATION`, adresse explicite « données simulées » ;
- séance active marquée par le libellé de démonstration.

Les mesures sont identifiables par :

- leur `message_id` préfixé `demo-telemetry-*` ou `demo-image-*` ;
- leur `source` préfixée `DEMO_` ;
- leur rattachement à la séance de `DEMO-01`.

L'environnement ne réutilise pas une séance clinique et ne modifie pas les
seuils de la séance. La préparation est sans effet si les objets existent déjà.

## 5. Contrats HTTP

Tous les endpoints exigent une session authentifiée et l'un des rôles
`Admin`, `Docteur` ou `Infirmier`. Un technicien est refusé en `403`.

| Méthode | Route | Rôle |
|---|---|---|
| `GET` | `/api/demo/environment/` | Lire l'environnement démo. |
| `POST` | `/api/demo/environment/` | Créer l'environnement de façon idempotente. |
| `GET` | `/api/demo/overview/` | Lire séance, mesures, alertes, dashboard et événements. |
| `POST` | `/api/demo/telemetry/` | Publier un scénario `normal` ou `critical`. |
| `POST` | `/api/demo/image/` | Publier une image JPEG/PNG ou l'image synthétique autorisée. |
| `GET` | `/api/demo/image/synthetic/` | Servir l'image `synth_05.jpg`. |
| `GET` | `/api/demo/runs/<run_id>/` | Suivre un scénario et relire sa mesure. |
| `GET` | `/api/demo/history/` | Lire l'historique de démonstration. |

### Payload de télémétrie

```json
{ "scenario": "normal" }
```

Le backend refuse toute valeur de mesure, tout `machine_id` autre que
`DEMO-01` et tout champ supplémentaire. Le topic est construit côté serveur à
partir de la machine validée : `dialysis/machine/DEMO-01`.

### Payload d'image

Deux entrées sont acceptées :

- multipart avec un fichier JPEG ou PNG ;
- JSON `{"source": "synthetic"}` pour l'image `data/evaluation/synthetic/synth_05.jpg`.

L'image est limitée en taille, vérifiée par signature binaire, encodée en
base64 et publiée dans un message JSON avec un `message_id` unique. Le listener
enregistre l'image comme justificatif, puis appelle le service IA.

## 6. Scénarios fixes

| Scénario | Source | Valeurs |
|---|---|---|
| Normal | `DEMO_TELEMETRY_NORMAL` | PA 120, paramètres compatibles avec une séance stable. |
| Critique | `DEMO_TELEMETRY_CRITICAL` | PA 240, destinée à déclencher la règle déterministe. |

Ces valeurs sont des entrées de démonstration, pas des seuils cliniques. Elles
sont persistées par le pipeline réel puis relues depuis la base. L'interface
n'affiche pas une valeur parce qu'elle l'a envoyée : elle attend le run et lit
la mesure persistée.

## 7. Pipeline OCR

```text
image
  -> validation de signature et de taille
  -> stockage justificatif
  -> service IA
       -> Gemini si disponible
       -> repli Ollama local si Gemini est indisponible
  -> extraction JSON
  -> validation des champs et des bornes physiologiques
  -> mesure persistée avec extraction_status et extraction_source
  -> alertes calculées par les règles existantes
```

En cas d'échec d'extraction, aucune valeur n'est produite. La mesure de
traçabilité est conservée avec un statut d'échec explicite et aucune valeur
clinique. Le listener attend le service IA jusqu'à 75 secondes
(`AI_SERVICE_TIMEOUT_SECONDS`), tandis que le service IA attend Ollama jusqu'à
60 secondes (`OLLAMA_TIMEOUT_SECONDS`). Ce délai absorbe un démarrage à froid
du modèle local sans inventer de résultat.

L'interface attend ensuite le run, vérifie le statut `completed` et affiche les
valeurs lues dans la base. L'image justificative reste accessible.

## 8. Alertes et cooldown

Les alertes sont calculées par `monitoring/alerte.py` avec les seuils de la
séance, sans intervention de l'IA. Le cooldown par séance et par paramètre est
de 15 minutes. Pendant ce cooldown :

- une nouvelle alerte équivalente n'est pas dupliquée ;
- une aggravation de gravité peut créer une escalade ;
- l'interface affiche l'alerte critique déjà ouverte plutôt que de faire croire
  qu'aucune alerte n'existe.

Le webhook n8n est appelé lorsqu'il est configuré. Son absence produit un
avertissement dans le pipeline mais ne bloque pas la mesure ni l'alerte.

## 9. Traçabilité

Chaque scénario crée un identifiant de run unique. Le backend enregistre des
événements de pipeline (publication, réception, extraction, validation,
persistance, alertes). `GET /api/demo/runs/<run_id>/` renvoie :

- `status` : `pending`, `processing`, `completed` ou `failed` ;
- les événements disponibles ;
- la mesure relue et ses alertes lorsqu'elle existe.

Les mesures sont dédupliquées par `message_id` unique. Un doublon MQTT ne crée
pas une seconde mesure.

## 10. Sécurité et frontières de confiance

- Authentification par session Django réelle ; aucune connexion simulée.
- Contrôle de rôle serveur sur chaque endpoint.
- Aucun mot de passe, token ou clé n'est exposé par l'interface ou les
  réponses.
- Le client ne fournit ni topic, ni mesure, ni identifiant de machine
  arbitraire.
- Les noms de fichiers et types d'image sont contrôlés.
- Les sondes de sécurité de l'étape 10 vérifient notamment le refus anonyme,
  l'accès technicien et l'absence de fuite de secret.
- Les données restent des données de démonstration explicitement marquées.

## 11. Ce que cette architecture ne prouve pas

La démonstration prouve le fonctionnement logiciel du parcours et du pipeline
sur des données synthétiques. Elle ne constitue pas une validation clinique,
ne remplace pas un essai sur dispositif réel et ne démontre pas la sécurité
d'un déploiement hospitalier complet. Voir `docs/DEMO_LIMITATIONS.md`.
