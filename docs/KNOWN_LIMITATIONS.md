# PFA-Dialyse — limites connues

Date : **2026-12-02**
Branche : `main` · commit : `a0d2aaf` · aucun commit créé

Ce document liste ce qui **n'est pas** garanti, ce qui est bloqué et ce qui doit être
annoncé honnêtement avant une démonstration ou une mise en production. Aucune limite n'est
masquée par un « mock » présenté comme une fonctionnalité validée.

---

## 1. Limites cliniques et scientifiques

| # | Limite | Impact | Preuve / contexte | Contournement actuel |
|---|---|---|---|---|
| C1 | **Aucune validation clinique** | Les alertes ne doivent pas être utilisées pour décider d'un soin | Aucun protocole médical, aucun jeu de données clinique validé | Démonstration technique uniquement |
| C2 | **Seuils non validés médicalement** | Les seuils par défaut (PA 90–180 / 70–200, etc.) sont des valeurs logicielles | `seances/models.py` ; aucun changement de seuil sans accord | À faire valider par un néphrologue |
| C3 | **OCR validé uniquement sur images synthétiques** | Impossible d'annoncer une précision sur de vraies captures | `data/evaluation/live_report.json`, `docker_report.json` (`dataset_kind=synthetic`) | Obtenir un jeu réel anonymisé et annoté |
| C4 | **Pas de jeu réel annoté** | Pas de mesure de précision, rappel, robustesse | Aucun dataset réel dans le dépôt | Constituer un jeu validé par l'établissement |
| C5 | **Pas de caméra ni de Raspberry réels** | Le chemin edge réel n'est pas exercé | `edge_client.py` en mode simulation ; `publish_local_image.py` publie un fichier | Utiliser un JPEG synthétique via MQTT |
| C6 | **Images de démonstration non cliniques** | Ne représentent pas un générateur réel | `data/evaluation/synthetic/*.jpg` | Générer d'autres panneaux lisibles |

---

## 2. Limites d'intégration

| # | Limite | Impact | Preuve / contexte | Contournement actuel |
|---|---|---|---|---|
| I1 | **n8n non déployé** | Aucune notification réelle envoyée | `N8N_CRITICAL_RISK_WEBHOOK_URL` pointe vers `host.docker.internal:5678`, service absent | Le pipeline continue ; l'échec est tracé ; contrat testé avec mocks et récepteur HTTP |
| I2 | **Workflow n8n réel non testé** | Impossible d'affirmer que le workflow fonctionne | Aucun service/workflow n8n dans le dépôt | Déployer n8n et rejouer le contrat |
| I3 | **Gemini dégradé/bloqué** | Le fournisseur principal n'est pas fiable | Erreurs réelles 403/429/500 observées | Repli Ollama `qwen2.5vl:3b` validé |
| I4 | **Gemini transmet des images à un tiers** | Confidentialité | `.env.example` le documente | Laisser `GEMINI_ENABLED=0` pour une démo locale |
| I5 | **Ollama dépend de l'hôte** | Sans Ollama, l'OCR échoue | `model_available=false` possible | Démarrer `ollama serve` et tirer le modèle |
| I6 | **Pas de matériel edge réel** | Le mode production Raspberry n'est pas validé | Aucun appareil disponible | Mode simulation / fichier |
| I7 | **Une séance active est obligatoire** | Une mesure/image est ignorée sans séance `en cours` | `mqtt_listener.py` | Préparer une séance synthétique avant la démo |
| I8 | **Pas de redondance broker** | Un seul Mosquitto | `docker-compose.yml` | Acceptable en démo locale |

---

## 3. Limites de sécurité

| # | Limite | Impact | Preuve / contexte | Recommandation |
|---|---|---|---|---|
| S1 | **Broker MQTT de développement anonyme** | Toute machine du réseau peut publier | `docker/mosquitto.conf` | Utiliser `docker/mosquitto.production.conf.example` en production |
| S2 | **MQTT sans TLS en développement** | Trafic non chiffré | `MQTT_USE_TLS=0` par défaut | Activer TLS et certificats en production |
| S3 | **Pas de test d'intrusion externe** | Surface non auditée | Hors périmètre | Audit dédié avant production |
| S4 | **Pas de rotation de secrets documentée** | Risque si un secret fuite | `.env` ignoré, mais aucun coffre | Utiliser un gestionnaire de secrets |
| S5 | **Logs historiques sensibles** | Certains logs contiennent une chaîne ressemblant à un identifiant | Conteneur web réutilisé lors de la validation | Ne pas publier les logs bruts ; rotation / purge |
| S6 | **Pas de scan de secrets automatisé exécuté** | Un secret pourrait être suivi | Workflow existe mais CI non exécutée | Lancer `gitleaks` / `git-secrets` avant commit |
| S7 | **`db.sqlite3` est suivi par Git** | Données locales et comptes hashés dans l'historique | `git ls-files db.sqlite3` | Retirer du suivi avec accord (voir stabilization) |
| S8 | **`.venv` est suivi par Git** | Bruit, taille, faux positifs de sécurité | `git ls-files .venv` ≈ 5 358 fichiers | `git rm -r --cached .venv` avec accord |

