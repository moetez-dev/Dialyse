# Limites de la démonstration interactive PFA-Dialyse

## 1. Portée exacte

Cette démonstration est une démonstration logicielle et technique. Elle montre
que le parcours web, l'authentification, la publication MQTT, le listener, le
service IA, la validation, les alertes et la lecture en base fonctionnent
ensemble sur un environnement de test.

Elle ne constitue pas :

- une validation clinique ;
- une validation réglementaire ou un marquage CE ;
- une preuve d'efficacité médicale ;
- un test sur un générateur de dialyse réel ;
- un test avec des patients réels ;
- une validation de sécurité d'un déploiement hospitalier.

## 2. Données utilisées

Toutes les données du parcours sont explicitement marquées :

- machine `DEMO-01` ;
- patient `Patient DÉMONSTRATION` ;
- séance avec libellé de démonstration ;
- mesures `demo-telemetry-*` ou `demo-image-*` ;
- sources `DEMO_*` ou sources d'extraction documentées.

Aucun patient réel n'est créé, importé ou utilisé. L'image de référence
`data/evaluation/synthetic/synth_05.jpg` est une image synthétique dont la
vérité terrain est :

| Paramètre | Vérité terrain |
|---|---|
| PA | 209,3 |
| PV | 199,8 |
| Qb | 246,4 |
| UF_rate | 1036,3 |

Ces valeurs servent à contrôler la lecture OCR, pas à servir de valeurs
cliniques de référence.

## 3. OCR et intelligence artificielle

- Gemini est le fournisseur principal prévu, mais il est actuellement bloqué
  par une erreur de facturation `403 PERMISSION_DENIED` dans l'environnement de
  test observé.
- Le repli Ollama local (`qwen2.5vl:3b`) a été utilisé avec succès sur l'image
  synthétique.
- Un démarrage à froid d'Ollama peut être long. Le listener attend jusqu'à
  75 secondes et l'interface jusqu'à 120 secondes. Malgré ces délais, une
  indisponibilité du modèle reste possible.
- Une extraction en échec ne produit aucune valeur : la mesure de traçabilité
  est conservée avec un statut d'échec. L'interface ne remplace jamais une
  valeur manquante par la vérité terrain.
- L'OCR n'est pas validé sur une caméra réelle, un écran de générateur réel,
  des reflets, une luminosité variable ou un flux vidéo continu.
- Aucun Raspberry Pi et aucune caméra physique ne sont utilisés dans cette
  démonstration.
- L'IA ne décide jamais d'une conduite clinique. Les seuils et les alertes sont
  déterministes.

## 4. Alertes et cooldown

Le cooldown est de 15 minutes par séance et par paramètre. Pendant cette
période, une nouvelle alerte strictement équivalente n'est pas créée. Une
aggravation de gravité peut créer une escalade. L'interface affiche l'alerte
déjà ouverte pour ne pas laisser croire à une absence d'alerte.

Conséquences pour une démonstration :

- deux clics critiques consécutifs ne produisent pas nécessairement deux
  alertes ;
- un scénario OCR qui recoupe un paramètre déjà en alerte peut ne pas créer de
  doublon ;
- les preuves de création d'alerte doivent inclure l'horodatage et le statut de
  l'alerte existante.

## 5. Intégrations non déployées

- **n8n** n'est pas déployé. Le webhook de risque critique peut échouer avec
  une erreur de connexion. Cela n'empêche ni la persistance de la mesure ni la
  création de l'alerte locale.
- Aucun flow n8n n'est fourni comme preuve d'exécution dans cette démonstration.
- Aucun appareil médical, automate de dialyse ou capteur certifié n'est
  connecté.
- Aucun broker MQTT de production ni aucune authentification industrielle
  complète ne sont validés.

## 6. Environnement local

- La pile est exécutée localement avec Docker Compose.
- Le port MQTT standard `1883` peut être occupé sur l'hôte ; un override local
  publie alors `11883` et `19001`. Cela ne change pas la topologie interne.
- Les performances observées (latence OCR, délai de traitement) dépendent de la
  machine hôte et du modèle local.
- Le parcours web est testé dans Chrome/Chromium. Les autres navigateurs ne
  sont pas couverts par le test automatisé.
- Le mode démonstration réutilise la base et les services existants ; il ne
  crée pas une instance isolée complète.

## 7. Sécurité

Les contrôles couvrent l'authentification, le rôle clinique, le refus anonyme,
l'absence de topic fourni par le client et l'absence de secret dans les
réponses. Ils ne remplacent pas :

- un audit de sécurité applicative complet ;
- une gestion centralisée des secrets ;
- une rotation de clés ;
- une politique de mot de passe et de session adaptée à la production ;
- une protection réseau, un reverse proxy durci et une supervision d'incident.

Le compte local de démonstration doit être créé hors dépôt, avec un mot de
passe non publié. Aucun mot de passe n'est fourni dans ce document.

## 8. Limites fonctionnelles du parcours

- Le parcours suit un scénario guidé ; il ne remplace pas l'usage clinique
  complet de l'application.
- Le mode démonstration utilise un seul environnement `DEMO-01`, une seule
  séance active et un seul patient simulé.
- La reprise après erreur réseau n'est pas une reprise transactionnelle
  distribuée : elle s'appuie sur les runs, les événements et la déduplication
  par `message_id`.
- Les données de démonstration restent en base après la démonstration. Il ne
  faut pas les supprimer sans accord explicite.
- Le tableau de bord et l'historique sont limités aux données accessibles par
  l'API et par le rôle courant.

## 9. Conclusion sur l'usage

La démonstration est adaptée pour montrer un parcours logiciel de bout en bout,
des contrôles de rôle, la traçabilité et le comportement en cas d'erreur. Elle
ne doit pas être présentée comme une preuve de sécurité clinique, de performance
médicale ou de conformité réglementaire.
