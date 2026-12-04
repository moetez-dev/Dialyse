from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("monitoring", "0009_alter_systemalert_last_seen"),
        ("seances", "0004_alert_acknowledged_at_alert_escalation_level_and_more"),
    ]

    operations = [
        migrations.CreateModel(
            name="NotificationOutbox",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("channel", models.CharField(default="n8n", max_length=30)),
                ("status", models.CharField(choices=[("PENDING", "Pending"), ("RETRYING", "Retrying"), ("SENT", "Sent"), ("FAILED", "Failed"), ("DEAD_LETTER", "Dead letter")], default="PENDING", max_length=20)),
                ("attempts", models.PositiveIntegerField(default=0)),
                ("next_attempt_at", models.DateTimeField()),
                ("last_error", models.CharField(blank=True, max_length=120, null=True)),
                ("sent_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("alert", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="notification_outbox", to="seances.alert")),
            ],
            options={"db_table": "notification_outbox", "ordering": ["next_attempt_at", "id"]},
        ),
        migrations.AddConstraint(
            model_name="notificationoutbox",
            constraint=models.UniqueConstraint(fields=("alert", "channel"), name="notification_outbox_alert_channel_uniq"),
        ),
        migrations.AddIndex(
            model_name="notificationoutbox",
            index=models.Index(fields=["status", "next_attempt_at"], name="notif_outbox_status_next_idx"),
        ),
    ]
