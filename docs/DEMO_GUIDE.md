# PFA-Dialyse — guide de démonstration live

Date : **2026-12-02**
Mode recommandé : **Docker Compose**
Durée du scénario : **10 à 15 minutes**
Public : jury technique / encadrant

Ce guide donne les commandes exactes, l'ordre de démarrage, les URLs et un scénario
reproductible. Il ne publie aucun mot de passe et ne promet aucune fonctionnalité non
validée.

---

## 1. Ce qu'il faut préparer avant la démo

| Élément | Obligatoire | Vérification |
|---|---|---|
| Docker Desktop démarré | Oui | `docker version` |
| Fichier `.env` à la racine | Oui | `Test-Path .env` |
| Ollama sur l'hôte | Recommandé | `ollama list` |
| Modèle `qwen2.5vl:3b` | Recommandé | `ollama list` |
| Compte applicatif local | Oui | connexion à `/connexion/` |
| Séance `en cours` pour `M001` | Oui | commande §3.4 |
| Ports 3000/8000/8001 libres | Oui | `Get-NetTCPConnection` |
| Port 1883 libre **ou** override prêt | Oui | §4 |

### 1.1 Ollama

Dans un terminal séparé :

```powershell
ollama serve
```

Une seule fois :

```powershell
ollama pull qwen2.5vl:3b
```

Vérification :

```powershell
ollama list
```

`qwen2.5vl:3b` doit apparaître. Sans Ollama, la démo web et MQTT reste possible, mais l'OCR
échouera proprement : aucune valeur inventée, `extraction_status=FAILED`.

### 1.2 Gemini : recommandation pour une démo fiable

Gemini est le fournisseur principal théorique, mais les appels réels ont renvoyé des erreurs
externes 403/429/500 pendant la validation. Pour une démo sans attente ni bruit :

```powershell
# .env.ai — optionnel, lu uniquement par le service ai
GEMINI_ENABLED=0
```

Cela force le repli Ollama local. Ne pas modifier `.env` ni `.env.ai` sans l'accord du
propriétaire du poste. Si Gemini doit être montré, prévoir jusqu'à 30 s de tentative avant
le repli.

### 1.3 Identifiants

**Aucun identifiant de démonstration n'est versionné dans ce dépôt.** Le mot de passe du
compte local existant n'est pas documenté ici.

Utiliser le compte local déjà configuré. Si un compte dédié est nécessaire, le créer
localement **sans écrire le mot de passe dans l'historique PowerShell** :

```powershell
docker compose exec api python manage.py shell
```

Puis coller :

```python
from getpass import getpass
from accounts.models import Role, User

role, _ = Role.objects.get_or_create(name="Admin")
username = input("Nom du compte démo : ")
user, _ = User.objects.get_or_create(
    username=username,
    defaults={"email": f"{username}@local.invalid", "role": role},
)
user.role = role
user.password = getpass("Mot de passe : ")
user.first_login = False
user.is_active = True
user.save()
print("Compte prêt :", user.username)
```

Quitter avec `exit()`. Le compte est local à la base `db.sqlite3` de ce poste. Ne pas
committer la base après la démo.

---

## 2. Démarrage Docker (recommandé)

### 2.1 Ordre exact

1. **Docker Desktop** doit être démarré et le moteur prêt.
2. **Ollama** doit écouter sur `127.0.0.1:11434`.
3. Le fichier **`.env`** doit exister à la racine.
4. Construire et démarrer la pile.
5. Attendre que `api` et `ai` soient `healthy`.
6. Vérifier les URLs.
7. Vérifier la séance active.
8. Se connecter et dérouler le scénario.

### 2.2 Commandes

```powershell
Set-Location "C:\Users\Si_Naceur\Downloads\Dialyse-git"

# 1. Moteur Docker
docker version

# 2. Configuration Compose (n'affiche pas les secrets)
docker compose config --quiet

# 3. Construction et démarrage
docker compose up -d --build --wait

# 4. État des services
docker compose ps --all
```

Résultat attendu :

```text
dialyse-api         Up ... (healthy)   0.0.0.0:8000->8000/tcp
dialyse-ai          Up ... (healthy)   0.0.0.0:8001->8001/tcp
dialyse-mqtt        Up ...             0.0.0.0:1883->1883/tcp, 0.0.0.0:9001->9001/tcp
dialyse-listener    Up ...
dialyse-web         Up ...             0.0.0.0:3000->3000/tcp
dialyse-legacy-css  Up ...
```

