# PFA-Dialyse — rapport final de tests

Date d'exécution : **2026-12-02**
Environnement : Windows, Docker Desktop, pile Compose locale, Ollama hôte
Branche : `main` · commit : `a0d2aaf` · aucun commit créé

Ce rapport ne contient que des résultats **réellement exécutés**. Les éléments non testés
sont indiqués comme tels.

---

## 1. Synthèse

| Suite | Commande principale | Résultat | Statut |
|---|---|---|---|
| Django (complète) | `docker compose exec -T api python manage.py test` | **276 tests — OK** (64,106 s) | ✅ |
| Django — vérification système | `python manage.py check` | Aucun problème | ✅ |
| Sonde HTTP live | `python /workspace/scripts/qa_live_probe.py` | **20/20** | ✅ |
| E2E MQTT / IA / base / alertes | `python /workspace/scripts/qa_e2e_stack.py` | **11/11** | ✅ |
| OCR hôte (6 images synthétiques) | `python scripts/evaluate_ocr.py …` | **0 échec / 6**, 100 % exact/tolérance | ✅ |
| OCR Docker (Gemini → Ollama) | même script dans le conteneur | **0 échec / 6**, 100 % exact/tolérance | ✅ |
| Flutter tests | `flutter test` | **31/31** | ✅ |
| Flutter analyse | `flutter analyze` | **0 erreur**, 1 info de dépréciation | ✅ |
| Build Next.js production | `npm run build` | **Compiled successfully** | ✅ |
| CI GitHub Actions | `.github/workflows/security-ci.yml` | **Non exécutée localement** | ⚠️ non vérifiée |

---

## 2. Tests Django

### 2.1 Exécution complète

Commande exécutée depuis la racine du dépôt :

```powershell
docker compose exec -T api python manage.py test
```

Sortie finale réelle :

```text
Found 276 test(s).
System check identified no issues (0 silenced).
...
Ran 276 tests in 64.106s

OK
Destroying test database for alias 'default'...
```

Une exécution antérieure sur l'hôte, avec le `.venv` du dépôt, avait également donné
**276 tests — OK** en 163,989 s. Les deux exécutions concordent.

### 2.2 Ce que couvre la suite

| Domaine | Exemples de garanties |
|---|---|
| API et rôles | Accès anonyme refusé, matrices Admin/Infirmier/Technicien, 401/403/404/409 |
| Validation | Champs absents, non numériques, hors bornes, inversion PA/PV, virgule décimale |
| Persistance | Provenance, `message_id`, déduplication, statut par champ |
| Alertes | Seuils, cooldown, aggravation, condition opposée, cycle de vie, miroir séance/mesure |
| Notifications | Livraison exactement une fois, réessai borné, dead-letter, échec n8n toléré |
| IA | Repli Ollama, erreurs Gemini, JSON illisible, absence de valeur inventée |
| Sécurité | En-têtes, configuration production, secrets, fichiers sensibles |
| Supervision / tendances | Santé, événements pipeline, résumés, repli déterministe |
| Simulateurs | PA positive verrouillée sur les trois simulateurs |

Test de non-régression ajouté :

```text
app/api/django/monitoring/test_simulator_conventions.py
- test_edge_client_generates_positive_pa
- test_root_simulators_declare_positive_pa
```

### 2.3 Avertissements attendus

Pendant la suite, les messages suivants apparaissent et **ne sont pas des échecs** :

- `Critical alert webhook failed (ConnectionError)` : n8n n'est pas déployé ; l'échec est
  tracé et le pipeline continue.
- `Unauthorized` / `Forbidden` / `Conflict` : ce sont des assertions de sécurité et de cycle
  de vie des alertes.
- `Gemini HTTP 500/429/503`, `Gemini timeout` : scénarios mockés de repli.

Aucun test n'a été marqué « skip » pour masquer un problème.

---

## 3. Sonde HTTP live

Commande :

```powershell
docker compose exec -T api python /workspace/scripts/qa_live_probe.py
```

Résultat : **20/20 contrôles réussis**.

Contrôles couverts :

