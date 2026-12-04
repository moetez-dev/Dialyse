"""
seances/services.py
-------------------
Service de génération automatique du résumé de séance et du rapport de séance (HTML & RapportSeance DB).
"""

import json
import logging
from django.conf import settings
from django.template.loader import render_to_string
from django.utils import timezone
from seances.models import Seance, RapportSeance
from monitoring.models import LiveMeasurement
from monitoring.ai_service import AI_DISCLAIMER
from monitoring.provenance import est_alerte_clinique, provenance_alerte

import ai_provider

logger = logging.getLogger(__name__)


def generate_session_summary_and_report(seance_id):
    """
    Calcule les statistiques de la séance, invoque l'IA pour générer le résumé,
    et enregistre/met à jour le modèle RapportSeance.
    """
    seance = Seance.objects.select_related("patient", "machine").get(id=seance_id)
    readings = LiveMeasurement.objects.filter(seance=seance).order_by("timestamp")
    alerts = seance.alerts.all().order_by("timestamp")

    readings_count = readings.count()
    nb_alertes = alerts.count()
    nb_critiques = alerts.filter(danger_level="HIGH").count()

    # Calcul des min, max, moyennes
    def calc_stats(field):
        vals = [getattr(r, field) for r in readings if getattr(r, field) is not None]
        if not vals:
            return {"min": None, "max": None, "avg": None}
        return {
            "min": round(min(vals), 1),
            "max": round(max(vals), 1),
            "avg": round(sum(vals) / len(vals), 1),
        }

    stats = {
        "qb": calc_stats("Debit_sang"),
        "pa": calc_stats("PA"),
        "pv": calc_stats("PV"),
        "ptm": calc_stats("PTM"),
        "uf_rate": calc_stats("Taux_UF"),
        "uf_volume": calc_stats("Volume_UF"),
        "heparin": calc_stats("Heparine"),
    }

    # Prompt LLM pour le résumé de séance.
    #
    # Confidentialité : ce prompt part vers un fournisseur IA (Gemini API,
    # potentiellement externe). AUCUNE identité patient n'y figure : la
    # séance est référencée par son identifiant technique et seules des
    # mesures agrégées sont transmises.
    prompt = f"""
Vous êtes un assistant IA médical spécialisé en hémodialyse.
Analyse les données agrégées de la séance {seance.id} (aucune identité patient) :
- Durée: {seance.duration}h
- Mesures enregistrées: {readings_count}
- Alertes: {nb_alertes} (dont {nb_critiques} critiques)
- Stats: Qb moyen={stats['qb']['avg']} mL/min, PA moyenne={stats['pa']['avg']} mmHg, PV moyenne={stats['pv']['avg']} mmHg, PTM moyenne={stats['ptm']['avg']} mmHg.

Retournez UNIQUEMENT un JSON valide avec ce format exact:
{{
  "resume_court": "synthèse concise de 2 phrases",
  "qualite_seance": "normale" ou "difficile",
  "points_attention": ["point 1", "point 2"],
  "resume_complet": "analyse médicale détaillée"
}}
"""

    summary_ai = None
    summary_provider = None
    result = ai_provider.generate_json(
        prompt,
        schema=ai_provider.SESSION_SUMMARY_SCHEMA,
        temperature=0.0,
        ollama_url=getattr(settings, "OLLAMA_CHAT_URL", None),
        ollama_model=getattr(settings, "OLLAMA_MODEL", None),
        ollama_timeout=float(getattr(settings, "OLLAMA_TIMEOUT_SECONDS", 60)),
    )
    if result.ok and isinstance(result.data, dict):
        summary_ai = result.data
        summary_provider = result.provider
    else:
        logger.warning(
            "Résumé IA indisponible (%s) : repli déterministe.",
            result.error_code or result.error,
        )

    # Fallback si l'IA n'a pas répondu
    if not summary_ai or not isinstance(summary_ai, dict) or "resume_court" not in summary_ai:
        qualite_default = "difficile" if nb_critiques > 0 else "normale"
        attention_points = [a.message for a in alerts[:5]]
        if not attention_points:
            attention_points = ["Paramètres stables durant toute la séance."]

        summary_ai = {
            "resume_court": f"Séance d'hémodialyse de {seance.duration}h réalisée le {seance.session_date}. {readings_count} mesures enregistrées avec {nb_alertes} alerte(s).",
            "qualite_seance": qualite_default,
            "points_attention": attention_points,
            "resume_complet": f"La séance s'est déroulée avec un débit sanguin moyen de {stats['qb']['avg'] or 0} mL/min, une pression artérielle moyenne de {stats['pa']['avg'] or 0} mmHg et une PTM moyenne de {stats['ptm']['avg'] or 0} mmHg. {nb_alertes} évènement(s) ont été notés.",
        }

    summary_source = "modele_ia" if summary_provider else "repli_automatique"
    if isinstance(summary_ai, dict):
        # Traçabilité : le lecteur du rapport doit savoir si la synthèse
        # vient d'un modèle ou du repli déterministe.
        summary_ai["ai_generated"] = summary_provider is not None
        summary_ai["provider"] = summary_provider
        summary_ai["disclaimer"] = AI_DISCLAIMER

    qualite_final = str(summary_ai.get("qualite_seance", "normale")).lower()
    if qualite_final not in ["normale", "difficile"]:
        qualite_final = "difficile" if nb_critiques > 0 else "normale"

    # Pré-séance et Post-séance
    pre = getattr(seance, "pre_measurements", None)
    post = getattr(seance, "post_measurements", None)

    poids_perdu = None
    if pre is not None and post is not None:
        poids_avant = getattr(pre, "weight", None)
        poids_apres = getattr(post, "weight", None)
        if poids_avant is not None and poids_apres is not None:
            poids_perdu = round(float(poids_avant) - float(poids_apres), 2)

    chart_data = []
    for r in readings:
        chart_data.append({
            "time": r.timestamp.strftime("%H:%M") if r.timestamp else "",
            "qb": r.Debit_sang,
            "pa": r.PA,
            "pv": r.PV,
            "ptm": r.PTM,
            "uf_rate": r.Taux_UF,
            "uf_volume": r.Volume_UF,
            "heparin": r.Heparine,
        })

    alerts_list = []
    for a in alerts:
        source, simulated = provenance_alerte(a)
        alerts_list.append({
            "message": a.message,
            "danger_level": a.danger_level,
            "timestamp": a.timestamp.strftime("%H:%M") if a.timestamp else "",
            "source": source,
            "is_simulated": simulated,
            "is_clinical": est_alerte_clinique(source, simulated),
        })

    context = {
        "seance": seance,
        "patient": seance.patient,
        "machine": seance.machine,
        "pre": pre,
        "post": post,
        "poids_perdu": poids_perdu,
        "chart_data": json.dumps(chart_data),
        "alerts_json": json.dumps(alerts_list),
        "readings_count": readings_count,
        "nb_alertes": nb_alertes,
        "nb_critiques": nb_critiques,
        "qualite": qualite_final,
        "summary_ai": summary_ai,
        "summary_source": summary_source,
        "stats": stats,
    }

    html_content = render_to_string("rapport_seance.html", context)
    filename = f"seance_{seance.session_date}_{seance.patient.last_name}.html"

    rapport, _ = RapportSeance.objects.update_or_create(
        seance=seance,
        defaults={
            "nom_fichier": filename,
            "contenu_html": html_content,
            "qualite_seance": qualite_final,
        },
    )

    print(f"[REPORT GENERATED] RapportSeance {rapport.id} saved for Seance {seance.id}")

    return {
        "summary": summary_ai,
        "summary_source": summary_source,
        "stats": stats,
        "poids_perdu": poids_perdu,
        "rapport_id": str(rapport.id),
        "filename": filename,
        "summary_provider": summary_provider,
    }
