from django.db import models
import uuid
from seances.models import Seance


class VitalReading(models.Model):
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    seance = models.ForeignKey(
        Seance,
        on_delete=models.CASCADE,
        related_name="vital_readings"
    )

    timestamp = models.DateTimeField(auto_now_add=True)

    Debit_sang = models.FloatField(null=True, blank=True)
    Taux_UF = models.FloatField(null=True, blank=True)
    PA = models.FloatField(null=True, blank=True)
    PTM = models.FloatField(null=True, blank=True)
    PV = models.FloatField(null=True, blank=True)
    Volume_UF = models.FloatField(null=True, blank=True)
    Heparine = models.FloatField(null=True, blank=True)


    class Meta:
        db_table = "vital_readings"




class ConversationLog(models.Model):

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    message = models.TextField()

    response = models.TextField(
        null=True,
        blank=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )


    class Meta:
        db_table = "conversation_logs"
class LiveMeasurement(models.Model):

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    seance = models.ForeignKey(
        Seance,
        on_delete=models.CASCADE,
        related_name="readings"
    )

    timestamp = models.DateTimeField(auto_now_add=True)

    Debit_sang = models.FloatField(null=True, blank=True)
    Taux_UF = models.FloatField(null=True, blank=True)
    PA = models.FloatField(null=True, blank=True)
    PTM = models.FloatField(null=True, blank=True)
    PV = models.FloatField(null=True, blank=True)
    Volume_UF = models.FloatField(null=True, blank=True)
    Heparine = models.FloatField(null=True, blank=True)

    image = models.ImageField(upload_to="machine_images/", null=True, blank=True)
    source = models.CharField(max_length=50, default="AI_OCR", null=True, blank=True)
    status_validation = models.CharField(max_length=20, default="VALIDATED", null=True, blank=True)

    # ------------------------------------------------------------------ #
    #  PROVENANCE ET FIABILITÉ (ajouts additifs)                         #
    #                                                                     #
    #  Ces colonnes décrivent COMMENT la mesure a été obtenue et dans     #
    #  quel état de fiabilité elle se trouve. Elles ne modifient aucune   #
    #  valeur mesurée et les lignes existantes restent valides :          #
    #  `message_id` est NULL, `extraction_*` est vide.                    #
    # ------------------------------------------------------------------ #

    # Identifiant du message d'acquisition : permet d'écarter les doublons
    # quand la même publication MQTT est rejouée (reconnexion, QoS 1).
    message_id = models.CharField(
        max_length=128,
        null=True,
        blank=True,
        unique=True,
    )

    # Horodatage de réception côté acquisition, distinct de l'horodatage
    # d'écriture en base.
    received_at = models.DateTimeField(null=True, blank=True)

    # Provenance de l'extraction : quel composant a produit les valeurs.
    extraction_source = models.CharField(max_length=50, null=True, blank=True)
    extraction_model = models.CharField(max_length=100, null=True, blank=True)

    # OK | PARTIAL | NO_DATA | FAILED : ce que l'extraction a réellement
    # produit, indépendamment de la validation des valeurs.
    extraction_status = models.CharField(max_length=20, default="OK", null=True, blank=True)

    # Latence d'inférence mesurée, en millisecondes.
    extraction_latency_ms = models.IntegerField(null=True, blank=True)

    # Statut de validation par champ : {"pa": "OK", "pv": "MISSING", ...}
    field_status = models.JSONField(null=True, blank=True, default=dict)

    # Raisons des rejets, pour troubleshooting (aucune donnée sensible).
    validation_errors = models.JSONField(null=True, blank=True, default=list)

    # Version du jeu de règles de validation appliqué.
    rules_version = models.CharField(max_length=40, null=True, blank=True)

    class Meta:
        db_table = "live_measurements"
        indexes = [
            models.Index(fields=["seance", "timestamp"], name="lm_seance_ts_idx"),
        ]