1. Accès anonyme refusé sur 13 points d'entrée cliniques.
2. Technicien refusé sur `/api/patients/`, autorisé sur `/api/machines/`.
3. Infirmier autorisé sur `/api/alerts/` et `/api/monitoring/live/`.
4. Assistant refusé à l'infirmier, autorisé à l'administrateur, question vide refusée.
5. `/api/push/` refusé sans clé d'edge et avec une mauvaise clé.
6. `X-Frame-Options` présent.
7. Aucune en-tête CORS pour une origine inconnue.
8. Cohérence des métriques et statuts de `/api/monitoring/live/`.
9. Cycle de vie complet : acquittement → prise en charge → résolution → refus de réouverture.
10. Rapport de santé disponible pour le technicien.
11. Aucune clé d'edge dans les réponses.

La sonde crée des comptes temporaires et les supprime à la fin ; elle restaure l'état de
l'alerte utilisée pour le cycle de vie.

---

## 4. Scénario E2E MQTT / IA / base / alertes

Commande :

```powershell
docker compose exec -T api python /workspace/scripts/qa_e2e_stack.py
```

Résultat : **11/11 contrôles réussis**.

| # | Contrôle | Résultat observé |
|---|---|---|
| E2E-1 | Message valide persisté avec provenance | `VALIDATED`, `qb=260.0` |
| E2E-2 | Doublon MQTT | 1 seule mesure |
| E2E-3 | Champ hors bornes | `qb=None`, `PA=120.0`, `UNCERTAIN`, champ `INVALID` |
| E2E-4 | Payload JSON mal formé | aucune mesure créée |
| E2E-5 | Chemin image, aucune valeur fabriquée | `extraction=OK`, `pa=95.5` |
| E2E-6 | Seuil critique | alerte `RED`, `critical_max`, seuil 200 |
| E2E-7 | Cooldown | 1 seule alerte pour condition équivalente |
| E2E-8 | Aggravation | 2 alertes `Debit_sang`, escalade 1 |
| E2E-8b | Condition opposée | 2 alertes `PA`, dernière en `critical_min` |
| E2E-9 | Observabilité | événements `PipelineEvent` journalisés |
| E2E-10 | API live anonyme | HTTP 401 |

Nettoyage final réel :

```text
[NETTOYAGE] 8 mesure(s), 4 miroir(s) et 4 alerte(s) de test supprime(s)
```

Le script supprime uniquement ce qu'il a créé, y compris la ligne issue du chemin image.

---

## 5. Évaluation OCR

### 5.1 Jeu de données

- 6 images **synthétiques** générées par `scripts/make_synthetic_dataset.py`.
- 7 champs : `qb`, `pa`, `pv`, `ptm`, `uf_volume`, `uf_rate`, `heparin`.
- Ground truth connu par construction.
- **Ce jeu ne mesure pas la précision sur de vraies captures de générateur.**

### 5.2 Résultat hôte

Rapport : `data/evaluation/live_report.json`

```text
Modèle évalué            : service IA configuré (Ollama qwen2.5vl:3b)
Images                   : 6
Échecs                   : 0/6 (0 %)
JSON invalide            : 0 %
Latence moyenne          : 3 314,7 ms
Latence médiane          : 2 445 ms
Latence p95              : 2 500 ms
Latence max              : 7 656 ms
```

Les 7 champs ont **100 % de correspondance exacte** et **100 % dans la tolérance**, avec une
MAE de 0,00.

### 5.3 Résultat Docker (Gemini → repli Ollama)

Rapport : `data/evaluation/docker_report.json`

```text
Images                   : 6
Échecs                   : 0/6 (0 %)
JSON invalide            : 0 %
Latence moyenne          : 6 478,8 ms
Latence médiane          : 5 163 ms
Latence p95              : 5 500 ms
Latence max              : 14 235 ms
```

Mêmes résultats de champs : 100 % exact/tolérance, MAE 0,00.

### 5.4 Interprétation honnête

Ces résultats prouvent :

- que la chaîne OCR live fonctionne ;
- que le service lit correctement un panneau **lisible et synthétique** ;
- que le repli Ollama est opérationnel quand Gemini échoue ;
- qu'aucune valeur n'est inventée en cas d'échec.

Ils ne prouvent **pas** :

- la précision sur des photos réelles, floues, inclinées ou mal éclairées ;
- la robustesse à des polices/écrans de générateurs réels ;
- une quelconque validité clinique.

---

## 6. Flutter

Commandes exécutées dans `app/mobile` :

```powershell
flutter test
flutter analyze
flutter build web --release
```

Résultats :

| Commande | Résultat |
|---|---|
| `flutter test` | **31/31 tests OK** |
| `flutter analyze` | **0 erreur** ; 1 information de dépréciation à `devices_page.dart:202` |
| `flutter build web --release` | **✓ Built build\web** |

