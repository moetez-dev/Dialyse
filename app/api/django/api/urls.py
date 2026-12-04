from django.urls import path
from . import demo_views, views

app_name = "api"

urlpatterns = [
    # Auth
    path("login/", views.mobile_login, name="mobile_login"),
    path("logout/", views.mobile_logout, name="mobile_logout"),
    path("profile/", views.api_profile, name="api_profile"),

    # Patients
    path("patients/", views.api_patients, name="api_patients"),
    path("patients/<int:patient_id>/", views.api_patient_detail, name="api_patient_detail"),

    # Machines
    path("machines/", views.api_machines, name="api_machines"),
    path("machines/<int:machine_id>/", views.api_machine_detail, name="api_machine_detail"),

    # Sessions / Seances
    path("sessions/", views.api_sessions, name="api_sessions"),
    path("sessions/<uuid:session_id>/", views.api_session_detail, name="api_session_detail"),
    path("sessions/<uuid:session_id>/start/", views.api_session_start, name="api_session_start"),
    path("sessions/<uuid:session_id>/end/", views.api_session_end, name="api_session_end"),
    path("sessions/<uuid:session_id>/cancel/", views.api_session_cancel, name="api_session_cancel"),
    path("sessions/<uuid:session_id>/trends/", views.api_session_trends, name="api_session_trends"),

    # Alerts
    path("alerts/", views.api_alerts, name="api_alerts"),
    path("alerts/<str:alert_id>/", views.api_alert_detail, name="api_alert_detail"),
    path("alerts/<str:alert_id>/ack/", views.api_alert_ack, name="api_alert_ack"),
    path("alerts/<str:alert_id>/start/", views.api_alert_start, name="api_alert_start"),
    path("alerts/<str:alert_id>/resolve/", views.api_alert_resolve, name="api_alert_resolve"),
    path("alerts/<str:alert_id>/explain/", views.api_alert_explain, name="api_alert_explain"),

    # Staff
    path("doctors/", views.api_doctors, name="api_doctors"),
    path("doctors/<int:doctor_id>/", views.api_doctor_detail, name="api_doctor_detail"),
    path("nurses/", views.api_nurses, name="api_nurses"),
    path("nurses/<int:nurse_id>/", views.api_nurse_detail, name="api_nurse_detail"),

    # Dashboard
    path("dashboard/", views.api_dashboard, name="api_dashboard"),

    # Raspberry Pi & Edge Pipeline
    path("seance/debit/", views.api_seance_debit, name="api_seance_debit"),
    path("push/", views.push_measurement, name="push_measurement"),
    path("ai/analyze/", views.api_ai_analyze, name="api_ai_analyze"),

    # Monitoring
    path("real-monitoring/", views.real_monitoring, name="real_monitoring"),
    path("monitoring/live/", views.api_monitoring_live, name="api_monitoring_live"),
    path("monitoring/", views.api_monitoring, name="api_monitoring"),

    # Supervision technique (distincte des alertes cliniques)
    path("supervisor/health/", views.api_supervisor_health, name="api_supervisor_health"),
    path("system-alerts/", views.api_system_alerts, name="api_system_alerts"),
    path("system-alerts/<int:alert_id>/ack/", views.api_system_alert_ack, name="api_system_alert_ack"),

    # Six agents de surveillance (découverte, santé, exécution encadrée)
    path("agents/", views.api_agents, name="api_agents"),
    path("agents/<str:name>/run/", views.api_agent_run, name="api_agent_run"),

    # AI Agents & Workflows (n8n integration)
    path("agent/resume-seance/", views.api_agent_resume_seance, name="api_agent_resume_seance"),
    path("agent/superadmin/", views.api_agent_superadmin, name="api_agent_superadmin"),

    # Démonstration guidée : environnement isolé, scénarios MQTT contrôlés.
    path("demo/environment/", demo_views.demo_environment, name="demo_environment"),
    path("demo/overview/", demo_views.demo_overview, name="demo_overview"),
    path("demo/telemetry/", demo_views.demo_telemetry, name="demo_telemetry"),
    path("demo/image/", demo_views.demo_image, name="demo_image"),
    path("demo/image/synthetic/", demo_views.demo_image_synthetic, name="demo_image_synthetic"),
    path("demo/runs/<str:run_id>/", demo_views.demo_run, name="demo_run"),
    path("demo/history/", demo_views.demo_history, name="demo_history"),
]

