# Fiabilité des données, cycle de vie des alertes et supervision

Ce document décrit ce qui a été **réellement implémenté** dans PFA-Dialyse :
les contrats, les points d'entrée, les limites et ce qui reste à faire.
Il ne décrit aucun travail prévu.

---

## 1. Chaîne de responsabilité

```text
Raspberry Pi ──MQTT/HTTP──▶ Acquisition (mqtt_listener.py)
                                 │  message_id, déduplication
                                 ▼
                        Service IA / OCR (app/api/ai/qwen_api.py)
                                 │  valeurs nulles si échec, jamais de valeur inventée
                                 ▼
                        Validation (monitoring/validation.py)
                                 │  statut global + statut par champ + provenance
                                 ▼
                        Persistance (monitoring.LiveMeasurement)
                                 │
                                 ▼
                        Décision (monitoring/alerte.py) ──▶ Alertes ──▶ Notification n8n
                                 │                             │
                                 │                             └──▶ Cycle de vie + piste d'audit
                                 ▼
                        Supervision (monitoring/supervisor.py) ──▶ Alertes techniques
                                 ▼
                        Tendances (monitoring/trends.py) ──▶ Observation de l'historique
```

Aucune étape ne renvoie vers une autre. Le modèle génératif n'intervient
**jamais** dans la décision clinique : les seuils de `Seance` sont évalués
par du code déterministe et testable.

---

## 2. Fiabilité des données (priorité 1)

### 2.1 Ce qui a été corrigé

| Défaut constaté | Correction |
|---|---|
| `mqtt_listener.py` substituait des **valeurs codées en dur** (Qb 260, PA −2, PV 129…) quand le service IA était injoignable, et les enregistrait comme une mesure de patient | Aucune valeur n'est plus fabriquée. L'échec est enregistré explicitement (`extraction_status = FAILED`, `status_validation = EXTRACTION_FAILED`, toutes les valeurs à `NULL`) |
| `qwen_api.py` renvoyait `200` avec des valeurs nulles mais sans signal clair | La réponse porte `extraction_status` (`OK`/`PARTIAL`/`NO_DATA`/`FAILED`), `_model`, `_latency_ms` et `error` |
| `monitoring/ai_service.py` codait en dur l'URL et le modèle Ollama, et renvoyait `risk_level: "LOW"` quand le modèle ne répondait pas | URL, modèle et délai viennent des settings ; un niveau absent ou invalide reste `UNKNOWN` (une absence n'est pas un « faible risque ») |
| La validation était monolithique : un champ aberrant invalidait la mesure entière sans laisser de trace | Statut **par champ** (`OK`/`MISSING`/`INVALID`/`UNCERTAIN`) + statut global + liste des motifs de rejet |
| Les mesures rejections déclenchaient encore des décisions cliniques | `monitoring.alerte` n'évalue que les champs marqués `OK` ; une mesure `INVALID` ou `EXTRACTION_FAILED` n'est pas éligible |
| Les doublons MQTT (QoS 1, reconnexion, reprise du tampon) étaient persistés | `message_id` unique, déduplication avant écriture, sur les deux entrées (MQTT et HTTP) |

### 2.2 Contrat de validation

`monitoring.validation.validate_dialysis_data(data)` retourne :

```python
{
  "validated_data": {qb, pa, pv, ptm, uf_volume, uf_rate, heparin},  # float ou None
  "status": "VALIDATED" | "PARTIEL" | "UNCERTAIN" | "INVALID",
  "errors": ["motif de rejet lisible", ...],
  "field_status": {"qb": "OK", "pa": "MISSING", ...},
  "extraction_status": "OK" | "PARTIAL" | "NO_DATA" | "FAILED",
  "rules_version": "validation-1",
}
```

- Une valeur **absente** reste `None` et le champ est `MISSING`.
- Une valeur **non numérique**, `NaN`, infinie ou booléenne est `INVALID`.
- Une valeur **hors bornes logicielles** est `INVALID` (le motif est journalisé).
- Une **inversion PA/PV** probable met les deux champs en `UNCERTAIN` : le
  module ne devine pas laquelle des deux est correcte.
- Aucune valeur par défaut n'est substituée : `0`, `60` ou `null` ne doivent
  jamais pouvoir passer pour une mesure de patient.

### 2.2 bis Lecture des nombres affichés

