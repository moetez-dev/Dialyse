# PFA-Dialyse — validation end-to-end

Date : **2026-12-02**
Pile : Docker Compose (`dialyse-api`, `dialyse-ai`, `dialyse-mqtt`, `dialyse-listener`, `dialyse-web`)
Machine utilisée pour la dernière exécution : `M001`
Branche : `main` · commit : `a0d2aaf` · aucun commit créé

Ce document décrit les parcours réellement exécutés, les résultats observés et ce qu'ils
prouvent — ou ne prouvent pas.

---

## 1. Objectif

Vérifier que la chaîne complète fonctionne sans intervention manuelle :

```text
Image ou télémétrie
        │
        ▼
MQTT (Mosquitto)
        │
        ▼
Listener
        │
        ├──▶ Service IA / OCR (FastAPI)
        │
        ├──▶ Validation (statut par champ)
        │
        ├──▶ Persistance (LiveMeasurement + provenance)
        │
        ├──▶ Moteur d'alertes (seuils déterministes)
        │
        └──▶ API / dashboard
```

---

## 2. Préconditions vérifiées

| Précondition | Vérification | Résultat |
|---|---|---|
| Pile démarrée | `docker compose ps --all` | 6 services Up, `api` et `ai` healthy |
| API Django | `GET http://127.0.0.1:8000/` | 200 |
| Service IA | `GET http://127.0.0.1:8001/health` | 200, `model_available=true` |
| Web Next.js | `GET http://127.0.0.1:3000/` | 200 |
| Broker MQTT | conteneur `dialyse-mqtt` | Up |
| Ollama hôte | `qwen2.5vl:3b` | disponible |
| Séance active | `Seance.objects.filter(status="en cours")` | une séance active pour `M001` |
| Base accessible | `manage.py showmigrations` | migrations `monitoring` 0001→0011 et `seances` 0001→0004 appliquées |
| Healthcheck IA | `qwen_api.py` `/health` | `status=ok`, `gemini.enabled=true`, repli Ollama configuré |

Le listener **ignore** une mesure ou une image s'il n'existe pas de séance au statut
`en cours` pour la machine. C'est volontaire : aucune donnée n'est rattachée à une séance
close. La démo doit donc préparer une séance active.

---

## 3. Parcours A — télémétrie MQTT

### 3.1 Commande

```powershell
docker compose exec -T api python /workspace/scripts/qa_e2e_stack.py
```

Le script publie sur `dialysis/machine/M001` et vérifie la base et l'API. Il supprime à la
fin toutes les lignes qu'il a créées.

### 3.2 Résultat réel (2026-12-02)

```text
[OK  ] E2E-1 Message valide : mesure persistee avec provenance - status=VALIDATED qb=260.0
[OK  ] E2E-2 Doublon : une seule mesure enregistree - 1 mesure(s)
[OK  ] E2E-3 Champ hors bornes : valeur rejetee, autres champs conserves - status=UNCERTAIN qb=None
[OK  ] E2E-4 Payload mal forme : aucune mesure creee
[OK  ] E2E-5 Chemin image : aucune valeur fabriquee - extraction=OK valeurs_presentes=True pa=95.5
[OK  ] E2E-6 Seuil critique : alerte creee avec ses valeurs - niveau=RED
[OK  ] E2E-7 Cooldown : pas de doublon pour une condition equivalente - 1 alerte(s)
[OK  ] E2E-8 Aggravation de gravite : nouvelle alerte malgre le cooldown - 2 alerte(s) Qb, escalade=1
[OK  ] E2E-8b Condition opposee : elle n'est pas masquee par le cooldown - 2 alerte(s) PA
[OK  ] E2E-9 Observabilite : evenements pipeline journalises - 32 evenement(s)
[OK  ] E2E-10 API /api/monitoring/live/ joignable (anonyme -> 401) - 401

[NETTOYAGE] 8 mesure(s), 4 miroir(s) et 4 alerte(s) de test supprime(s)

======================================================================
  E2E PILE DOCKER : 11/11 controles reussis
======================================================================
```

