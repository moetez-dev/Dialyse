# PFA-Dialyse — état final du projet

Date de finalisation : **2026-12-02**
Branche : `main` · dernier commit : `a0d2aaf` · **aucun commit créé pendant cette finalisation**

---

## 1. Verdict

**La démonstration technique live est possible**, sur le périmètre suivant :

- pile Docker Compose complète (web Next.js, API Django, service IA FastAPI, broker MQTT, listener) ;
- authentification et contrôle d'accès ;
- acquisition MQTT de télémétrie et d'images ;
- OCR sur images **synthétiques** avec repli local Ollama ;
- validation, persistance, alertes et cycle de vie des alertes ;
- dashboard web et application mobile Flutter compilée/testée.

**Elle n'est pas une validation clinique et n'est pas prête pour la production.** Les limites
qui restent visibles pendant une démonstration sont détaillées dans
[`KNOWN_LIMITATIONS.md`](KNOWN_LIMITATIONS.md) et résumées en §6.

| Question | Réponse |
|---|---|
| Démo live sans erreur connue sur le parcours principal ? | **Oui**, avec les limites documentées |
| Tous les services démarrent avec la configuration du dépôt ? | **Oui** (Docker Compose validé) |
| OCR validé sur de vraies captures de générateur ? | **Non** — jeu synthétique uniquement |
| n8n réellement déployé et testé ? | **Non** — webhook en échec tracé, sans blocage du pipeline |
| Gemini réellement utilisable aujourd'hui ? | **Non de façon fiable** — erreurs externes 403/429/500 ; repli Ollama opérationnel |
| Prêt pour un usage clinique ? | **Non** — aucune validation médicale, aucun jeu réel annoté |

---

## 2. Architecture réellement exécutée

```text
Navigateur / Flutter
        │ HTTP (session Django)
        ▼
Next.js (3000) ──proxy──▶ Django (8000) ──▶ SQLite db.sqlite3
                              │
                              ├──▶ FastAPI IA (8001) ──▶ Gemini (externe, optionnel)
                              │                     └──▶ Ollama hôte (11434, repli)
                              │
Raspberry / simulateur ──MQTT──▶ Mosquitto (1883/9001)
                                      │
                                      ▼
                             Listener MQTT
                                      │
                                      ▼
                         IA → validation → LiveMeasurement
                                      │
                                      ▼
                              Moteur d'alertes → dashboard
                                      │
                                      └──▶ webhook n8n (non déployé)
```

Le modèle génératif ne décide jamais d'une conduite clinique. Les seuils sont évalués par du
code déterministe dans `monitoring/alerte.py`; l'IA ne produit que des valeurs lues et une
explication textuelle.

---

## 3. État des composants

| Composant | Point d'entrée | État vérifié | Preuve |
|---|---|---|---|
| Web Next.js | `app/web` · port 3000 | **OK** | Build production réussi ; routes `/`, `/connexion/`, `/monitoring/surveillance/`, `/monitoring/dashboard/` en HTTP 200 |
| API Django | `app/api/django` · port 8000 | **OK** | `manage.py check` sans erreur ; 276 tests OK ; migrations appliquées |
| Service IA / OCR | `app/api/ai/qwen_api.py` · port 8001 | **OK avec repli** | `/health` → `status=ok`, `model_available=true`, modèle `qwen2.5vl:3b` |
| Broker MQTT | `docker/mosquitto.conf` · 1883/9001 | **OK en développement** | Conteneur `dialyse-mqtt` démarré ; E2E 11/11 |
| Listener MQTT | `app/api/mqtt/mqtt_listener.py` | **OK** | Télémétrie et images persistées ; doublons et payloads invalides rejetés |
| Validation / persistance | `monitoring/validation.py` | **OK** | Statut par champ, provenance, aucune valeur inventée |
| Alertes | `monitoring/alerte.py` | **OK** | Seuils, cooldown, aggravation, condition opposée, cycle de vie testés |
| Application mobile | `app/mobile` | **OK (tests/build)** | `flutter test` 31/31 ; `flutter analyze` 0 erreur ; build web réussi |
| n8n | webhook externe | **NON DÉPLOYÉ** | `ConnectionError` attendu et tracé ; workflow réel non testé |
| Gemini | fournisseur externe | **DÉGRADÉ / BLOQUÉ** | 403/429/500 selon les appels ; repli Ollama validé |

---

## 4. Preuves de validation live (2026-12-02)

| Contrôle | Résultat |
|---|---|
| Suite Django complète (dans le conteneur `api`) | **276 tests — OK** (64,106 s) |
| Sonde HTTP `scripts/qa_live_probe.py` | **20/20** |
| Scénario MQTT `scripts/qa_e2e_stack.py` | **11/11** |
| Évaluation OCR hôte (6 images synthétiques) | **0 échec / 6**, 7 champs à 100 % exact/tolérance, latence moyenne 3 315 ms |
| Évaluation OCR Docker (Gemini → repli Ollama) | **0 échec / 6**, 7 champs à 100 %, latence moyenne 6 479 ms |
| `flutter test` | **31/31** |
| Build Next.js production | **Compiled successfully** |
| Santé des conteneurs | `api` et `ai` healthy ; 6 services démarrés |
| Accès anonyme aux routes cliniques | **401/403** sur tous les points d'entrée testés |