Les générateurs européens affichent « 260,5 ». La virgule est donc
interprétée de façon explicite, **de manière identique dans le service IA et
dans la validation** (un test de non-divergence le vérifie) :

- 1 ou 2 chiffres après la virgule → **séparateur décimal** (`529,2` → 529,2) ;
- 3 chiffres ou plus → **séparateur de milliers** (`1,500` → 1500).

Avant cette règle, une expression régulière trop permissive tronquait
`260,5` en `260` : la mesure enregistrée était fausse.

### 2.3 Bornes : ce qu'elles ne sont pas

Les bornes de `settings.DEFAULT_VALIDATION_RULES` (par exemple `qb ∈ [0, 600]`)
sont des **garde-fous logiciels de plausibilité**, pas des limites cliniques.
Elles servent à détecter une mauvaise lecture d'écran ou une mauvaise unité.

Elles sont surchargeables par variable d'environnement :

```bash
VALIDATION_RULES='{"qb": {"min": 0, "max": 600, "unit": "mL/min"}}' python manage.py runserver
```

Les **seuils cliniques** restent ceux de `Seance` (par séance), et ils n'ont
pas été modifiés.

### 2.4 Provenance conservée

`monitoring.LiveMeasurement` porte désormais, en plus des colonnes d'origine :

| Champ | Rôle |
|---|---|
| `message_id` | Identifiant du message d'acquisition (unique) — déduplication |
| `received_at` | Horodatage de réception côté acquisition |
| `extraction_source` | Composant ayant produit les valeurs (`qwen_ollama`, `telemetry`…) |
| `extraction_model` | Modèle effectivement utilisé |
| `extraction_status` | `OK` / `PARTIAL` / `NO_DATA` / `FAILED` |
| `extraction_latency_ms` | Latence d'inférence |
| `field_status` | Statut de validation par champ |
| `validation_errors` | Motifs de rejet (aucune donnée sensible) |
| `rules_version` | Version du jeu de règles appliqué |

Migration additive : `monitoring/0008_…` et `monitoring/0009_…`. Les lignes
existantes restent valides (`message_id` à `NULL`, `field_status` à `{}`).

---

## 3. Cycle de vie des alertes (priorité 2)

### 3.1 États

```text
NEW ──acquitter──▶ ACK ──prendre en charge──▶ IN_PROGRESS ──résoudre──▶ RESOLVED
 │                   │                            │
 └───────────────────┴──────────résoudre─────────┘
```

Les transitions sont centralisées dans `monitoring.alerte.change_alert_status()`
et utilisées **par le Web et par l'API** : les deux interfaces appliquent
exactement les mêmes règles.

- Une alerte `RESOLVED` est terminale : la rouvrir est refusé (409).
- Passer d'un état à un autre sans intermédiaire est refusé si la transition
  n'est pas autorisée.

### 3.2 Piste d'audit

Chaque alerte (`monitoring.Alerte` et `seances.Alert`) conserve :

`status_changed_at`, `status_changed_by`, `status_note`, `acknowledged_at`,
`resolved_at`, `resolved_by`, `escalation_level`, `origin`.

### 3.3 Cooldown et aggravation

Le cooldown de 15 minutes (`ALERT_COOLDOWN_MINUTES`) n'écrase plus une
dégradation. Trois cas sont distingués, dans cet ordre :

1. **La gravité augmente** (avertissement → critique) : nouvelle alerte,
   `escalation_level` incrémenté.
2. **La condition s'inverse** (critique haut → critique bas, même gravité) :
   ce sont **deux conditions différentes**, la seconde n'est pas masquée par
   le cooldown, mais ce n'est pas une aggravation (`escalation_level` à 0).
3. **Même condition** : l'écart au seuil doit avoir crû d'au moins
   `ALERT_WORSENING_MARGIN` (20 %) de la **valeur du seuil**.

Le cooldown est indexé sur le couple *(séance, paramètre, type de seuil)* et
non sur le seul paramètre : sans cette distinction, une pression « très
critique haute »followed d'une pression « très critique basse » était
silencée pendant 15 minutes.

La troisième règle compare des **écarts absolus** et non des écarts relatifs
à eux-mêmes : une dérive de quelques unités (320 → 325 mmHg sur un seuil de
300) ne constitue pas une dégradation et ne doit pas lever une alerte à
chaque mesure.