Le test d'affichage de l'explication d'alerte (`alert_guidance_test.dart`, 4 tests) est
inclus. L'écran mobile n'a pas été parcouru manuellement avec un compte réel, faute
d'identifiants partagés ; l'endpoint et le rendu compilé ont été vérifiés.

---

## 7. Next.js

```powershell
cd app/web
npm run build
```

Résultat réel :

```text
Compiled successfully
Generating static pages (10/10)
```

Les routes suivantes ont répondu **HTTP 200** :

- `http://127.0.0.1:3000/`
- `http://127.0.0.1:3000/connexion/`
- `http://127.0.0.1:3000/monitoring/surveillance/`
- `http://127.0.0.1:3000/monitoring/dashboard/`

Le proxy Next.js → Django fonctionne : `/api/monitoring/live/` renvoie **401** via le proxy,
comme en direct, ce qui prouve que le contrôle d'accès est propagé.

Next.js a été mis à jour de `16.4.0` vers `16.5.0` pour corriger des avis de sécurité
critiques. Le build et les routes ont été revérifiés après la mise à jour.

---

## 8. Docker Compose

Six services démarrés :

| Service | Conteneur | État |
|---|---|---|
| Web | `dialyse-web` | Up, port 3000 |
| API | `dialyse-api` | Up, healthy, port 8000 |
| IA | `dialyse-ai` | Up, healthy, port 8001 |
| MQTT | `dialyse-mqtt` | Up, ports 11883/19001 lors de la validation |
| Listener | `dialyse-listener` | Up |
| CSS legacy | `dialyse-legacy-css` | Up |

**Note sur les ports** : la validation du 2026-12-02 a utilisé un override temporaire
(`11883:1883`, `19001:9001`) car un Mosquitto local occupait déjà le port 1883 sur l'hôte.
Le `docker-compose.yml` du dépôt reste en `1883:1883` et `9001:9001`. En l'absence de
conflit, la commande standard fonctionne.

---

## 9. Ce qui n'a pas été testé

| Élément | Raison | Statut |
|---|---|---|
| Workflow n8n réel | n8n non déployé dans le dépôt | **NON TESTÉ** |
| Inférence Gemini réelle fiable | Erreurs externes 403/429/500 | **BLOQUÉ / DÉGRADÉ** |
| OCR sur images réelles annotées | Aucun jeu disponible | **NON TESTÉ** |
| Matériel Raspberry / caméra | Aucun matériel | **NON TESTÉ** |
| Parcours manuel de l'écran mobile | Identifiants réels non partagés | **NON TESTÉ** |
| CI GitHub Actions | Workflow non exécuté localement | **NON VÉRIFIÉ** |
| Charge, soak test, performance | Hors périmètre de la finalisation | **NON TESTÉ** |
| Test d'intrusion externe | Hors périmètre | **NON TESTÉ** |
| Restauration de sauvegarde | Aucun exercice réalisé | **NON TESTÉ** |

### Point d'attention CI

Le workflow `.github/workflows/security-ci.yml` refuse tout fichier `*.sqlite3` suivi par
Git. Or `db.sqlite3` est actuellement **suivi**. En l'état, l'étape « Refuser les fichiers
sensibles suivis par Git » échouerait. Voir
[`FINAL_GIT_STABILIZATION.md`](FINAL_GIT_STABILIZATION.md) pour la correction proposée,
non appliquée sans accord.

---

## 10. Reproductibilité

```powershell
# 1. Pile
docker compose up -d --build --wait
docker compose ps --all

# 2. Santé
curl.exe -s http://127.0.0.1:8001/health
curl.exe -s -o NUL -w "%{http_code}`n" http://127.0.0.1:3000/

# 3. Tests backend
docker compose exec -T api python manage.py check
docker compose exec -T api python manage.py test

# 4. Sondes live
docker compose exec -T api python /workspace/scripts/qa_live_probe.py
docker compose exec -T api python /workspace/scripts/qa_e2e_stack.py

# 5. OCR synthétique
python scripts/make_synthetic_dataset.py --out data/evaluation/synthetic
python scripts/evaluate_ocr.py --dataset data/evaluation/synthetic/dataset.json

# 6. Web
cd app/web
npm ci
npm run build

# 7. Mobile
cd ..\mobile
flutter test
flutter analyze
```