### 3.3 Détail des invariants prouvés

| Invariant | Preuve |
|---|---|
| Une mesure valide est persistée avec sa provenance | `status_validation=VALIDATED`, `extraction_status=OK`, `received_at` non nul |
| Un doublon ne crée pas de seconde ligne | `message_id` unique, comptage = 1 |
| Un champ aberrant est rejeté sans perdre les autres | `Debit_sang=None`, `PA=120.0`, `field_status.qb=INVALID`, statut global `UNCERTAIN` |
| Un payload mal formé ne crée aucune mesure | aucune ligne `source=MQTT_MALFORMED` |
| Aucune valeur n'est inventée sur le chemin image | une valeur persistée implique un statut `OK`/`PARTIAL` réel |
| Un seuil critique crée une alerte avec ses valeurs | `niveau=RED`, `measured_value=240`, `threshold=200`, `threshold_type=critical_max` |
| Le cooldown ne duplique pas une condition équivalente | 1 alerte `PA` |
| Le cooldown n'écrase pas une aggravation | 2 alertes `Debit_sang`, `escalation_level=1` |
| Une condition opposée n'est pas masquée | 2 alertes `PA`, la dernière en `critical_min` |
| L'observabilité est alimentée | `PipelineEvent` avec `correlation_id` |
| L'API reste protégée | 401 sans session |

### 3.4 Preuve côté listener

Les logs du listener montrent la chaîne réelle, par exemple :

```text
[mqtt.listener] [DB] Télémétrie enregistrée <id> (machine=M001, alertes=1)
[monitoring.alerte] Alert created (severity=HIGH, parameter=PA, escalation=0)
```

L'échec de webhook n8n, quand il apparaît, est explicite et non bloquant :

```text
[monitoring.alerte] Critical alert webhook failed (ConnectionError)
```

---

## 4. Parcours B — image → OCR → base → alerte

### 4.1 Image utilisée

Image **synthétique** `data/evaluation/synthetic/synth_03.jpg`, ground truth connu :

| Champ | Valeur attendue |
|---|---:|
| `qb` | 344,1 |
| `pa` | 95,5 |
| `pv` | 117,8 |
| `ptm` | 146,4 |
| `uf_volume` | 2 976,0 |
| `uf_rate` | 710,5 |
| `heparin` | 1 348,3 |

Aucune donnée patient réelle n'est utilisée.

### 4.2 Publication

Depuis l'hôte, avec la pile standard :

```powershell
python scripts/publish_local_image.py `
  --image data/evaluation/synthetic/synth_03.jpg `
  --machine M001 `
  --host 127.0.0.1 `
  --port 1883
```

Avec l'override de validation (Mosquitto local sur 1883) :

```powershell
python scripts/publish_local_image.py `
  --image data/evaluation/synthetic/synth_03.jpg `
  --machine M001 `
  --port 11883
