# Rapport final — PFA-Dialyse : intégration IA + vérification des six agents

Date : 2026-10-21 · Branche : `main` · Aucun commit créé (modifications locales préservées)

Ce rapport distingue explicitement ce qui est **prouvé en live**, **testé en
simulation (mock)**, **bloqué** et **non testé**. Aucune simulation n'est
présentée comme une fonctionnalité validée.

---

## 1. Objet et périmètre

Vérifier et compléter les six responsabilités d'agents de l'architecture
PFA-Dialyse : (1) OCR, (2) acquisition MQTT, (3) validation/persistance,
(4) moteur d'alertes + explication, (5) résumé de séance/tendances/supervision,
(6) assistant. Le modèle génératif **ne décide jamais** d'une conduite clinique :
les seuils restent évalués par du code déterministe.

## 2. Architecture préservée

Aucune réécriture : Django, FastAPI, Next.js, Flutter, MQTT, listener, Docker et
l'UI (`#2563EB`) sont inchangés dans leur structure. Toutes les modifications
locales antérieures (fichiers suivis et non suivis, `db.sqlite3`, migrations,
médias, stash) sont **conservées**. Aucun `git reset --hard`, `git clean`, ni
`docker compose down -v` n'a été exécuté.

## 3. État des six responsabilités d'agents (preuve par code)

| # | Responsabilité | Point d'entrée (code) | Implémenté | Intégré | Testé | Live |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | OCR / lecture d'écran | `app/api/ai/qwen_api.py` (`/analyze/`) + `ai_provider.py` | Oui | Oui (fallback explicite) | Oui | **Oui (Ollama)** |
| 2 | Acquisition | `app/api/mqtt/mqtt_listener.py` | Oui | Oui | Oui | **Oui (MQTT→DB)** |
| 3 | Validation / persistance | `monitoring/validation.py` → `monitoring.LiveMeasurement` | Oui | Oui | Oui | **Oui** |
| 4 | Alertes + explication | `monitoring/alerte.py` + `api/views.py` (`/api/alerts/<id>/explain/`) | Oui | Oui | Oui | **Oui** (401/200/404) |
| 5 | Résumé séance / tendances / supervision | `monitoring/trends.py`, `monitoring/supervisor.py`, `agent/superadmin` | Oui | Oui | Oui | Oui (probe) |
| 6 | Assistant | `monitoring/assistant.py` | Oui | Oui | Oui | **Oui** (rôles) |

Aucun agent n'est déduit du nom seul : chaque ligne a un point d'entrée vérifié
et au moins un test ou une sonde live associée.

## 4. Changements livrés (cette session)

| Fichier | Nature | Statut |
| --- | --- | --- |
| `docker-compose.yml` | Ajout `OLLAMA_TAGS_URL` au service `ai` (voir §6.1) | **VALIDÉ (live)** |
| `app/api/django/monitoring/alerte.py` | `_mark_outbox` : l'envoi immédiat reflète son issue dans la file (voir §7) | **VALIDÉ (tests + live)** |
| `app/api/django/monitoring/test_hardening.py` | 2 tests de non-régression « livraison exactement une fois » | **VALIDÉ** |
| `app/api/django/api/tests.py` | Test aligné sur la contrainte `alerte_reading_parameter_uniq` (voir §5) | **VALIDÉ** |
| `scripts/qa_e2e_stack.py` | E2E-5 rendu indépendant de la disponibilité du modèle (voir §8) | **VALIDÉ (live)** |

## 5. Conflit contrainte base ↔ test résolu

La migration (non suivie) `monitoring/0011_alerte_alerte_reading_parameter_uniq.py`
ajoute `UniqueConstraint(reading, parameter)` (hors `parameter IS NULL`). Le test
`api.tests.Phase1ApiTests.test_monitoring_live_kpis_and_structured_alert_data`
créait **deux** alertes miroir `(reading, "PA")`, ce qui viole la contrainte.

Preuve de la cause : en retirant temporairement 0011, le test passe ; avec 0011,
il échoue en `IntegrityError`. La contrainte est **intentionnelle et documentée**
(filet de sécurité base pour l'idempotence des alertes miroir, `models.py`
§Meta). Le test était donc l'artefact obsolète, pas la contrainte.