Les détails, commandes et sorties sont dans [`FINAL_TEST_REPORT.md`](FINAL_TEST_REPORT.md) et
[`END_TO_END_VALIDATION.md`](END_TO_END_VALIDATION.md).

---

## 5. Changements structurants de la finalisation

- Convention **PA positive** (mmHg) alignée sur les trois simulateurs
  (`app/api/mqtt/edge_client.py`, `simulator.py`, `mqtt_simulator.py`) et verrouillée par
  `monitoring/test_simulator_conventions.py`.
- Next.js mis à jour vers **16.5.0** (correctifs de sécurité).
- Scripts de recette rendus portables hors Docker (`qa_live_probe.py`, `qa_e2e_stack.py`).
- `qa_e2e_stack.py` attend désormais une **nouvelle** ligne image (jusqu'à 60 s) au lieu de
  relire une ligne d'un run précédent.
- Ajout de `scripts/publish_local_image.py` pour rejouer le chemin image sans matériel.
- Documentation finale et rapport de stabilization Git ajoutés.

---

## 6. Conditions et limites à annoncer avant la démo

1. **n8n n'est pas déployé.** Une alerte critique produit un échec de webhook
   `ConnectionError` dans les logs. Ce n'est pas un crash : le pipeline continue. Ne pas
   promettre l'envoi réel d'une notification n8n.
2. **Gemini n'est pas fiable aujourd'hui.** Le service tente Gemini puis bascule sur Ollama.
   La démo doit être faite avec Ollama disponible
   (`ollama serve`, modèle `qwen2.5vl:3b`). Sans Ollama, l'OCR échoue proprement
   (`extraction_status=FAILED`, aucune valeur inventée).
3. **L'OCR n'est validé que sur des images synthétiques.** Aucun jeu de captures réelles
   annotées n'est disponible. Ne pas annoncer une précision clinique.
4. **Pas de caméra ni de Raspberry réels.** Le chemin image est exercé par un fichier JPEG
   publié sur MQTT. Le mode edge réel lit un `frame.jpg` existant.
5. **Une séance « en cours » doit exister pour la machine utilisée.** Le listener ignore une
   mesure ou une image s'il n'y a pas de séance active. La base locale actuelle possède une
   séance active pour `M001`.
6. **Le broker de développement accepte les connexions anonymes.** La configuration de
   production existe (`docker/mosquitto.production.conf.example`) mais n'a pas été validée
   de bout en bout.
7. **Le port 1883 peut être occupé** par un Mosquitto local. Utiliser l'override documenté
   ou arrêter le service local avec l'accord de son propriétaire.
8. **Aucun identifiant de démonstration n'est publié.** Utiliser le compte local déjà
   configuré ou créer un compte local avant la démo.

---

## 7. État Git

- Branche `main`, HEAD `a0d2aaf`.
- **Aucun commit, aucun push, aucun reset, aucun nettoyage destructif** effectué.
- Le dépôt contient des modifications suivies et non suivies antérieures à cette
  finalisation, dont `db.sqlite3` (suivi malgré `.gitignore`) et un `.venv` accidentellement
  suivi.
- La proposition de remise en ordre, sans exécution, est dans
  [`FINAL_GIT_STABILIZATION.md`](FINAL_GIT_STABILIZATION.md).

---

## 8. Documents de référence

| Document | Contenu |
|---|---|
| [`DEMO_GUIDE.md`](DEMO_GUIDE.md) | Commandes exactes, ordre de démarrage, URLs, scénario de démo |
| [`FINAL_TEST_REPORT.md`](FINAL_TEST_REPORT.md) | Tous les tests exécutés, résultats et limites |
| [`END_TO_END_VALIDATION.md`](END_TO_END_VALIDATION.md) | Preuves du parcours MQTT → IA → base → alertes |
| [`KNOWN_LIMITATIONS.md`](KNOWN_LIMITATIONS.md) | Limites classées par impact |
| [`FINAL_GIT_STABILIZATION.md`](FINAL_GIT_STABILIZATION.md) | Diagnostic Git et plan de commits proposé |
| [`DATA_RELIABILITY_AND_AGENTS.md`](DATA_RELIABILITY_AND_AGENTS.md) | Contrats de fiabilité, alertes, supervision |
| [`LOCAL_DEVELOPMENT_WINDOWS.md`](LOCAL_DEVELOPMENT_WINDOWS.md) | Runbook Windows historique (branche `feature/ui-overhaul`) |