class PipelineEvent(models.Model):
    """Trace technique d'une étape du pipeline (observabilité).

    Volontairement distincte de `Alerte` : ce sont des événements
    techniques (acquisition, IA, persistance, notification), jamais des
    alertes cliniques sur un patient.
    """

    EVENT_TYPES = [
        ("ACQUISITION", "Acquisition"),
        ("AI", "Analyse IA/OCR"),
        ("VALIDATION", "Validation"),
        ("PERSISTENCE", "Persistance"),
        ("DECISION", "Décision / seuils"),
        ("NOTIFICATION", "Notification"),
        ("SUPERVISION", "Supervision"),
    ]

    SEVERITIES = [
        ("INFO", "Information"),
        ("WARNING", "Avertissement"),
        ("ERROR", "Erreur"),
    ]

    event_type = models.CharField(max_length=20, choices=EVENT_TYPES, db_index=True)
    component = models.CharField(max_length=60, null=True, blank=True)
    severity = models.CharField(max_length=10, choices=SEVERITIES, default="INFO", db_index=True)
    message = models.TextField(null=True, blank=True)

    # Corrélation entre les étapes : même identifiant de bout en bout
    # (acquisition -> IA -> validation -> persistance -> décision).
    correlation_id = models.CharField(max_length=128, null=True, blank=True, db_index=True)

    # Durée de l'étape en millisecondes.
    duration_ms = models.IntegerField(null=True, blank=True)

    # Détails structurés et non sensibles (jamais d'image, jamais de secret).
    details = models.JSONField(null=True, blank=True, default=dict)

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "pipeline_events"
        ordering = ["-created_at"]


class SystemAlert(models.Model):
    """Alerte technique (système), distincte des alertes cliniques.

    Le superviseur met à jour ces lignes : une entrée par composant et par
    code, avec le nombre d'occurrences et les horodatages de première et
    dernière occurrence.
    """

    STATUSES = [
        ("OPEN", "Ouverte"),
        ("ACK", "Acquittée"),
        ("RESOLVED", "Résolue"),
    ]

    component = models.CharField(max_length=60, db_index=True)
    code = models.CharField(max_length=60)
    severity = models.CharField(max_length=10, default="WARNING", db_index=True)
    status = models.CharField(max_length=10, choices=STATUSES, default="OPEN", db_index=True)
    message = models.TextField()
    details = models.JSONField(null=True, blank=True, default=dict)
    occurrences = models.IntegerField(default=1)

    first_seen = models.DateTimeField(auto_now_add=True)
    # `auto_now` (et non `auto_now_add`) : la dernière occurrence doit suivre
    # les mises à jour, pas seulement la création de la ligne.
    last_seen = models.DateTimeField(auto_now=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="resolved_system_alerts",
    )

    class Meta:
        db_table = "system_alerts"
        unique_together = (("component", "code"),)
        ordering = ["-last_seen"]


class TrendAnalysis(models.Model):
    """Résultat d'une analyse de tendance, avec sa fenêtre et sa version.

    Les tendances sont expérimentales : elles décrivent une évolution
    observée dans l'historique, elles ne constituent ni un diagnostic ni un
    score de risque clinique validé.
    """

    STATUSES = [
        ("OK", "Calculable"),
        ("INSUFFICIENT_DATA", "Données insuffisantes"),
    ]

    seance = models.ForeignKey(
        Seance,
        on_delete=models.CASCADE,
        related_name="trend_analyses",
    )
    parameter = models.CharField(max_length=30)
    status = models.CharField(max_length=20, choices=STATUSES, default="OK")
    algorithm_version = models.CharField(max_length=40, default="trend-1")

    window_start = models.DateTimeField(null=True, blank=True)
    window_end = models.DateTimeField(null=True, blank=True)
    sample_count = models.IntegerField(default=0)

    # Résultats chiffrés (pente, delta, taux de variation, dispersion).
    result = models.JSONField(null=True, blank=True, default=dict)

    # Explication lisible de la tendance et des mesures sur lesquelles elle
    # repose.
    explanation = models.TextField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "trend_analyses"
        ordering = ["-created_at"]




