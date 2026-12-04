# Rapport final — démonstration interactive PFA-Dialyse

## 1. Verdict

**PASS — pour la démonstration logicielle interactive**, avec les limites
externes documentées ci-dessous.

Ce verdict signifie que le parcours `/demo/`, les appels backend, l'isolation
des données de démonstration, les contrôles de rôle, le pipeline MQTT, l'OCR sur
image synthétique, les alertes, l'historique, le dashboard, le responsive et les
builds ont été exécutés et vérifiés.

Il ne signifie pas que le projet est validé cliniquement, certifié ou prêt pour
une production hospitalière. Ces points ne sont pas revendiqués.

## 2. Tableau PASS/FAIL

| Élément | Verdict | Preuve |
|---|---|---|
| Accueil et route `/demo/` | **PASS** | Navigation navigateur réelle, 10 étapes. |
| Connexion réelle et rôle | **PASS** | Session Django, rôle Admin lu par l'API. |
| Isolation `DEMO-01` / patient simulé | **PASS** | Préparation idempotente, sources `DEMO_*`. |
| Machines et séance | **PASS** | Machine et patient affichés depuis la base. |
| Télémétrie normale | **PASS** | `PA=120` et `Qb=260` persistés puis relus. |
| Alerte critique | **PASS** | `PA=240` persistée, alerte réelle ou alerte ouverte en cooldown. |
| OCR `synth_05.jpg` | **PASS** | `209,3 / 199,8 / 246,4 / 1036,3` relus en base. |
| Upload JPEG/PNG | **PASS** | Endpoint validé par tests backend et QA. |
| MQTT et déduplication | **PASS** | Scénario E2E 11/11, doublon non dupliqué. |
| Rôles et refus d'accès | **PASS** | Anonyme 401, technicien 403, rôle clinique autorisé. |
| Historique et dashboard | **PASS** | Données calculées côté Django. |
| Responsive mobile 390×844 | **PASS** | Aucun débordement, largeur finale 390 px. |
| Tests Django | **PASS** | 289 tests OK. |
| QA HTTP de démonstration | **PASS** | 72/72. |
| Sonde HTTP de sécurité | **PASS** | 20/20. |
| Test navigateur | **PASS** | 17/17. |
| Flutter tests/analyze/build | **PASS** | 31 tests, aucun problème, build web OK. |
| Build Next.js | **PASS** | Compilation et 12 pages statiques. |
| Validation clinique | **NON APPLICABLE** | Données synthétiques, aucun patient réel. |
| Gemini en production | **ÉCHEC EXTERNE** | `403 PERMISSION_DENIED` de facturation ; repli Ollama. |
| n8n | **NON DÉPLOYÉ** | Limite explicite, non bloquante pour la mesure. |
| Caméra / Raspberry réels | **NON TESTÉ** | Matériel absent, hors périmètre de cette démonstration. |

## 3. Preuves principales

### Backend

```text
Ran 289 tests in 66.039s
OK
System check identified no issues (0 silenced).
```

### QA HTTP/API

```text
RESULT: 72/72 contrôles passés, 0 échec(s), 11.8s
```

### Sécurité HTTP

```text
SONDE HTTP : 20/20 contrôles réussis
```

### Pile MQTT/base

```text
E2E PILE DOCKER : 11/11 contrôles réussis
```

### Navigateur

```text
RESULT: 17 contrôles navigateur passés
```

### Build

```text
Next.js : ✓ Compiled successfully
Flutter : All tests passed! / No issues found! / Built build\web
Compose : configuration valide
```

## 4. Défauts trouvés et corrigés pendant la vérification

1. **Contenu principal injecté dans le header** : provoquait un débordement de
   1877 px sur mobile. Correction de `PageShell`, contenu rendu hors du header.
2. **Rail d'étapes mobile** : largeur minimale non contenue. Ajout de
   `min-w-0` / `max-w-full` pour laisser le scroll horizontal interne agir.
3. **Timeout OCR incohérent** : le listener abandonnait à 10 s alors que le
   service IA pouvait attendre Ollama 60 s. Ajout de
   `AI_SERVICE_TIMEOUT_SECONDS=75`.
4. **Favicon manquant** : `404` dans la console. Ajout de
   `app/web/app/icon.svg`.
5. **Mot de passe codé en dur dans la sonde QA** : remplacé par un mot de passe
   généré à l'exécution, jamais publié.

## 5. Limites assumées

- Gemini est bloqué par la facturation du projet dans l'environnement observé.
  Le repli Ollama local fonctionne sur l'image synthétique.
- n8n n'est pas déployé ; le webhook critique peut être indisponible.
- Aucune caméra, aucun Raspberry Pi et aucun générateur de dialyse réel ne sont
  connectés.
- Les seuils cliniques n'ont pas été modifiés.
- Aucun patient réel n'est utilisé.
- La démonstration ne constitue pas une validation clinique ou réglementaire.
- Le mode de démonstration partage la base et les services du projet ; il ne
  crée pas une infrastructure isolée complète.

## 6. État des données et du dépôt

- Environnement de démonstration conservé : `DEMO-01`, patient
  `DÉMONSTRATION`, séance active.
- Les mesures, alertes et événements de démonstration restent en base pour la
  consultation.
- Les comptes temporaires des tests ont été supprimés.
- Aucun reset, aucune suppression de volume, aucune migration destructive et
  aucun nettoyage de données n'ont été exécutés.
- Les modifications ne sont ni commitées ni poussées.
- La sauvegarde de base existante reste disponible.

## 7. Livrables

- `docs/INTERACTIVE_DEMO_GUIDE.md`
- `docs/DEMO_TEST_REPORT.md`
- `docs/DEMO_ARCHITECTURE.md`
- `docs/DEMO_LIMITATIONS.md`
- `docs/DEMO_FINAL_REPORT.md` (ce document)

## 8. Conclusion

La démonstration interactive est fonctionnelle de bout en bout sur les données
synthétiques et les services locaux. Elle montre le parcours complet, les
contrôles d'accès, la traçabilité, le pipeline MQTT/IA et le comportement en cas
de cooldown ou d'erreur.

Le verdict est **PASS pour la démonstration logicielle**. Toute affirmation de
validation clinique, de conformité réglementaire ou de sécurité de production
serait hors de ce qui a été testé et doit être évitée.