Si `web` est encore en train de faire `npm ci`, attendre 30 à 60 s puis relancer
`docker compose ps --all`. Ce n'est pas une erreur applicative.

### 2.3 Vérifications de santé

```powershell
# API Django
curl.exe -s -o NUL -w "API %{http_code}`n" http://127.0.0.1:8000/

# Service IA
curl.exe -s http://127.0.0.1:8001/health

# Web Next.js
curl.exe -s -o NUL -w "WEB %{http_code}`n" http://127.0.0.1:3000/
```

Attendu :

- API : `200`
- Web : `200`
- IA : `"status":"ok"` et `"model_available":true`

Si `model_available` est `false`, Ollama n'est pas joignable depuis le conteneur. Vérifier
`ollama serve` et `ollama list`, puis :

```powershell
docker compose restart ai
```

### 2.4 Vérifier la séance active

Le listener ignore toute mesure ou image s'il n'y a pas de séance `en cours` pour la machine.

```powershell
docker compose exec -T api python manage.py shell -c "from seances.models import Seance; print(list(Seance.objects.filter(status='en cours').values_list('machine__machine_id','id')))"
```

Attendu : une ligne contenant `M001`. Si aucune séance n'existe, en créer une via
l'interface web avec un **patient synthétique** avant la démo. Ne pas utiliser de données
patient réelles.

---

## 3. URLs et comptes

| Service | URL |
|---|---|
| Application web | <http://localhost:3000/> |
| Connexion | <http://localhost:3000/connexion/> |
| Surveillance live | <http://localhost:3000/monitoring/surveillance/> |
| Dashboard | <http://localhost:3000/monitoring/dashboard/> |
| Admin Django | <http://localhost:8000/admin/> |
| API live (authentifiée) | <http://localhost:8000/api/monitoring/live/> |
| Santé IA | <http://localhost:8001/health> |
| Broker MQTT | `localhost:1883` (MQTT), `localhost:9001` (WebSocket) |

Un `401` sur `/api/monitoring/live/` sans session est **normal** et constitue une preuve de
protection, pas une panne.

---

## 4. Conflit de port 1883

Un Mosquitto local peut déjà occuper `1883`. Deux options :

### Option A — arrêter le broker local (avec l'accord de son propriétaire)

```powershell
Get-NetTCPConnection -State Listen -LocalPort 1883 | Select-Object LocalAddress,LocalPort,OwningProcess
Get-Process -Id <PID>
```

Ne pas arrêter un processus inconnu. Si c'est un Mosquitto local reconnu :

```powershell
Stop-Process -Id <PID>
```

### Option B — override temporaire (utilisé pendant la validation)

Créer un fichier temporaire avec le tag Compose `!override` :

```powershell
@"
services:
  mqtt:
    ports: !override
      - "11883:1883"
      - "19001:9001"
"@ | Set-Content -Encoding ascii "$env:TEMP\dialysis-mqtt-override.yml"

docker compose `
  -f docker-compose.yml `
  -f "$env:TEMP\dialysis-mqtt-override.yml" `
  up -d --build --wait
```

Le broker reste joignable **à l'intérieur** du réseau Compose sur `mqtt:1883`. Seul le port
hôte change. Pour publier une image depuis l'hôte, utiliser `--port 11883`.

Ne pas modifier `docker-compose.yml` pour un conflit local ponctuel.

---

## 5. Scénario de démonstration

### Étape 1 — Connexion et vue d'ensemble (2 min)

1. Ouvrir <http://localhost:3000/connexion/>.
2. Se connecter avec le compte local.
3. Ouvrir <http://localhost:3000/monitoring/surveillance/>.
4. Montrer :
   - les machines et la séance active ;
   - les dernières mesures ;
   - l'état de validation (`VALIDATED`, provenance OCR/MQTT) ;
   - le flux d'alertes.

**Message à faire passer** : les données affichées viennent de la base, pas d'un mock
front-end. Les valeurs absentes restent absentes.

### Étape 2 — Télémétrie normale (2 min)

Publier un message MQTT valide :

```powershell
'{"machine_id":"M001","message_id":"demo-normal-1","Qb":260,"PA":120,"PV":150,"PTM":40,"UF_volume":800,"UF_rate":300,"Heparin":500}' |
  docker compose exec -T mqtt mosquitto_pub `
    -h 127.0.0.1 -q 1 -t dialysis/machine/M001 -s