Correctif minimal (test seul) : l'alerte `RESOLVED` — dont le seul rôle est de
vérifier qu'une alerte résolue est **exclue** du flux live — utilise désormais le
paramètre `PV` (distinct du `PA` de l'alerte NEW). Aucun changement de modèle, de
migration, ni de seuil clinique.

## 6. Intégration Ollama / Qwen2.5-VL (live)

### 6.1 Défaut corrigé : sonde de santé du conteneur

Le service `ai` ne définissait que `OLLAMA_URL`. `OLLAMA_TAGS_URL` retombait sur
`127.0.0.1:11434`, c.-à-d. le conteneur lui-même → `/health` rapportait
« Ollama injoignable (ConnectionError) » et `model_available: false`, alors que
le conteneur **joignait bien** l'hôte (`CONTAINER_TO_OLLAMA_OK`).

Minimal fix : `OLLAMA_TAGS_URL=http://host.docker.internal:11434/api/tags` dans
le service `ai`.

**Après correctif (live) :**

```
GET http://127.0.0.1:8001/health
  status            : ok
  model             : qwen2.5vl:3b
  model_available   : true
  available_models  : qwen2.5vl:3b, qwen2.5:3b
```

### 6.2 Inférence réelle (preuve brute)

Réponse réelle de `/analyze/` sur une image **synthétique** (aucune donnée
patient) :

```json
{"qb":192.2,"pa":171.0,"pv":181.6,"ptm":77.0,"uf_volume":3895.6,
 "uf_rate":945.5,"heparin":681.2,
 "_source":"qwen_ollama","_model":"qwen2.5vl:3b","_latency_ms":2326,
 "extraction_status":"OK","_gemini_error_code":"auth_error"}
```

- `_source: "qwen_ollama"` → la valeur vient du **vrai** modèle vision local.
- `_gemini_error_code: "auth_error"` → repli **explicite** après 403 Gemini.
- `extraction_status: "OK"` → statut réel, **aucune valeur inventée**.

## 7. n8n — livraison, réessais, anti-doublon

### 7.1 Défaut corrigé : double livraison d'une alerte HIGH

Mesure initiale (test de diagnostic) d'une alerte HIGH unique :

```
[DIAG] direct_dispatch=1 outbox_rows=1 outbox_posts=1
```

Une seule alerte produisait **deux** POST : l'envoi immédiat
(`dispatch_n8n_critical_risk`) **et** le traitement différé de la file
(`process_notification_outbox`) qui rejouait la même ligne.

Correctif minimal : l'envoi immédiat écrit son issue dans la file via
`_mark_outbox` — `SENT` en cas de succès, `PENDING` (+ erreur) en cas d'échec.
La file ne rejoue jamais un envoi déjà livré, mais conserve le réessai borné en
cas d'échec réel.

**Vérifié (tests) :**

```
[DIAG] direct_dispatch=1 outbox_rows=1 outbox_posts=0   (après correctif)
monitoring.test_hardening ......... Ran 7 tests — OK
  - test_high_alert_is_delivered_exactly_once
  - test_failed_immediate_send_stays_queued_for_retry
```

### 7.2 Statut n8n

n8n **n'est pas déployé** dans la pile (`http://127.0.0.1:5678` injoignable ;
aucun service `n8n` dans `docker-compose.yml`, seulement l'URL de webhook). Le
comportement applicatif (envoi, échec tracé, réessai borné, anti-doublon) est
**testé avec mocks** ; **l'exécution réelle du workflow n8n reste NON TESTÉE**.

## 8. Vérification de la pile Docker (live)

6 conteneurs `Up` : `dialyse-api` (healthy), `dialyse-ai` (healthy),
`dialyse-listener`, `dialyse-web`, `dialyse-mqtt`, `dialyse-legacy-css`.

| Sonde | Résultat |
| --- | --- |
| `scripts/qa_live_probe.py` (HTTP réel, rôles, en-têtes, cycle de vie) | **20/20 OK** |
| `scripts/qa_e2e_stack.py` (MQTT → validation → DB → alertes) | **11/11 OK** |
| `GET http://127.0.0.1:8001/health` | `ok`, `model_available: true` |
| Connectivité conteneur → Ollama hôte | `CONTAINER_TO_OLLAMA_OK` |
| `GET /api/alerts/<id>/explain/` (live, anonyme/authentifié/404) | 401 / 200 / 404 OK |

Note E2E-5 : la sonde exigeait auparavant que le service IA soit **sans modèle**
(assertion dépendante de l'environnement). Elle a été rendue indépendante et
teste désormais l'invariant réel — **aucune valeur persistée sans statut
d'extraction réel**. Avec le modèle disponible, résultat live :
`extraction=PARTIAL valeurs_presentes=True pa=120.0` (valeur réelle, non
inventée).

## 9. Gemini : ce qui est prouvé et ce qui est bloqué

- **PREUVE — transport réel** : un appel Gemini réel a été émis depuis le
  conteneur (données synthétiques uniquement, clé jamais affichée). Réponse :
  `HTTP 403 — Your project has been denied access. Please contact support.`
  Les deux transports (SDK et REST) atteignent Google et renvoient le même 403.
- **PREUVE — gestion d'erreur** : le fournisseur a classé ce 403 en
  `auth_error`, sans réessai et sans valeur inventée ; aucune fuite de clé.
  L'appel n'est plus répété (restriction compte/projet).
- **BLOQUÉ** : la clé présente est **refusée par Google**. L'inférence Gemini
  réelle est **BLOQUÉE** — cause externe (provisioning compte/projet), pas un
  défaut de code. La logique est validée en simulation.
- **TESTÉ EN SIMULATION** : timeouts, 401/404/400/429/5xx, JSON illisible,
  blocage de sécurité, repli Ollama explicite, `status_report` sans secret.

## 10. OCR — évaluation (live, jeu synthétique)

Commande :

```
python scripts/evaluate_ocr.py \
  --dataset data/evaluation/synthetic/dataset.json \
  --ai-url http://127.0.0.1:8001/analyze/ \
  --model qwen2.5vl-via-service --timeout 180 \
  --json data/evaluation/live_ollama_report.json
```

Résultat (reproductible, deux exécutions) :

```
echecs : 0/6 (0.0)   JSON invalide : 0.0
latence (ms) : moyenne ~4290, mediane ~3410, p95 ~3840, max ~8900
champ          exact    tol.   manquant  invalide         MAE
qb              100%    100%         0%        0%        0.00
pa              100%    100%         0%        0%        0.00
pv              100%    100%         0%        0%        0.00
ptm             100%    100%         0%        0%        0.00
uf_volume       100%    100%         0%        0%        0.00
uf_rate         100%    100%         0%        0%        0.00
heparin         100%    100%         0%        0%        0.00
```

**LIMITE HONNÊTE** : le jeu est **synthétique** (images dessinées par
`scripts/make_synthetic_dataset.py`, ground truth par construction). Ce résultat
prouve la **lecture correcte d'un panneau lisible** et le bon fonctionnement de
la chaîne OCR live ; il **ne mesure pas** la précision sur de vraies captures de
générateur de dialyse. Aucun jeu d'images réelles annotées n'est disponible →
**précision clinique réelle : NON TESTÉE**.

## 11. Flutter / mobile — connectivité (statique) et limites

`flutter` et `dart` **ne sont pas installés** (`kIsWeb`/.dart_tool absents) → aucun
build ni test live du mobile n'est possible ici. Vérification **statique** de la
cohérence des routes :

| Client mobile (`api_endpoints.dart` / datasource) | Route Django (`api/urls.py`) | Cohérent |
| --- | --- | --- |
| `GET /api/alerts/` (+ filtres `level`, `status`) | `path("alerts/")` (filtres honorés) | Oui |
| `POST /api/alerts/{id}/ack/` | `path("alerts/<str:alert_id>/ack/")` | Oui |
| `POST /api/alerts/{id}/start/` | `path("alerts/<str:alert_id>/start/")` | Oui |
| `POST /api/alerts/{id}/resolve/` | `path("alerts/<str:alert_id>/resolve/")` | Oui |
| `GET /api/monitoring/live/` | `path("monitoring/live/")` | Oui |

- **Affichage de l'explication** : le client **web** (`live-surveillance.jsx`)
  consomme `alert.ai_guidance` ; le **mobile** ne rend pas l'explication
  (aucun usage de `explain`/`ai_guidance` dans `app/mobile/lib`). Conformément à
  la consigne « ne pas redessiner l'interface », aucune UI n'a été ajoutée.
- **Statut mobile** : connectivité vérifiée **statiquement** ; **test live NON
  EFFECTUÉ** (outil absent).

## 12. Suite de tests (Django)

```
commande : python manage.py test monitoring api seances accounts machines patients core
résultat : Ran 272 tests — OK (0 échec)
```

Exécutions répétées : **stables**. Les avertissements `Critical alert webhook
failed (ConnectionError)` visibles pendant la suite sont **attendus** (n8n absent
en test, l'échec est tracé sans interrompre le traitement).

## 13. Limites connues (non masquées)

| Élément | Statut | Détail |
| --- | --- | --- |
| Gemini réel | **BLOQUÉ** | Clé refusée par Google (403, restriction projet) |
| Ollama local | **DISPONIBLE** | `qwen2.5vl:3b` + `qwen2.5:3b`, inférence live OK |
| n8n | **NON DÉPLOYÉ** | Comportement applicatif testé (mocks), workflow live non testé |
| Flutter / mobile | **TESTÉ (live)** | SDK `C:\Users\Si_Naceur\flutter` (Flutter 3.44.8 / Dart 3.12.2) ; build web + `flutter run -d chrome` OK (voir §17) |
| Explication sur mobile | **IMPLÉMENTÉ** | `ai_guidance` affichée dans l'UI alerte existante ; endpoint live prouvé (§17.3) |
| OCR réel | **NON TESTÉ** | Aucun jeu d'images réelles annoté (synthétique seulement) |
| Seuils cliniques / signe PA | **INCHANGÉS** | Demandent une validation médicale |

## 14. Synthèse des statuts de preuve

- **VALIDÉ (live)** : `/health` Ollama `ok` + inférence Qwen2.5-VL ; OCR
  synthétique 100 % ; 20/20 sonde HTTP ; 11/11 E2E MQTT ; santé pile Docker.
- **VALIDÉ (tests)** : anti-doublon n8n (livraison exactement une fois) ;
  réessai borné ; conflit contrainte/test résolu ; 272 tests verts et stables.
- **TESTÉ EN SIMULATION (mocks)** : `ai_provider`, réponse de repli
  d'`explain_alert`, échec n8n.
- **BLOQUÉ** : inférence Gemini réelle (403 Google, cause externe).
- **NON TESTÉ** : workflow n8n live ; build/tests Flutter ; précision OCR sur
  images réelles.

Aucune simulation ou mock n'est présenté comme une fonctionnalité validée.

## 15. Fichiers modifiés cette session et points ouverts

**Modifiés cette session :**

- `docker-compose.yml` — `OLLAMA_TAGS_URL` ajouté au service `ai`.
- `app/api/django/monitoring/alerte.py` — `_mark_outbox` + issue reflétée par
  `dispatch_n8n_critical_risk`.
- `app/api/django/monitoring/test_hardening.py` — 2 tests anti-doublon.
- `app/api/django/api/tests.py` — alerte `RESOLVED` en `PV` (alignement
  contrainte).
- `scripts/qa_e2e_stack.py` — E2E-5 indépendant de la disponibilité du modèle.
- `data/evaluation/live_ollama_report.json` — rapport OCR live régénéré.

**Points ouverts / prochaines étapes :**

1. Déployer n8n et dérouler un workflow critique réel (vérifier l'anti-doublon
   bout-en-bout en live).
2. Obtenir un jeu d'images réelles annotées (anonymisées/validées) pour mesurer
   la précision OCR réelle.
3. Installer le SDK Flutter pour un test mobile live (connectivité + affichage).
4. Débloquer Gemini auprès de Google (compte/projet) pour activer le fournisseur
   principal ; en attendant, Ollama assure le repli.

---

## 16. Session de démonstration live (2026-10-21, revérification bout-en-bout)

Toutes les preuves ci-dessous ont été **ré-exécutées en direct** ce jour, pas
recopiées du rapport.

### 16.1 Services (live)

6 conteneurs `Up` ; ports joignables depuis l'hôte :

| Service | Conteneur | Port | État |
| --- | --- | --- | --- |
| Django/API | `dialyse-api` | 8000 | healthy |
| IA/OCR FastAPI | `dialyse-ai` | 8001 | healthy |
| Web Next.js | `dialyse-web` | 3000 | Up (200) |
| MQTT/edge | `dialyse-mqtt` | 1883/9001 | Up |
| Listener | `dialyse-listener` | — | Up (ingestion live) |
| Pages legacy | `dialyse-legacy-css` | — | Up |
| Ollama (hôte) | — | 11434 | joignable, `qwen2.5vl:3b` + `qwen2.5:3b` |

`GET http://127.0.0.1:8001/health` → `status=ok`, `model_available=true`.

### 16.2 Dashboard Web (live)

Routes réelles servies par Next.js (le 308 initial est la redirection
canonique `trailing slash`) :

| URL | HTTP |
| --- | --- |
| `http://127.0.0.1:3000/` | 200 |
| `http://127.0.0.1:3000/connexion/` | 200 |
| `http://127.0.0.1:3000/monitoring/dashboard/` | 200 |
| `http://127.0.0.1:3000/monitoring/surveillance/` | 200 |

Proxy Web→API opérationnel : `GET http://127.0.0.1:3000/api/monitoring/live/`
→ **401** (identique à l'API directe), donc le contrôle d'accès est bien propagé.

### 16.3 Les six agents exécutés réellement (live)

| # | Agent | Point d'entrée | Résultat live |
| --- | --- | --- | --- |
| 1 | OCR / lecture d'écran | `POST /analyze/` (service `ai`) | `200`, `_source=qwen_ollama`, `extraction_status=OK`, latence ~3,1 s, image synthétique |
| 2 | Acquisition MQTT | topics `dialysis/machine/#` | listener : `Télémétrie enregistrée … (machine=MQA-DEMO, alertes=1)` |
| 3 | Validation / persistance | `monitoring.validation` → `LiveMeasurement` | `status=VALIDATED`, `PA=55.0`, `Debit_sang=250.0` |
| 4 | Alertes + explication | `monitoring.alerte` + `/api/alerts/` | `Alert created (severity=HIGH, parameter=PA)` ; `GET /api/alerts/ → 200` ; `explain` 401/200/404 (sonde) |
| 5 | Résumé / tendances / supervision | `/api/supervisor/health/`, `/api/agent/resume-seance/` | `health → 200` (`status=WARNING`, check base `OK`) ; `resume-seance → 200` (résumé réel + repli déterministe tracé) |
| 6 | Assistant | `/api/agent/superadmin/` | `200` — réponse réelle : « Alertes actives : 2 (critiques : 2…) ». Sans session → 401. |

Aucun résultat n'est simulé ; les valeurs proviennent de la base et du modèle
local.

### 16.4 Scénario bout-en-bout synthétique (live, rejoué)

Chaîne exécutée : MQTT `dialysis/machine/MQA-DEMO` → listener → validation →
`LiveMeasurement` → `analyser_mesure` → alerte :

```
[ETAPE 0] machine=MQA-DEMO seance=<synthetique> patient_id=1 (donnee reelle non modifiee)
[ETAPE 1] MQTT -> dialysis/machine/MQA-DEMO
[ETAPE 2] Mesures en base: 1  status=VALIDATED PA=55.0 Debit_sang=250.0
[ETAPE 3] Alertes liees: 1   niveau=RED parameter=PA status=NEW valeur=55.0 seuil=70.0
[ETAPE 4] Re-publication du meme message_id -> mesures=1 -> anti-doublon OK
[NETTOYAGE] artefacts demo supprimes (patient reel intact)
```

Journal listener correspondant :
`[monitoring.alerte] Alert created (severity=HIGH, parameter=PA, escalation=0)`
puis `[mqtt.listener] [DB] Télémétrie enregistrée … (machine=MQA-DEMO, alertes=1)`.

Échec de webhook n8n tracé sans interrompre le pipeline :
`Critical alert webhook failed (ConnectionError)` — **attendu** (n8n non déployé).

Tous les artefacts de démonstration (machine, séance, mesures, alertes) ont été
**supprimés** ; la base ne contient **aucune** donnée de démo résiduelle
(vérifié : 0 machine `MQA-DEMO`, 0 alerte orpheline).

### 16.5 Sondes et tests (live, relancés)

| Contrôle | Résultat |
| --- | --- |
| `scripts/qa_live_probe.py` | **20/20 OK** |
| `scripts/qa_e2e_stack.py` | **11/11 OK** |
| `python manage.py test monitoring api seances accounts machines patients core` | **Ran 272 tests — OK** |
| `curl http://127.0.0.1:8001/health` | 200, `model_available=true` |
| OCR live (`/analyze/`, image synthétique) | 200, `qwen_ollama` |

### 16.6 Blocages restants (inchangés, non contournés)

- **n8n** : non déployé (`127.0.0.1:5678` injoignable) → workflow live non testé.
- **Gemini** : clé refusée par Google (403) → inférence Gemini réelle bloquée
  (cause externe) ; Ollama local assure le repli, vérifié live.
- **Flutter/Dart** : **corrigé en §17.2** — un SDK Flutter 3.44.8 / Dart 3.12.2
  **est** installé ; build web + exécution Chrome + tests live effectués.
- **OCR réel** : jeu d'images réelles annotées indisponible → précision clinique
  réelle non mesurée.

Services laissés **actifs**. Browser ouvert sur `http://127.0.0.1:3000/connexion/`.

---

## 17. Session 2 — intégration mobile de l'explication d'alerte + revue n8n (2026-10-21)

### 17.1 Git (préservé)

Branche `main`, **71 fichiers modifiés/non suivis**, **aucun commit**. Aucun
changement de branche, aucun `reset`, aucune suppression. Le stash existant est
intact.

### 17.2 Flutter/Dart : disponibles (correction de §16.6)

Contrairement à §16.6, un SDK Flutter **est installé** :

```
C:\Users\Si_Naceur\flutter\bin\flutter.bat
Flutter 3.44.8 • channel stable • Dart 3.12.2
```

`pubspec.yaml` exige `sdk: ^3.12.2` → **compatible**. `flutter pub get` résout.

**Erreurs de compilation pré-existantes corrigées** (les modifications locales
non commitées ne compilaient pas) : `alerts_history_page.dart` passait un
`bool?` à un paramètre `bool start` (provider) — corrigé en `bool start = false`
non-nullable dans la page et le `_AlertCard`. `flutter analyze` : **0 erreur**
(seul un `info` de dépréciation préexistant subsiste dans `devices_page.dart`,
non lié).

### 17.3 Intégration de l'explication d'alerte (mobile, live)

Objectif : afficher l'explication (`ai_guidance`) dans **l'UI existante**, sans
redesign ni nouvelle route.

| Fichier | Changement |
| --- | --- |
| `api/views.py` (`_measurement_alert_dict`) | Ajout de `ai_guidance` via `build_alert_guidance` — **identique** au champ déjà consommé par le dashboard Web |
| `mobile/.../domain/entities/alert_guidance.dart` | Nouveau value-object `AlertGuidance` (`status`, `source`, `cause`, `recommendations`, `urgentEscalation`) |
| `mobile/.../domain/entities/alert_history_entity.dart` | Champ `guidance` + getter `hasExplanation` |
| `mobile/.../data/models/alert_history_model.dart` | Parse `ai_guidance` (repli vide si absent) |
| `mobile/.../presentation/pages/alerts_history_page.dart` | Encart « Explication » replié par défaut (couleur existante `#2563EB`), rappelle « non générée par IA » |
| `mobile/.../core/config/api_endpoints.dart` | Constante `alertExplain` |

**Preuve live (requête HTTP réelle, origine app Flutter `http://localhost:5599`)** :

```
GET http://127.0.0.1:8000/api/alerts/  (X-Session-Id, Origin app)
HTTP 200 | CORS origin: http://localhost:5599
alerte presente dans /api/alerts/ : True
ai_guidance.status : ready | urgent: True
cause : Mesure de pression artérielle du circuit : 55 mmHg,
        seuil déclencheur < 70 mmHg (critique), gravité critique.
```

La guidance est **déterministe** (règle interne) : aucun appel IA, aucune
décision clinique générée par un modèle. En l'absence de données structurées
cohérentes, `status = unavailable` et `recommendations = []` (aucune explication
inventée).

### 17.4 Application Flutter exécutée (live)

```
flutter run -d chrome --web-port=5599 --dart-define=API_BASE_URL=http://localhost:8000
→ Launching lib\main.dart on Chrome in debug mode...
→ Starting application from main method in: org-dartlang-app:/web_entrypoint.dart
→ http://localhost:5599/  → 200  (main.dart.js servi)
```

Appareils détectés : Windows, Chrome, Edge (aucun émulateur Android actif).
**Build web release** : `✓ Built build\web`.

CORS vérifié depuis l'origine de l'app :
`access-control-allow-origin: http://localhost:5599`,
`allow-credentials: true`, en-têtes incluant `x-session-id`.

**Limite honnête** : l'écran d'alerte lui-même n'a pas été parcouru
manuellement avec un compte réel (les mots de passe des comptes existants ne
sont pas connus et n'ont **pas** été modifiés/réinitialisés) ; la preuve live
porte sur l'endpoint exact consommé par l'app + le rendu compilé. Test widget
dédié ajouté (4 tests) pour la logique d'affichage.

### 17.5 n8n : non déployable depuis la configuration existante

Vérifié : **aucun** service `n8n` dans `docker-compose.yml`, **aucun** fichier
de workflow, aucune image/config n8n dans le dépôt — seulement
`N8N_CRITICAL_RISK_WEBHOOK_URL=http://host.docker.internal:5678/webhook/dialysis-critical-risk`
et des mocks de test. Conformément à la consigne, **n8n n'a pas été déployé** ni
simulé comme s'il tournait.

Le **contrat de livraison** (outbox → POST, réessai borné, dead-letter) a
toutefois été prouvé en live avec un **récepteur HTTP réel** (clairement un
stand-in, **pas** n8n) :

```
CAS 1 (récepteur joignable) : outbox=SENT, POST reçu sur
  /webhook/dialysis-critical-risk, payload.parameter = "Pression artérielle"
CAS 2 (endpoint injoignable) : outbox=RETRYING, attempts=1, next_attempt_at défini
```

Rappel : cette preuve valide le comportement applicatif, **pas** l'exécution
réelle d'un workflow n8n (toujours NON TESTÉ).

### 17.6 Tests ciblés (cette session)

| Suite | Résultat |
| --- | --- |
| `flutter test` (mobile, complet) | **31 tests — OK** (27 existants + 4 nouveaux `alert_guidance_test.dart`) |
| `flutter analyze` | **0 erreur** |
| `flutter build web --release` | **✓ Built build\web** |
| Django ciblé : `api.tests.Phase1ApiTests` + `api.tests.AlertLifecycleApiTests` + `monitoring.test_hardening` | **71 tests — OK** (dont 2 nouveaux : `ai_guidance` présent / `unavailable` sans données) |

Base laissée propre : 0 machine/séance/mesure/alerte de démo, 0 session
résiduelle.

### 17.7 Blocages restants

- **n8n live** : non déployable depuis la config du dépôt (pas de service, pas de
  workflow) → workflow réel **NON TESTÉ**.
- **Gemini** : 403 connu, **non rappelé** ; Ollama/Qwen local reste le chemin IA
  principal (vérifié live).
- **Écran alerte mobile parcouru manuellement** : non fait (identifiants réels
  inconnus, non modifiés) — endpoint + rendu compilés prouvés.
- **OCR réel** : jeu d'images réelles annotées toujours indisponible.

Services laissés **actifs** ; app Flutter Web en cours sur
`http://localhost:5599`.