class NotificationOutbox(models.Model):
    """Durable delivery state for critical alert webhooks."""

    STATUS_CHOICES = [
        ("PENDING", "Pending"),
        ("RETRYING", "Retrying"),
        ("SENT", "Sent"),
        ("FAILED", "Failed"),
        ("DEAD_LETTER", "Dead letter"),
    ]

    alert = models.ForeignKey(
        "seances.Alert", on_delete=models.CASCADE, related_name="notification_outbox"
    )
    channel = models.CharField(max_length=30, default="n8n")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="PENDING")
    attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField()
    last_error = models.CharField(max_length=120, null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "notification_outbox"
        ordering = ["next_attempt_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["alert", "channel"], name="notification_outbox_alert_channel_uniq"
            )
        ]
        indexes = [models.Index(fields=["status", "next_attempt_at"], name="notif_outbox_status_next_idx")]
class Alerte(models.Model):

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    reading = models.ForeignKey(
        LiveMeasurement,
        on_delete=models.CASCADE,
        related_name="alertes"
    )
    source_alert = models.ForeignKey(
        "seances.Alert",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="measurement_alerts",
    )

    niveau = models.CharField(
        max_length=20
    )

    message = models.TextField()

    parameter = models.CharField(max_length=30, null=True, blank=True)
    measured_value = models.FloatField(null=True, blank=True)
    unit = models.CharField(max_length=20, null=True, blank=True)
    threshold = models.FloatField(null=True, blank=True)
    threshold_type = models.CharField(max_length=20, null=True, blank=True)

    # Cycle de vie de l'alerte.
    STATUS_NEW = "NEW"
    STATUS_ACK = "ACK"
    STATUS_IN_PROGRESS = "IN_PROGRESS"
    STATUS_RESOLVED = "RESOLVED"

    STATUS_CHOICES = [
        (STATUS_NEW, "Nouvelle"),
        (STATUS_ACK, "Acquittée"),
        (STATUS_IN_PROGRESS, "En cours de traitement"),
        (STATUS_RESOLVED, "Résolue"),
    ]

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default=STATUS_NEW
    )

    # Origine de l'alerte : seuils de mesure, tendance, supervision.
    ORIGIN_CHOICES = [
        ("THRESHOLD", "Seuil de mesure"),
        ("TREND", "Tendance"),
        ("SYSTEM", "Système"),
    ]
    origin = models.CharField(max_length=20, choices=ORIGIN_CHOICES, default="THRESHOLD")

    # Traçabilité des actions : qui, quand, pourquoi.
    status_changed_at = models.DateTimeField(null=True, blank=True)
    status_changed_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="monitoring_alert_actions",
    )
    status_note = models.TextField(null=True, blank=True)

    acknowledged_at = models.DateTimeField(null=True, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="resolved_monitoring_alerts",
    )

    # Niveau d'escalade : incrémenté à chaque nouvelle alerte levée alors
    # qu'une alerte antérieure du même paramètre était encore ouverte.
    escalation_level = models.IntegerField(default=0)

    # Clé de déduplication (séance + paramètre + type de seuil).
    dedup_key = models.CharField(max_length=120, null=True, blank=True, db_index=True)


    timestamp = models.DateTimeField(
        auto_now_add=True
    )

    class Meta:
        # `db_table` n'est pas fixé : la table s'appelle `monitoring_alerte`
        # (cf. migration 0004). Fixer un nom ici renommerait la table et
        # casserait la continuité des données existantes.
        indexes = [
            models.Index(fields=["status", "timestamp"], name="alerte_status_ts_idx"),
        ]
        constraints = [
            # Idempotence stricte : une même mesure ne peut pas produire
            # deux alertes miroir pour le même paramètre, même si deux
            # traitements concurrents évaluent la mesure en parallèle. Le
            # contrôle applicatif (``deja_mirror``) reste en place pour un
            # message explicite ; cette contrainte est le filet de sécurité
            # au niveau base de données.
            #
            # Les alertes héritées dont `parameter` est NULL (anciennes
            # alertes génériques) sont exclues : elles ne portent pas de
            # paramètre et ne peuvent pas être dédupliquées de façon fiable.
            models.UniqueConstraint(
                fields=["reading", "parameter"],
                condition=models.Q(parameter__isnull=False),
                name="alerte_reading_parameter_uniq",
            ),
        ]