```

Le JSON est passé par l'entrée standard (`-s`) : cela évite les problèmes de quoting
PowerShell/Windows avec les guillemets dans un argument natif.

Attendre 3 à 5 s, puis rafraîchir la surveillance.

**Attendu** :

- une nouvelle mesure `PA=120`, `Qb=260` ;
- `status_validation=VALIDATED` ;
- aucune alerte critique (PA 120 est dans la plage normale 90–180).

Vérification en base :

```powershell
docker compose exec -T api python manage.py shell -c "from monitoring.models import LiveMeasurement; m=LiveMeasurement.objects.order_by('-timestamp').first(); print(m.id, m.PA, m.Debit_sang, m.status_validation, m.extraction_status, m.extraction_source)"
```

### Étape 3 — Alerte critique déterministe (2 min)

Publier une PA au-dessus du seuil critique (200 mmHg) :

```powershell
'{"machine_id":"M001","message_id":"demo-critical-1","Qb":300,"PA":240,"PV":150,"PTM":40,"UF_volume":800,"UF_rate":300,"Heparin":500}' |
  docker compose exec -T mqtt mosquitto_pub `
    -h 127.0.0.1 -q 1 -t dialysis/machine/M001 -s
```

Attendre 5 à 6 s, rafraîchir.

**Attendu** :

- alerte `PA` de niveau **RED** ;
- `threshold_type=critical_max`, seuil **200** ;
- valeur mesurée **240** ;
- l'alerte apparaît dans l'historique et peut être acquittée / prise en charge / résolue.

Vérification :

```powershell
docker compose exec -T api python manage.py shell -c "from monitoring.models import Alerte; a=Alerte.objects.filter(parameter='PA').order_by('-timestamp').first(); print(a.parameter, a.niveau, a.measured_value, a.threshold, a.threshold_type, a.status)"
```

**Message à faire passer** : c'est le code déterministe qui décide, pas le modèle IA.

### Étape 4 — Chemin image → OCR → alerte (3 à 5 min)

Publier une image synthétique dont la PA attendue est **209,3 mmHg** :

```powershell
python scripts/publish_local_image.py `
  --image data/evaluation/synthetic/synth_05.jpg `
  --machine M001 `
  --host 127.0.0.1 `
  --port 1883
```

Avec l'override de port :

```powershell
python scripts/publish_local_image.py `
  --image data/evaluation/synthetic/synth_05.jpg `
  --machine M001 `
  --port 11883
```

Attendre **5 à 15 s** (Ollama local ; jusqu'à 30 s si Gemini est activé et en échec).

**Attendu** :

- l'image est enregistrée dans `media/machine_images/` ;
- l'OCR renvoie `extraction_status=OK` ;
- `PA=209.3`, `PV=199.8`, `Qb=246.4`, etc. ;
- une alerte `PA` **RED critical_max** est créée car 209,3 > 200 ;
- une alerte `Taux_UF` **YELLOW normal_max** peut apparaître car 1 036,3 > 1 000.

Vérification de la dernière mesure image :

```powershell
docker compose exec -T api python manage.py shell -c "from monitoring.models import LiveMeasurement; m=LiveMeasurement.objects.filter(image__isnull=False).order_by('-timestamp').first(); print(m.id, m.PA, m.status_validation, m.extraction_status, m.extraction_source, m.image)"
```

**Message à faire passer** : la valeur affichée vient réellement du modèle vision et de la
validation ; si l'OCR échoue, la mesure est marquée en échec et aucune valeur n'est inventée.

### Étape 5 — Sécurité et rôles (2 min)

Montrer rapidement :

- déconnexion puis accès à `/monitoring/surveillance/` → redirection / refus ;
- `curl.exe -s -o NUL -w "%{http_code}`n" http://127.0.0.1:8000/api/monitoring/live/` → `401` ;
- connexion avec un compte Technicien : pas d'accès aux données patient.

**Message à faire passer** : les rôles sont vérifiés côté serveur, pas seulement masqués dans
l'interface.

### Étape 6 — Conclusion (1 min)

Résumer :

- pipeline MQTT → IA → validation → base → alertes ;
- valeurs tracées, statuts par champ, aucune valeur inventée ;
- web, mobile, OCR et alertes testés ;
- limites annoncées honnêtement : n8n absent, Gemini externe instable, OCR réel non validé.

---

## 6. Preuves à garder sous la main

```powershell
# Tests backend complets
docker compose exec -T api python manage.py test

# Sonde HTTP (20 contrôles)
docker compose exec -T api python /workspace/scripts/qa_live_probe.py

# E2E MQTT (11 contrôles)
docker compose exec -T api python /workspace/scripts/qa_e2e_stack.py
```

