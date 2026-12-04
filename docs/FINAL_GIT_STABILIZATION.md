# PFA-Dialyse — stabilization Git

Date : **2026-12-02**  
Branche : `main` · HEAD : `a0d2aaf` (`Save current working project`, 2026-10-19)  
**Aucun commit, push, reset, rebase, stash drop ou nettoyage destructif n'a été effectué.**

Ce document est un **diagnostic et un plan d'action**. Les commandes de commit sont
proposées, pas exécutées. Toute opération qui modifie l'index ou l'historique doit être
approuvée explicitement.

---

## 1. État observé

Mesures prises **avant l'ajout des six documents de finalisation** :

```text
branche                 : main
HEAD                    : a0d2aafd613ce58f5bd469f5ba6b1240cc0bfe68
entrées git status      : 171
  dont .venv/           : 71
  hors .venv/           : 100
    modifications       : 50
    non suivis          : 50
fichiers .venv suivis   : 5 358
db.sqlite3              : SUIVI (malgré .gitignore)
fichiers media suivis   : 10
```

Les six nouveaux documents de `docs/` ajoutent des entrées non suivies supplémentaires ;
cela ne change pas le diagnostic.

Le dépôt n'est pas dans un état committable en l'état : le bruit du `.venv`, la base
SQLite suivie et les artefacts d'exécution rendent toute revue difficile.

---

## 2. Constats critiques

### P0 — `db.sqlite3` est suivi par Git

- `git ls-files db.sqlite3` renvoie `db.sqlite3`.
- `.gitignore` contient déjà `db.sqlite3`, mais un fichier déjà suivi reste suivi.
- Le fichier est modifié localement (`M db.sqlite3`) et contient des comptes, des mesures
  et des sessions de démonstration.
- La CI `.github/workflows/security-ci.yml` refuse explicitement tout `*.sqlite3` suivi :
  **la CI échouerait en l'état**.

**Risque** : commit accidentel de données locales, faux positif de sécurité, impossible de
reproduire une base propre depuis le dépôt.

### P0 — `.venv` est suivi par Git

- `git ls-files .venv` renvoie **5 358 fichiers**.
- `.gitignore` ignore `venv/` mais pas `.venv/`.
- Le `.venv` contient des modifications et des paquets installés localement (FastAPI,
  pydantic, google-genai, etc.).

**Risque** : dépôt gonflé, revues illisibles, dépendances spécifiques à la machine,
vulnérabilités transitives versionnées.

### P1 — La CI n'est pas exécutable sur l'état actuel

Le workflow `security-ci` :

1. installe les dépendances ;
2. exécute `manage.py check` ;
3. exécute les tests de sécurité ;
4. refuse les `.env`, `.env.ai` et `*.sqlite3` suivis.

L'étape 4 échoue à cause de `db.sqlite3`. Le workflow n'a pas été exécuté localement.
Il faut corriger le suivi avant de le considérer opérationnel.

### P1 — Artefacts d'exécution non suivis

- `media/machine_images/frame_*.jpg` : images générées par les essais.
- `db.sqlite3.prework-backup-20261019` : sauvegarde locale de base.
- `data/evaluation/synthetic/*.jpg` : images synthétiques régénérables.
- `data/evaluation/*.json` : rapports de preuve (à conserver, eux).

Ces fichiers ne sont pas des secrets médicaux, mais ils ne doivent pas être ajoutés en bloc.

### P2 — Migrations non suivies

Les migrations suivantes existent sur le disque mais ne sont pas suivies :

```text
app/api/django/monitoring/migrations/0008_pipelineevent_systemalert_trendanalysis_and_more.py
app/api/django/monitoring/migrations/0009_alter_systemalert_last_seen.py
app/api/django/monitoring/migrations/0010_notification_outbox.py
app/api/django/monitoring/migrations/0011_alerte_alerte_reading_parameter_uniq.py
app/api/django/seances/migrations/0004_alert_acknowledged_at_alert_escalation_level_and_more.py
```

Sans elles, un clone ne peut pas recréer le schéma utilisé par le code. Elles doivent être
committées avec les modèles correspondants.

### P2 — Fin de fichier `.env.example`

`git diff --check` signale :

```text
.env.example:79: new blank line at EOF.
```

Correction cosmétique à faire dans le commit d'hygiène, sans toucher aux valeurs.

---

## 3. Proposition de `.gitignore`

Ajouter, après inspection :

```gitignore
# Environnements Python locaux
.venv/
venv/

# Sauvegardes locales de base
db.sqlite3.prework-*
*.sqlite3.prework-*

# Artefacts d'exécution MQTT / images
media/machine_images/frame_*.jpg

# Optionnel : images synthétiques régénérables
# data/evaluation/synthetic/*.jpg
```