Dans ces cas, le message mentionne le motif (« aggravation (gravité
supérieure) », « aggravation (écart au seuil en augmentation) »).

### 3.3 bis Cohérence des deux vues d'alerte

Une alerte existe sous deux formes : `seances.Alert` (vue séance) et
`monitoring.Alerte` (vue mesure). Résoudre l'une **propagate** désormais
systématiquement à l'autre, dans les deux sens. Sans cette symétrie, une
alerte résolue depuis la vue séance continuait de bloquer le cooldown et
restait visible comme active dans l'historique des alertes.

### 3.4 Idempotence

Une même mesure ne produit pas deux alertes miroir pour un même paramètre, et
un message d'acquisition rejoué n'est pas persisté deux fois.

---

## 4. Tendances (priorité : responsabilité 4)

`monitoring.trends` calcule, sur l'historique d'une séance :

- la direction (`rising` / `falling` / `stable`) ;
- la variation observée (début → fin) et l'ajustement linéaire sur la fenêtre ;
- le taux horaire, le coefficient `R²`, la médiane, le nombre de mesures
  atypiques (écart à la médiane) ;
- le nombre d'échantillons, la fenêtre et la version de l'algorithme.

**Limites explicites :**

- c'est une **observation** de l'historique, pas une prévision ; le texte le
  dit explicitement ;
- sans historique suffisant, le statut est `INSUFFICIENT_DATA` et **aucune**
  tendance n'est calculée ;
- les mesures `INVALID` ou `EXTRACTION_FAILED` sont exclues de l'échantillon ;
- une fenêtre courte (< 5 min) est signalée : le taux horaire est alors une
  extrapolation.

Points d'entrée :

```bash
GET /api/sessions/<uuid>/trends/?window=180&min_samples=3&save=1
python manage.py analyse_tendance <session_id> --fenetre 240 --enregistrer
```

---

## 5. Supervision (responsabilité 5)

`monitoring.supervisor` exécute des **contrôles techniques**, distincts des
alertes cliniques :

| Composant | Contrôle |
|---|---|
| `database` | Requête de contrôle |
| `ai_service` | HTTP sur `AI_SERVICE_HEALTH_URL` |
| `mqtt_broker` | Connexion TCP sur `MQTT_BROKER:MQTT_PORT` |
| `measurement_freshness` | Ancienneté de la dernière mesure de chaque séance active |
| `pipeline_errors` | Événements techniques `ERROR` des 60 dernières minutes |
| `threshold_configuration` | Incohérences de configuration des seuils |
| `offline_buffer` | Messages en attente dans le tampon hors ligne de l'edge |