Résultats de référence :

- Django : **276 tests — OK** ;
- sonde HTTP : **20/20** ;
- E2E : **11/11** ;
- OCR synthétique : **0 échec / 6**, 100 % exact/tolérance ;
- Flutter : **31/31** ;
- Next.js : build réussi.

---

## 7. Mode hôte (alternative)

Le mode Docker est recommandé. Pour lancer les services sur l'hôte :

```powershell
# Terminal 1 — Ollama
ollama serve

# Terminal 2 — Django
Set-Location "C:\Users\Si_Naceur\Downloads\Dialyse-git\app\api\django"
& "C:\Users\Si_Naceur\Downloads\Dialyse-git\.venv\Scripts\python.exe" manage.py migrate
& "C:\Users\Si_Naceur\Downloads\Dialyse-git\.venv\Scripts\python.exe" manage.py runserver 127.0.0.1:8000

# Terminal 3 — service IA
Set-Location "C:\Users\Si_Naceur\Downloads\Dialyse-git\app\api\ai"
& "C:\Users\Si_Naceur\Downloads\Dialyse-git\.venv\Scripts\python.exe" -m uvicorn qwen_api:app --host 127.0.0.1 --port 8001

# Terminal 4 — web
Set-Location "C:\Users\Si_Naceur\Downloads\Dialyse-git\app\web"
npm ci
npm run dev

# Terminal 5 — broker seul (si pas de Mosquitto local)
Set-Location "C:\Users\Si_Naceur\Downloads\Dialyse-git"
docker compose up -d mqtt

# Terminal 6 — listener
Set-Location "C:\Users\Si_Naceur\Downloads\Dialyse-git\app\api\mqtt"
$env:MQTT_BROKER = "127.0.0.1"
$env:MQTT_PORT = "1883"
$env:AI_SERVICE_URL = "http://127.0.0.1:8001/analyze/"
& "C:\Users\Si_Naceur\Downloads\Dialyse-git\.venv\Scripts\python.exe" mqtt_listener.py
```

Le mode hôte exige que `.env` soit chargé ou que les variables nécessaires soient définies
dans chaque terminal. En cas de doute, utiliser Docker.

---

## 8. Arrêt propre

```powershell
docker compose stop
```

Cela conserve les conteneurs, les volumes nommés et `db.sqlite3`.

**Ne pas exécuter `docker compose down -v`** : cela supprimerait les volumes, dont les
données MQTT. Ne pas supprimer `db.sqlite3` pour « nettoyer » après la démo.

Pour redémarrer le lendemain :

```powershell
docker compose up -d --wait
docker compose ps --all
```

---

## 9. Dépannage rapide

| Symptôme | Cause probable | Action |
|---|---|---|
| `web` reste `starting` | `npm ci` en cours | Attendre 30–60 s, `docker compose logs --tail 100 web` |
| `api` unhealthy | migration ou `.env` invalide | `docker compose logs --tail 200 api` |
| `ai` unhealthy | Ollama injoignable | `ollama serve` puis `docker compose restart ai` |
| `/health` : `model_available=false` | modèle absent ou mauvaise URL | `ollama list`, `docker compose logs --tail 100 ai` |
| Aucune mesure après MQTT | pas de séance `en cours` | vérifier §2.4 |
| Image publiée mais rien en base | séance absente ou IA en échec | logs `listener` et `ai` ; vérifier `extraction_status` |
| `ConnectionError` webhook | n8n non déployé | **attendu**, ne pas présenter comme panne |
| Port 1883 occupé | Mosquitto local | §4 |
| Login refusé | mot de passe inconnu | utiliser le compte local prévu ; ne pas réinitialiser sans accord |

---

## 10. Ce qu'il ne faut pas affirmer pendant la démo

- ❌ « L'OCR est validé sur de vrais écrans de dialyse. »
- ❌ « Les alertes sont validées cliniquement. »
- ❌ « n8n envoie réellement les notifications. »
- ❌ « Gemini fonctionne de manière fiable. »
- ❌ « Le système est prêt pour la production. »
- ❌ « Les seuils ont été validés par un médecin. »

Formulations correctes :

- ✅ « La chaîne technique est validée de bout en bout sur des données synthétiques. »
- ✅ « Les seuils sont déterministes et configurables ; ils attendent une validation médicale. »
- ✅ « En cas d'échec IA, aucune valeur n'est inventée. »
- ✅ « n8n est un point d'intégration prévu, non déployé dans cette démo. »