`db.sqlite3`, `.env` et `.env.ai` sont déjà ignorés. Ne pas les réintroduire.

> Le motif `media/machine_images/frame_*.jpg` n'ignore que les **nouveaux** fichiers.
> Les 10 fichiers media déjà suivis restent suivis tant qu'ils ne sont pas retirés de
> l'index avec accord.

---

## 4. Plan de commits proposé

> **Ne pas exécuter cette section sans accord explicite.**  
> Ne jamais utiliser `git add .` ni `git add -A` dans ce dépôt.

### Commit 1 — hygiène du dépôt

Objectif : arrêter de suivre le `.venv` et la base locale, ignorer les artefacts.

```powershell
# 1. Vérifier l'état et les motifs
git status --short
git check-ignore -v .venv db.sqlite3 .env .env.ai

# 2. Modifier .gitignore comme en §3 (éditeur, pas de script destructif)

# 3. Retirer de l'index SANS supprimer du disque
git rm -r --cached .venv
git rm --cached db.sqlite3

# 4. Corriger la ligne vide finale de .env.example si souhaité
# (édition manuelle)

# 5. Stager uniquement l'hygiène
git add .gitignore .env.example
git diff --cached --stat
git diff --cached -- .gitignore .env.example

# 6. Commit
git commit -m "chore(repo): stop tracking virtualenv and local database"
```

Vérifications après commit :

```powershell
git ls-files .venv          # doit être vide
git ls-files db.sqlite3     # doit être vide
Test-Path .venv             # doit rester True (fichiers conservés)
Test-Path db.sqlite3        # doit rester True (base conservée)
git status --short
```

### Commit 2 — fiabilité backend, alertes, sécurité

Périmètre :

```text
app/api/django/PFA/settings.py
app/api/django/accounts/decorator.py
app/api/django/api/tests.py
app/api/django/api/urls.py
app/api/django/api/views.py
app/api/django/api/test_security.py
app/api/django/monitoring/ai_service.py
app/api/django/monitoring/alerte.py
app/api/django/monitoring/assistant.py
app/api/django/monitoring/models.py
app/api/django/monitoring/notifications.py
app/api/django/monitoring/observability.py
app/api/django/monitoring/supervisor.py
app/api/django/monitoring/trends.py
app/api/django/monitoring/validation.py
app/api/django/monitoring/views.py
app/api/django/monitoring/urls.py
app/api/django/monitoring/management/
app/api/django/monitoring/migrations/0008_*.py
app/api/django/monitoring/migrations/0009_*.py
app/api/django/monitoring/migrations/0010_*.py
app/api/django/monitoring/migrations/0011_*.py
app/api/django/monitoring/tests.py
app/api/django/monitoring/test_ai_provider.py
app/api/django/monitoring/test_hardening.py
app/api/django/monitoring/test_ocr_service.py
app/api/django/monitoring/test_pipeline.py
app/api/django/monitoring/test_simulator_conventions.py
app/api/django/seances/models.py
app/api/django/seances/services.py
app/api/django/seances/tests.py
app/api/django/seances/migrations/0004_*.py
app/api/requirements-services.txt
```

```powershell
git add -- app/api/django/PFA/settings.py `
  app/api/django/accounts/decorator.py `
  app/api/django/api `
  app/api/django/monitoring `
  app/api/django/seances `
  app/api/requirements-services.txt

git diff --cached --check
git diff --cached --stat
git commit -m "feat(backend): data reliability, alert lifecycle and security hardening"
```

Avant ce commit, exécuter :

```powershell
docker compose exec -T api python manage.py check
docker compose exec -T api python manage.py test
```

### Commit 3 — IA, MQTT, simulateurs et outillage QA

Périmètre :

```text
app/api/ai/qwen_api.py
app/api/ai/ai_provider.py
app/api/mqtt/edge_client.py
app/api/mqtt/mqtt_listener.py
simulator.py
mqtt_simulator.py
run_real_image_validation.py
scripts/evaluate_ocr.py
scripts/make_synthetic_dataset.py
scripts/publish_local_image.py
scripts/qa_e2e_stack.py
scripts/qa_live_probe.py
scripts/run_isolated.py
```

```powershell
git add -- app/api/ai app/api/mqtt `
  simulator.py mqtt_simulator.py run_real_image_validation.py scripts

git diff --cached --check
git diff --cached --stat
git commit -m "feat(ai,mqtt): provider fallback, PA convention and QA tooling"
```

### Commit 4 — web Next.js

```powershell
git add -- app/web

git diff --cached --check
git diff --cached --stat
git commit -m "feat(web): surveillance updates and Next.js 16.5.0"
```

Vérifier avant commit :

```powershell
Set-Location app/web
npm ci
npm run build
Set-Location ..\..
```

### Commit 5 — mobile Flutter

