# Rapport de test de la démonstration interactive

## 1. Informations générales

| Élément | Valeur |
|---|---|
| Date des tests | 2 décembre 2026 |
| Environnement | Docker Compose local, Windows |
| Interface web | `http://localhost:3000` |
| API Django | `http://localhost:8000` |
| Service IA | `http://localhost:8001` |
| Broker MQTT | `mqtt:1883` dans Compose, `11883` exposé sur l'hôte |
| Navigateur E2E | Google Chrome piloté par Playwright Core |
| Données | Environnement `DEMO-01`, patient `DÉMONSTRATION` |
| Validation clinique | Non revendiquée |

Les résultats ci-dessous proviennent de commandes réellement exécutées. Aucun
test n'est déclaré réussi sans sortie correspondante.

## 2. Synthèse

| Domaine | Résultat |
|---|---|
| Tests backend Django | **289 tests, OK** |
| `manage.py check` | **Aucun problème** |
| Parcours HTTP/API de démonstration | **72/72** |
| Sonde HTTP de sécurité | **20/20** |
| Scénario MQTT/base de bout en bout | **11/11** |
| Parcours navigateur réel | **17/17** |
| Responsive 390×844 | **PASS, 390 px sans débordement** |
| Flutter tests | **31 tests, OK** |
| Flutter analyze | **No issues found** |
| Flutter build web | **OK** |
| Next.js build | **OK, 12 routes statiques** |
| Configuration Compose | **OK** |

## 3. Backend Django

### 3.1 Vérification système

```powershell
docker compose exec -T api python manage.py check
```

Sortie :

```text
System check identified no issues (0 silenced).
```

### 3.2 Suite complète

```powershell
docker compose exec -T api sh -lc 'python manage.py test -v 1'
```

Sortie finale :

```text
Ran 289 tests in 66.039s

OK
Destroying test database for alias 'default'...
```

Les avertissements Gemini observés dans les tests sont des simulations de
panne : ils vérifient le repli et ne sont pas des échecs.

## 4. Parcours HTTP/API de démonstration

Commande :

```powershell
docker compose exec -T api python /workspace/scripts/qa_demo_flow.py `
  --base-url http://127.0.0.1:8000 --web-url http://web:3000 `
  --allow-existing-critical