Les contrôles en échec alimentent `monitoring.SystemAlert` (une ligne par
composant et par code, avec compteur d'occurrences), distincts de
`monitoring.Alerte`. Ils sont remis à l'état `RESOLVED` quand le contrôle
repasse.

```bash
GET  /api/supervisor/health/          # rapport complet
GET  /api/system-alerts/              # alertes techniques persistées
POST /api/system-alerts/<id>/ack/     # acquittement (administrateur)
python manage.py monitor_health --json
```

Le superviseur ne tourne pas en boucle : il est appelé à la demande ou par
une planification externe (cron). Il n'y a ni nouveau service ni LLM
permanent.

---

## 6. Assistant opérationnel (responsabilité 6)

`monitoring.assistant` répond à partir de la base, via une **liste blanche
d'outils** :

| Outil | Périmètre |
|---|---|
| `system_health` | administration, technicien |
| `alerts_summary` | administration, docteur, infirmier |
| `sessions_overview` | administration, docteur, infirmier |
| `machine_status` | administration, docteur, infirmier, technicien |
| `measurement_quality` | administration, docteur, infirmier |

- L'intention de la question est détectée **sur l'ensemble des outils** ; si
  elle correspond à un outil interdit à l'utilisateur, la question est
  **refusée explicitement** plutôt que répondue par un autre outil.
- L'assistant est **en lecture seule** : aucun outil d'écriture, donc aucune
  action irréversible et aucune confirmation n'est requise dans cette version.
- `POST /api/agent/superadmin/` est **réservé à l'administrateur**.
- La reformulation par modèle local existe mais est **désactivée par défaut**
  (`ASSISTANT_USE_LLM=False`) : la réponse déterministe reste la référence.

L'ancien point d'entrée renvoyait un écho fixe
(« le système fonctionne normalement »), sans regarder la base. Ce n'est plus
le cas : la réponse est calculée à partir des données réelles.

---

## 7. Observabilité (priorité 3)

`monitoring.PipelineEvent` trace les étapes du pipeline avec :

`event_type` (`ACQUISITION`, `AI`, `VALIDATION`, `PERSISTENCE`, `DECISION`,
`NOTIFICATION`, `SUPERVISION`), `component`, `severity`, `message`,
`correlation_id`, `duration_ms`, `details`.

L'identifiant de corrélation traverse toute la chaîne : le `message_id`
d'acquisition est repris jusqu'à la décision et l'alerte.

Aucune image, aucun secret et aucune donnée nominative n'est journalisé.

---

## 8. Évaluation IA reproductible (priorité 4)

```bash
# Jeu de données synthétique (généré, ground truth connu par construction)
python scripts/make_synthetic_dataset.py --out data/evaluation/synthetic --count 6

# Évaluation
python scripts/evaluate_ocr.py --dataset data/evaluation/synthetic/dataset.json
python scripts/evaluate_ocr.py --dataset data/evaluation/synthetic/dataset.json --json report.json

# Validation du harnais lui-même (aucune mesure de modèle)
python scripts/evaluate_ocr.py --dataset data/evaluation/synthetic/dataset.json --stub perfect
```

Le harnais compare plusieurs modèles sur les mêmes exemples et rapporte, par
champ et par modèle : exact-match, taux dans la tolérance, MAE, taux de champ
manquant, taux de champ invalide, taux de JSON invalide, latence (moyenne,
médiane, p95, max) et taux d'échec.

**Le jeu fourni est synthétique** : les images sont dessinées par le
générateur, le ground truth est connu par construction. Il mesure la capacité
à lire un panneau lisible, **pas** la performance sur de vraies images de
générateur. Les écrans réels présents dans `data/` ne sont **pas** étiquetés :
les inventer reviendrait à fabriquer une référence, et aucun taux de
précision ne peut donc être annoncé sur eux tant qu'un annotateur n'a pas
fourni les valeurs.

---

## 9. Sécurité

- `monitoring.views` : `live_alerts`, `live_data`, `real_monitoring` et
  `push_measurement` exigent désormais une session authentifiée et un rôle
  autorisé.
- `app_login_required` ne lève plus d'`AttributeError` sur une requête sans
  session : l'absence de session est traitée comme une absence
  d'authentification.
- L'assistant est réservé à l'administrateur et n'expose que des outils en
  lecture.
- La clé d'edge reste refusée en production si elle vaut encore la valeur
  d'exemple.
- Les traces ne contiennent ni identifiants, ni image, ni secret.

### 9.1 Risque résiduel : CSRF sur l'API

Les points d'entrée de l'API sont `@csrf_exempt` : ils s'appuient sur la
session Django, y compris pour le client Flutter Web, qui n'envoie pas de
jeton CSRF. La protection repose alors sur l'attribut `SameSite` du cookie
de session :

- `DJANGO_CROSS_SITE_COOKIES=False` (défaut de développement) → `SameSite=Lax`
  → le cookie n'est **pas** envoyé lors d'un POST intersite : la protection
  CSRF est effective ;
- `DJANGO_CROSS_SITE_COOKIES=True` (déploiement HTTPS) → `SameSite=None` →
  le cookie **est** envoyé intersite : l'absence de jeton CSRF devient un
  risque exploitable.

**Action requise en production** : Behind un proxy, le SameSite doit être
géré par le proxy, ou les points d'entrée de l'API doivent vérifier
l'origine de la requête. Les sessions Web et Flutter ne doivent pas être
exposées simultanément sur un déploiement intersite sans cette protection.

### 9.2 Outillage de recette

```bash
# Sonde HTTP vivante (droits, en-têtes, cycle de vie) sur la pile Docker
docker compose exec -T api python /workspace/scripts/qa_live_probe.py

# Scénarios de bout en bout (MQTT -> IA -> base -> alertes -> API)
docker compose exec -T api python /workspace/scripts/qa_e2e_stack.py

# Scripts d'intégration sur une COPIE isolée de la base
python scripts/run_isolated.py test_e2e_pipeline.py
```

---

## 10. Limites connues

1. **Convention de signe de la PA.** Les écrans réels du projet (par exemple
   `data/1.jpeg`) affichent une pression artérielle **négative** (`PA: -209`),
   alors que les seuils de séance supposent une convention positive
   (`arterial_pressure_min = 90`). Toute mesure issue de ce type de
   générateur déclenche donc une alerte critique permanente.

   Les seuils **n'ont pas été modifiés** : c'est une décision clinique. Le
   moteur d'alertes détecte l'incohérence et la publie comme événement
   technique (`component = alerte.config`), visible dans
   `/api/supervisor/health/`. **La correction des seuils ou l'introduction
   d'une convention de signe explicite demande une validation clinique.**

2. **n8n n'est pas déployé.** Le webhook est implémenté et les échecs sont
   tracés, mais aucun workflow n8n n'est configuré dans le dépôt : rien ne
   permet d'affirmer une intégration n8n fonctionnelle.

3. **Ollama n'est pas disponible sur la machine de développement.** Le service
   IA répond `degraded`, `model_available: false`, et l'extracteur renvoie
   `extraction_status: FAILED`. C'est le comportement attendu : aucune mesure
   n'est fabriquée.

4. **Application mobile non compilée** : Flutter n'est pas installé dans
   l'environnement de vérification, les modifications Dart n'ont donc pas pu
   être compilées.

5. **Pas de jeu d'images réelles étiquetées** : aucune conclusion de précision
   OCR n'est possible à ce jour.

---

## Fournisseur IA : Gemini principal, Ollama en repli

La couche centralisée `app/api/ai/ai_provider.py` est partagée par tous les
agents. Elle ne prend **aucune décision clinique** : les seuils restent
évalués par le code déterministe de `monitoring/alerte.py`.

| Élément | Rôle |
| --- | --- |
| Gemini (`models.generateContent`) | Fournisseur principal : OCR (agent 1), analyse (agent 4), explication d'alerte (agent 4), résumé de séance (agent 5), reformulation (agent 6) |
| SDK `google-genai` | Chemin d'appel préféré s'il est importable (`GEMINI_USE_SDK=1`) |
| REST direct (`requests`) | Chemin utilisé si le SDK est absent ou `GEMINI_USE_SDK=0` |
| Ollama | Repli **local** facultatif ; le repli est toujours explicite dans le résultat (`fallback`) |

Règles appliquées :

- **Aucune valeur par défaut rassurante.** Une réponse vide, illisible ou
  bloquée par les filtres de sécurité produit un échec explicite
  (`ok=false` + `error_code` stable), jamais un objet vide présenté comme un
  succès.
- **Appels bornés.** `GEMINI_MAX_ATTEMPTS` essais maximum, backoff court,
  réessai uniquement sur `429`/`5xx`/erreur réseau. `401/403/404/400` ne sont
  pas réessayés.
- **Aucun secret journalisé.** Seuls modèle, statut, code HTTP et latence
  sont tracés ; jamais la clé, ni le prompt, ni l'image.
- **Confidentialité.** Activer Gemini transmet des mesures et images d'écran
  (anonymes) à un fournisseur externe. La clé vient de `.env` (non
  versionné) ; `GEMINI_ENABLED=0` coupe tout envoi sortant.

### Endpoint d'explication d'alerte (agent 4)

`GET /api/alerts/<id>/explain/` appelle le fournisseur IA **à la demande** :

- le tableau de bord ne déclenche jamais d'appel IA de lui-même (pas d'appel
  dans la liste des alertes) ;
- la réponse contient toujours `ai_guidance` (déterministe, sans IA) **et**
  `ai_explanation` (IA). En cas d'échec de tous les fournisseurs,
  `ai_explanation.ok = false` et la guidance déterministe reste la référence ;
- l'endpoint est protégé par authentification, comme les autres endpoints
  d'alertes.

### Statut de vérification

- Tests unitaires de `ai_provider` (timeouts, 401/404/400/429/5xx, JSON
  invalide, blocage de sécurité, repli Ollama explicite, absence de secret
  dans `status_report`) : **TESTÉ EN SIMULATION** (HTTP simulé, aucun réseau).
- Endpoint d'explication (auth requise, 404, guidance déterministe de repli,
  succès IA simulé) : **TESTÉ EN SIMULATION**.
- Appel réel à Gemini : **BLOQUÉ** tant qu'aucune `GEMINI_API_KEY` n'est
  fournie dans `.env`.