```powershell
git add -- app/mobile

git diff --cached --check
git diff --cached --stat
git commit -m "feat(mobile): display deterministic alert guidance"
```

Vérifier avant commit :

```powershell
Set-Location app/mobile
flutter test
flutter analyze
Set-Location ..\..
```

### Commit 6 — documentation, CI, exploitation

Périmètre :

```text
.github/workflows/security-ci.yml
README.md
docker-compose.yml
docker/entrypoint.sh
docker/mosquitto.production.conf.example
docs/FINAL_PROJECT_STATUS.md
docs/FINAL_TEST_REPORT.md
docs/END_TO_END_VALIDATION.md
docs/DEMO_GUIDE.md
docs/KNOWN_LIMITATIONS.md
docs/FINAL_GIT_STABILIZATION.md
docs/DATA_RELIABILITY_AND_AGENTS.md
docs/RAPPORT_FINAL_VERIFICATION.md
PFA_DIALYSE_COMPLETE_AUDIT.md
data/evaluation/live_report.json
data/evaluation/docker_report.json
data/evaluation/live_ollama_report.json
```

```powershell
git add -- .github README.md docker-compose.yml docker/entrypoint.sh `
  docker/mosquitto.production.conf.example docs `
  PFA_DIALYSE_COMPLETE_AUDIT.md `
  data/evaluation/live_report.json `
  data/evaluation/docker_report.json `
  data/evaluation/live_ollama_report.json

git diff --cached --check
git diff --cached --stat
git commit -m "docs(ops): final validation, demo guide and security CI"
```

Ne pas ajouter `data/evaluation/synthetic/*.jpg` sans décision explicite : ils sont
régénérables par `scripts/make_synthetic_dataset.py`.

---

## 5. Ce qu'il ne faut pas committer

| Chemin | Raison |
|---|---|
| `.env` | Secrets locaux |
| `.env.ai` | Clé Gemini |
| `db.sqlite3` | Données locales, comptes, sessions |
| `.venv/` | Environnement Python local |
| `db.sqlite3.prework-backup-20261019` | Sauvegarde locale |
| `media/machine_images/frame_*.jpg` | Artefacts d'exécution |
| `media/photos_profils/*` | Photos de profil locales |
| `offline_buffer.db` | Tampon edge local |
| `*.log` | Journaux locaux |

Le `security-ci.yml` doit rester un garde-fou : après le commit 1, il ne doit plus trouver
de `*.sqlite3`, `.env` ou `.env.ai` suivis.

---

## 6. Commandes de vérification avant tout push

```powershell
git branch --show-current          # doit être main
git status -sb
git diff --check
git log --oneline -5
git ls-files | Select-String -Pattern '(^|/)\.env$|\.sqlite3$|\.venv/'
```

La dernière commande doit ne rien retourner (hors fixtures explicitement autorisées).

Vérifier aussi les fichiers sensibles :

```powershell
git grep -n -I -E "GEMINI_API_KEY|EDGE_API_KEY|EMAIL_HOST_PASSWORD|password" -- ":!*.md" ":!*.example" ":!*.lock"
```

Ne pas afficher les valeurs trouvées dans un terminal partagé. Si un secret est déjà dans
l'historique, la rotation est prioritaire sur la réécriture d'historique.

---

## 7. Sauvegarde et stratégie de sûreté

Avant toute opération d'index :

```powershell
# Sauvegarde du fichier de base (hors Git)
Copy-Item db.sqlite3 "$env:TEMP\db.sqlite3.backup-$(Get-Date -Format yyyyMMdd-HHmmss)"

# Sauvegarde du patch complet des modifications suivies
git diff > "$env:TEMP\pfa-dialyse-tracked.patch"

# Liste des fichiers non suivis (hors .venv) pour revue
git status --porcelain --untracked-files=all |
  Select-String -NotMatch '^\?\? \.venv/' |
  Set-Content "$env:TEMP\pfa-dialyse-untracked.txt"
```

Ne pas utiliser `git stash -u` comme unique sauvegarde : la base et les médias doivent être
copiés séparément.

---

## 8. Recommandation finale

Ordre recommandé, sous réserve d'accord :

1. **Commit 1** d'hygiène (retirer `.venv` et `db.sqlite3` de l'index).
2. Vérifier que `git ls-files` ne contient plus de base ni de `.venv`.
3. **Commit 2** backend + migrations, avec tests.
4. **Commit 3** IA/MQTT/scripts.
5. **Commit 4** web, avec build.
6. **Commit 5** mobile, avec tests.
7. **Commit 6** docs/CI/exploitation.
8. Exécuter la CI sur une branche distante avant tout merge.
9. Ne pas pousser sur `main` sans validation du propriétaire.

État actuel : **rien n'a été commité**. Le dépôt reste utilisable pour la démo, mais son
historique n'est pas encore propre.