```

Résultat final :

```text
RESULT: 72/72 contrôles passés, 0 échec(s), 11.8s
```

Preuves fonctionnelles :

- accès anonyme refusé en `401` ;
- accès technicien refusé en `403` ;
- environnement démo préparé de façon idempotente ;
- topic construit côté serveur ;
- refus d'une valeur de mesure ou d'une machine fournie par le client ;
- mesure normale `PA=120` et `Qb=260` persistée ;
- mesure critique `PA=240` persistée ;
- image synthétique servie et publiée ;
- OCR `synth_05` avec `PA=209.3`, `PV=199.8`, `Qb=246.4`,
  `UF_rate=1036.3` ;
- image justificative conservée ;
- historique et dashboard calculés côté Django ;
- toutes les mesures sont marquées comme données de démonstration.

Identifiants de la dernière exécution :

```text
session=4aacec3e-6464-41c1-9a6a-ceee5b7f31f9
normale=demo-telemetry-normal-854889461eb940d1aa8024457ce0ec14
critique=demo-telemetry-critical-21c3d2392eac4fcd9a3268da3cd9df0a
ocr=demo-image-47cdcb61adf540e6b236cfbbe5ff2cf6
```

Avertissements attendus :

- `Critique : aucune nouvelle alerte (cooldown actif)` : une alerte PA
  critique était encore ouverte, le cooldown interdit le doublon ;
- `OCR : aucune alerte rattachée (cooldown actif)` : même règle ;
- une alerte critique ouverte existante a bien été retrouvée et affichée.

Le test vérifie donc le comportement réel du cooldown, sans forcer une
deuxième alerte.

## 5. Sonde HTTP de sécurité

Commande :

```powershell
docker compose exec -T api python /workspace/scripts/qa_live_probe.py
```

Résultat final :

```text
SONDE HTTP : 20/20 contrôles réussis
[NETTOYAGE] 6 enregistrement(s) de test supprimé(s)
```

Points vérifiés :

- anonyme refusé sur les points d'entrée cliniques ;
- technicien refusé sur `/api/patients/` ;
- technicien autorisé sur `/api/machines/` ;
- infirmier autorisé sur les alertes et la surveillance ;
- assistant refusé à l'infirmier et accepté à l'administrateur ;
- refus des pushes sans clé d'edge ou avec une clé invalide ;
- `X-Frame-Options: DENY` ;
- aucune entête CORS pour une origine inconnue ;
- cohérence de `/api/monitoring/live/` ;
- cycle de vie des alertes ;
- aucune clé d'edge dans les réponses.

Le mot de passe des comptes temporaires est généré aléatoirement à
l'exécution. Aucun mot de passe n'est présent en clair dans le script.

## 6. Scénario MQTT et base de bout en bout

Commande :

```powershell
docker compose exec -T api python /workspace/scripts/qa_e2e_stack.py
```

Résultat final :

```text
E2E PILE DOCKER : 11/11 contrôles réussis
[NETTOYAGE] 8 mesure(s), 4 miroir(s) et 4 alerte(s) de test supprimé(s)
```

Preuves :

- mesure valide persistée avec provenance ;
- doublon MQTT non dupliqué ;
- champ hors bornes écarté sans perdre les autres champs ;
- payload mal formé sans mesure ;
- image traitée sans valeur fabriquée ;
- seuil critique et alerte créés ;
- cooldown respecté ;
- escalade de gravité créée ;
- condition opposée non masquée ;
- événements de pipeline journalisés ;
- API de surveillance protégée contre l'accès anonyme.

## 7. Parcours navigateur réel

Outil : Playwright Core avec Chrome réel, en mode headless. Un compte Admin
temporaire est créé pour le test puis supprimé.

Résultat final :

```text
RESULT: 17 contrôles navigateur passés
```

Contrôles validés :

1. `/demo/` affiche la porte de connexion ;
2. connexion réelle et session Django ;
3. utilisateur et rôle Admin lus par l'API ;
4. machine `DEMO-01` et topic construit côté serveur ;
5. patient `DÉMONSTRATION` et seuils non modifiés ;
6. dernière mesure et alertes relues en base ;
7. scénario normal persisté et relu après MQTT ;
8. scénario critique persisté et alerte ouverte affichée ;
9. OCR réel de `synth_05.jpg` avec `209,3`, `199,8`, `246,4` et image
   justificative ;
10. historique, alertes et événements techniques ;
11. dashboard calculé par Django ;
12. quatre sondes de sécurité `PASS` ;
13. responsive mobile 390×844 sans débordement horizontal ;
14. déconnexion et retour à la porte de connexion ;
15. aucune erreur JavaScript de page ;
16. aucune erreur console applicative inattendue ;
17. captures d'écran desktop et mobile générées.

Fichiers de capture locaux :

```text
%TEMP%\opencode\demo-browser-step6.png
%TEMP%\opencode\demo-browser-mobile.png
```

Les `401` observés dans la console sont attendus : ils proviennent de la sonde
de session avant connexion et des deux sondes anonymes exécutées volontairement
à l'étape 10. Le `404` du favicon a été supprimé par l'ajout de
`app/web/app/icon.svg`.

### Correctifs issus du test navigateur

Le test a révélé deux vrais défauts corrigés avant le passage final :

1. **Débordement mobile** : `PageShell` plaçait le contenu principal dans le
   `<header>`, ce qui provoquait une largeur de page de 1877 px sur un écran de
   390 px. Le contenu est maintenant rendu hors du header et le rail d'étapes
   reste dans son conteneur scrollable. Mesure finale : `390 px`.
2. **Délai OCR** : le listener abandonnait à 10 s alors que le service IA
   pouvait attendre Ollama jusqu'à 60 s. `AI_SERVICE_TIMEOUT_SECONDS=75` a été
   ajouté à la configuration du listener. L'OCR synthétique passe désormais,
   y compris après un redémarrage du listener.

## 8. Frontend et build

### Next.js

```powershell
docker compose exec -T web sh -lc 'npm run build'
```

Sortie :

```text
✓ Compiled successfully in 5.7s
✓ Generating static pages (12/12)
```

Routes générées : `/`, `/connexion`, `/demo`, `/icon.svg`, `/docteurs`,
`/machines`, `/monitoring/dashboard`, `/monitoring/surveillance`, `/nurses`,
`/patients`.

### Flutter

```powershell
cd app/mobile
flutter test
flutter analyze
flutter build web --release
```

Résultats :

```text
31 tests, All tests passed!
No issues found!
Built build\web
```

## 9. Configuration Compose

```powershell
docker compose config --quiet
```

Résultat : aucune erreur de configuration.

## 10. Points non validés ou dépendants de l'environnement

| Point | Statut | Commentaire |
|---|---|---|
| Gemini | Échec externe `403 PERMISSION_DENIED` | Repli Ollama utilisé. |
| OCR sur caméra/Raspberry réels | Non testé | Aucun matériel réel connecté. |
| n8n | Non déployé | Webhook critique indisponible, non bloquant pour la mesure. |
| Validation clinique | Non revendiquée | Données synthétiques uniquement. |
| Autres navigateurs | Non couverts | Test E2E sur Chrome/Chromium. |
| Production hospitalière | Non validée | Voir `docs/DEMO_LIMITATIONS.md`. |

## 11. Reproductibilité

Les scripts sont dans `scripts/` et les commandes sont documentées ci-dessus.
Ils nettoient leurs comptes et leurs données de test. Les données de
démonstration `DEMO-01` restent volontairement en base pour être consultées
depuis l'interface.

Ne pas lancer de reset, de suppression de volume ou de nettoyage destructif
sans accord explicite.
