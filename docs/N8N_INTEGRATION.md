# Intégration locale n8n — risques critiques

Cette intégration reçoit les alertes critiques déjà validées par Django. Elle
ne remplace ni les seuils déterministes, ni l'interface d'alertes, ni un
dispositif clinique validé. Les payloads de test de ce dépôt sont synthétiques.

## Préparer le secret persistant

Le secret n8n est séparé du `.env` Django pour ne pas le transmettre à l'API
ou au listener.

```powershell
if (-not (Test-Path .env.n8n)) { Copy-Item .env.n8n.example .env.n8n }
python -c "import secrets; print(secrets.token_hex(32))"
```

Copier la valeur générée dans `N8N_ENCRYPTION_KEY` de `.env.n8n`. Ne pas
remplacer un fichier existant : changer cette clé empêche n8n de déchiffrer
les identifiants déjà enregistrés. Ne pas committer ce fichier. Conserver
cette clé avec le volume `n8n-data` dans toute sauvegarde.

## Démarrer et importer le workflow

```powershell
docker compose up -d n8n
docker compose ps n8n
docker compose exec -T n8n n8n import:workflow --input=/opt/n8n/workflows/dialysis-critical-risk.json
docker compose exec -T n8n n8n publish:workflow --id=55fe53c4-cb7c-43dc-b363-2212284527b4
docker compose up -d api listener notification-worker
```

L'éditeur est disponible sur <http://localhost:5678>. Le port hôte est lié à
`127.0.0.1` seulement; l'API, le listener et le worker appellent le webhook
par le DNS Docker `n8n`. Le profil de production garde le port local et exige
un proxy HTTPS avant toute exposition de l'éditeur.

Au premier accès, n8n demande la création d'un compte propriétaire local.
Utiliser un mot de passe dédié et le conserver hors du dépôt.

Le workflow `dialysis-critical-risk` valide les champs du contrat, n'accepte
que les alertes `HIGH` marquées critiques, répond avec HTTP 400 en cas de
payload invalide, HTTP 422 pour une alerte non critique, HTTP 202 à la première
acceptation et HTTP 200 pour un doublon. Les identifiants d'alertes traités
et leur horodatage sont conservés dans une table n8n persistante pendant
30 jours; aucune donnée patient n'est enregistrée dans cette table.
Les exécutions de production sont sérialisées localement pour empêcher une
course entre le test d'existence et l'insertion de la clé.
L'historique d'exécution n8n n'enregistre pas les payloads;
la traçabilité technique durable (identifiant d'alerte, tentative et résultat)
reste dans l'outbox et `PipelineEvent` Django.

## Vérification synthétique

Après activation du workflow :

```powershell
python scripts/qa_n8n_integration.py
docker compose exec -T api python manage.py test monitoring.test_n8n_integration
```

Le premier test vérifie les réponses aux payloads invalide, non critique,
valide puis dupliqué. Le second est opt-in et utilise une base de test Django
avec une mesure OCR synthétique pour traverser l'analyseur d'alertes, l'outbox
et le workflow actif. Il ne lit aucun matériel ni donnée clinique.
Pour l'exécuter sur un environnement où n8n est démarré :

```powershell
docker compose exec -T -e RUN_N8N_INTEGRATION_TESTS=1 api python manage.py test monitoring.test_n8n_integration
```

Le worker `notification-worker` relit l'outbox toutes les 10 secondes. Les
échecs de connexion ne suppriment pas les alertes et réutilisent les tentatives
bornées avec backoff existantes; l'identifiant stable d'alerte sert aussi de
clé d'idempotence.

## Limites opérationnelles

- Cette version valide, déduplique et trace la réception d'une alerte. Aucun
  canal externe (courriel, SMS ou astreinte) n'est configuré; il faut l'ajouter
  dans n8n avec des identifiants fournis par l'organisation avant d'affirmer
  qu'un opérateur reçoit une notification.
- Les données simulées et les origines non attestées restent exclues du
  déclenchement clinique par Django. Le test d'intégration utilise uniquement
  des données synthétiques dans la base temporaire du runner Django.
- Aucun profil de production ni secret de production n'est démarré ou inventé
  dans cette intégration locale.