---

## 4. Limites de données et d'exploitation

| # | Limite | Impact | Preuve / contexte | Recommandation |
|---|---|---|---|---|
| D1 | **SQLite en fichier partagé** | Écritures concurrentes limitées | `db.sqlite3` à la racine, monté dans les conteneurs | PostgreSQL pour la production |
| D2 | **Base suivie et modifiée localement** | Risque de commit accidentel de données | `git status` montre `M db.sqlite3` | Ne jamais `git add db.sqlite3` |
| D3 | **Données de démonstration résiduelles** | Sessions/mesures antérieures visibles | `M001`, `123`, `QA-DEMO-LIVE` | Nettoyage explicite avec accord |
| D4 | **Pas de sauvegarde/restauration testée** | Reprise après sinistre non prouvée | Aucun exercice | Tester une restauration |
| D5 | **Pas de test de charge / soak** | Comportement inconnu sous charge | Hors périmètre | Benchmark dédié |
| D6 | **Pas de supervision infra** | Pas d'alertes sur les conteneurs | `monitor_health` applicatif seulement | Ajouter supervision hôte |
| D7 | **Migrations non commitées** | Un clone ne peut pas recréer le schéma | Migrations 0008–0011 et 0004 non suivies | Committer avec les modèles |
| D8 | **Port 1883 souvent occupé** | Conflit de démarrage | Mosquitto local PID observé | Override documenté ou arrêt avec accord |

---

## 5. Limites de l'interface et du mobile

| # | Limite | Impact | Preuve / contexte | Recommandation |
|---|---|---|---|---|
| U1 | **Écran mobile non parcouru manuellement avec un compte réel** | Parcours visuel non confirmé | Identifiants réels non partagés | Faire une recette manuelle |
| U2 | **Une info de dépréciation Flutter** | Pas bloquant | `devices_page.dart:202` | Corriger lors d'une passe UI |
| U3 | **Pas de test d'accessibilité** | Non conforme WCAG non vérifié | Hors périmètre | Audit accessibilité |
| U4 | **Pas de test multi-navigateurs** | Comportement limité à Chrome/Edge testés | Validation locale | Matrice navigateurs |
| U5 | **Pas de test responsive complet** | Affichage mobile web non validé | Non exécuté | Recette responsive |

---

## 6. Limites de la validation et de la CI

| # | Limite | Impact | Preuve / contexte | Recommandation |
|---|---|---|---|---|
| V1 | **CI non exécutée localement** | Statut GitHub inconnu | Workflow `.github/workflows/security-ci.yml` non lancé | Pousser sur une branche et observer |
| V2 | **La CI échouerait sur `db.sqlite3` suivi** | Étape « fichiers sensibles » en échec | `git ls-files` + règle du workflow | Retirer `db.sqlite3` du suivi avec accord |
| V3 | **Pas de couverture de code mesurée** | Taux réel inconnu | Aucun rapport de couverture | Ajouter `coverage.py` |
| V4 | **Pas de tests de contrat API externes** | Schémas non figés | Tests Django internes seulement | Ajouter OpenAPI / schemathesis |
| V5 | **Exit code PowerShell trompeur** | Les logs stderr font croire à un échec | `manage.py test` via Docker/PowerShell | Se fier à `Ran ... OK` |
| V6 | **Pas de test de reprise après coupure** | Reconnexion MQTT non mesurée | Hors périmètre | Test de chaos |

---

## 7. Limites spécifiques à la démonstration

| # | Limite | Impact | Contournement |
|---|---|---|---|
| M1 | **Aucun identifiant de démo publié** | Il faut préparer un compte local | Utiliser le compte existant ou créer un compte via shell |
| M2 | **Gemini peut ajouter 30 s de latence** | Démo moins fluide | `GEMINI_ENABLED=0` dans `.env.ai` |
| M3 | **Le web peut mettre 30–60 s à démarrer** | `npm ci` au premier lancement | Attendre, puis `docker compose ps` |
| M4 | **Les messages de démo restent en base** | Données visibles après la démo | Nettoyage explicite avec accord |
| M5 | **Le scénario image dépend d'une séance active** | Sinon aucune mesure | Vérifier `M001` avant la démo |
| M6 | **n8n produit une erreur dans les logs** | Peut inquiéter le public | Expliquer que c'est attendu et non bloquant |

---

## 8. Ce qui est réellement validé (pour éviter la sous-estimation)

À ne pas confondre avec les limites ci-dessus :

- ✅ 276 tests Django OK ;
- ✅ 20/20 contrôles HTTP live ;
- ✅ 11/11 scénarios E2E MQTT ;
- ✅ OCR synthétique 0 échec / 6, 100 % exact/tolérance ;
- ✅ 31/31 tests Flutter ;
- ✅ build Next.js production ;
- ✅ pile Docker à 6 services, `api` et `ai` healthy ;
- ✅ contrôle d'accès serveur et cycle de vie des alertes ;
- ✅ repli Ollama explicite et aucune valeur inventée en cas d'échec.

Le projet est donc **démontrable techniquement**, mais **pas cliniquement validé**.