```

Le script publie sur `dialysis/machine/M001/image` en QoS 1 et ne touche jamais à la base.

### 4.3 Résultat observé

- Le listener enregistre l'image dans `media/machine_images/`.
- Le service IA renvoie `extraction_status=OK`.
- La mesure est persistée avec `PA=95.5` et les autres champs exacts.
- Aucune valeur n'est fabriquée.
- La ligne est associée à la séance active de `M001`.

Extrait de la sonde E2E :

```text
E2E-5 Chemin image : aucune valeur fabriquee - extraction=OK valeurs_presentes=True pa=95.5
```

### 4.4 Cas d'alerte sur image

Une validation antérieure avec `synth_05.jpg` a produit :

| Élément | Valeur observée |
|---|---|
| `PA` persistée | **209,3** |
| Alerte `PA` | **RED**, `critical_max` (seuil 200) |
| Alerte `Taux_UF` | **YELLOW**, `normal_max` |
| Source OCR | service IA configuré (Gemini puis repli Ollama selon disponibilité) |

Cela prouve que le chemin image peut déclencher les alertes déterministes, sans décision
prise par le modèle génératif.

---

## 5. Parcours C — API, rôles et cycle de vie

Commande :

```powershell
docker compose exec -T api python /workspace/scripts/qa_live_probe.py
```

Résultat : **20/20**.

Points saillants :

```text
Acces anonyme refuse sur tous les points d'entree cliniques
Technicien refuse sur /api/patients/ - 403
Technicien autorise sur /api/machines/ - 200
Infirmier autorise sur /api/alerts/ - 200
Infirmier autorise sur /api/monitoring/live/ - 200
Assistant refuse a l'infirmier - 403
Assistant repond a l'administrateur - 200
Push refuse sans cle d'edge - 401
Push refuse avec une mauvaise cle d'edge - 401
X-Frame-Options present - DENY
Aucune entete CORS pour une origine inconnue
Cycle de vie : acquittement - 200
Cycle de vie : prise en charge - 200
Cycle de vie : resolution - 200
Cycle de vie : rouvrir une alerte resolue est refuse - 409
Rapport de sante disponible pour le technicien - 200
Aucune cle d'edge dans les reponses
```

La sonde crée puis supprime ses comptes temporaires et restaure l'alerte utilisée.

---

## 6. Parcours D — web

| URL | Résultat |
|---|---|
| `http://127.0.0.1:3000/` | 200 |
| `http://127.0.0.1:3000/connexion/` | 200 |
| `http://127.0.0.1:3000/monitoring/surveillance/` | 200 |
| `http://127.0.0.1:3000/monitoring/dashboard/` | 200 |
| `http://127.0.0.1:3000/api/monitoring/live/` | 401 (protection propagée) |
| `http://127.0.0.1:8000/admin/` | accessible |
| `http://127.0.0.1:8001/health` | 200, modèle disponible |

Le proxy Next.js → Django est donc opérationnel pour `/api`, `/static` et `/media`.

---

## 7. Contexte hôte et contexte Docker

Deux contextes ont été validés :

| Contexte | Date | Résultat E2E | Remarque |
|---|---|---|---|
| Hôte (Django/IA lancés sur l'hôte, broker local) | 2026-12-02 | 11/11 | machine `QA-DEMO-LIVE` lors d'une exécution antérieure |
| Docker Compose | 2026-12-02 | 11/11 | dernière exécution avec `M001` |

Les résultats OCR existent dans les deux contextes :

- `data/evaluation/live_report.json` : service IA hôte, Ollama ;
- `data/evaluation/docker_report.json` : service IA Docker, Gemini puis repli Ollama.

---

## 8. Hygiène des données

- Les scripts E2E suppriment les mesures, alertes miroirs, alertes de séance et événements
  qu'ils ont créés.
- Les comptes de la sonde HTTP sont supprimés.
- Aucune donnée patient réelle n'a été modifiée.
- Les images utilisées sont synthétiques.
- La base locale contient encore des données de démonstration antérieures et des sessions
  actives (`M001`, `123`, `QA-DEMO-LIVE`) ; elles n'ont pas été supprimées sans accord.
- Les fichiers `media/machine_images/frame_*` générés par les essais ne sont pas des
  données médicales, mais ne doivent pas être versionnés.

---

## 9. Ce que cette validation prouve

✅ Le pipeline MQTT → IA → validation → base → alertes fonctionne réellement.
✅ Les doublons, payloads invalides et champs hors bornes sont gérés sans valeur inventée.
✅ Le chemin image fonctionne sans caméra, via un fichier publié sur MQTT.
✅ Les alertes sont déterministes et traçables.
✅ L'API est protégée et le proxy web propage le contrôle d'accès.
✅ Le repli Ollama fonctionne quand Gemini échoue.

## 10. Ce que cette validation ne prouve pas

❌ La précision OCR sur de vraies captures de générateur.
❌ L'exécution réelle d'un workflow n8n.
❌ La fiabilité de Gemini aujourd'hui.
❌ Le fonctionnement avec une vraie caméra ou un Raspberry.
❌ La validité clinique des seuils ou des alertes.
❌ La tenue en charge, la haute disponibilité ou la sécurité de production.
