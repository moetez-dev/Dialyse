"""
monitoring/agents/alert_analysis.py
-----------------------------------
Agent 3 — AlertAnalysisAgent.

Rôle : expliquer une alerte DÉJÀ calculée de façon déterministe, en français
et en arabe, avec une traçabilité des faits utilisés.

Le modèle génératif ne décide de rien : il reformule les faits persistés
(paramètre, valeur, seuil, gravité). En cas d'indisponibilité de tous les
fournisseurs IA, un repli déterministe bilingue est produit à partir des
mêmes faits — aucune valeur n'est inventée et aucune consigne thérapeutique
n'est générée.

La guidance déterministe existante (`build_alert_guidance`) reste toujours
présente dans la sortie : c'est la référence opposable.
"""

from monitoring.agents.base import (
    STATUS_DEGRADED,
    STATUS_OK,
    STATUS_SKIPPED,
    BaseAgent,
)

# Libellés arabes des paramètres suivis (traduction des libellés existants,
# aucune interprétation clinique ajoutée).
PARAMETER_LABELS_AR = {
    "Debit_sang": "تدفق الدم",
    "PA": "الضغط الشرياني",
    "PV": "الضغط الوريدي",
    "PTM": "الضغط عبر الغشاء",
    "Taux_UF": "معدل الترشيح الفائق",
    "Volume_UF": "حجم الترشيح الفائق",
    "Heparine": "الهيبارين",
}

SEVERITY_LABELS_AR = {
    "HIGH": "حرج",
    "RED": "حرج",
    "CRITIQUE": "حرج",
    "CRITICAL": "حرج",
    "MEDIUM": "تنبيه",
    "YELLOW": "تنبيه",
    "WARNING": "تنبيه",
    "LOW": "منخفض",
}

DISCLAIMER_AR = (
    "تحليل أنتجته أداة ذكاء اصطناعي تجريبية — مساعدة على القرار فقط، "
    "ولا يعوض الحكم الطبي."
)


def _resolve_alert(alert=None, alert_id=None):
    """Retrouve une alerte (miroir monitoring ou alerte de séance)."""
    from monitoring.models import Alerte
    from seances.models import Alert as SeanceAlert

    if alert is not None:
        return alert, type(alert).__name__

    if not alert_id:
        raise ValueError("alert_id manquant")

    try:
        return (
            Alerte.objects.select_related(
                "reading__seance__patient", "reading__seance__machine", "source_alert"
            ).get(id=alert_id),
            "Alerte",
        )
    except Exception:
        pass

    # Les alertes de séance portent l'identifiant entier ; leurs valeurs
    # structurées sont sur l'alerte miroir liée.
    try:
        seance_alert = SeanceAlert.objects.get(id=int(alert_id))
    except Exception as exc:
        raise LookupError(f"Alerte introuvable ({type(exc).__name__})") from exc
    return seance_alert, "SeanceAlert"


def _alert_fields(alert):
    """Extrait les faits structurés, quel que soit le modèle d'alerte."""
    from monitoring.ai_service import build_alert_guidance

    parameter = getattr(alert, "parameter", None)
    severity = getattr(alert, "niveau", None) or getattr(alert, "danger_level", None)
    measured_value = getattr(alert, "measured_value", None)
    unit = getattr(alert, "unit", None)
    threshold = getattr(alert, "threshold", None)
    threshold_type = getattr(alert, "threshold_type", None)
    message = getattr(alert, "message", "") or ""

    # Alerte de séance : reprendre les valeurs de son miroir le plus récent.
    if parameter is None:
        source_id = getattr(alert, "id", None)
        if source_id is not None:
            try:
                from monitoring.models import Alerte

                mirror = (
                    Alerte.objects.filter(source_alert_id=source_id)
                    .order_by("-timestamp")
                    .first()
                )
            except Exception:
                mirror = None
            if mirror is not None:
                parameter = mirror.parameter
                measured_value = mirror.measured_value
                unit = mirror.unit
                threshold = mirror.threshold
                threshold_type = mirror.threshold_type
                if not severity:
                    severity = mirror.niveau

    if severity is None and getattr(alert, "alert_type", None):
        severity = getattr(alert, "alert_type")

    guidance = build_alert_guidance(
        parameter=parameter,
        severity=severity,
        measured_value=measured_value,
        unit=unit,
        threshold=threshold,
        threshold_type=threshold_type,
    )
    return {
        "parameter": parameter,
        "severity": severity,
        "measured_value": measured_value,
        "unit": unit,
        "threshold": threshold,
        "threshold_type": threshold_type,
        "facts": message,
        "guidance": guidance,
    }


def _deterministic_bilingual(fields):
    """Repli bilingue construit uniquement à partir des faits persistés."""
    guidance = fields["guidance"]
    parameter = fields["parameter"]
    severity = (fields["severity"] or "").upper()
    measured = fields["measured_value"]
    unit = fields["unit"] or ""
    threshold = fields["threshold"]

    fr = {
        "fait_mesure": guidance.get("cause") or "Aucune valeur mesurée exploitable.",
        "incertitudes": [
            "Explication déterministe : aucun modèle IA n'a répondu.",
            "La lecture OCR et le seuil configuré doivent être confirmés par l'équipe.",
        ],
        "suggestions": list(guidance.get("recommendations") or [])[:5],
    }

    label_ar = PARAMETER_LABELS_AR.get(parameter, parameter or "مَعلمة غير محددة")
    severity_ar = SEVERITY_LABELS_AR.get(severity, severity or "غير محددة")
    if measured is not None and threshold is not None:
        fait_ar = (
            f"قياس {label_ar}: {measured} {unit}، تجاوز العتبة {threshold} {unit} "
            f"({fields['threshold_type'] or 'نوع عتبة غير محدد'}). الشدة: {severity_ar}."
        )
    elif measured is not None:
        fait_ar = f"قياس {label_ar}: {measured} {unit}. الشدة: {severity_ar}."
    else:
        fait_ar = (
            f"تنبيه على {label_ar} دون قيمة مقاسة قابلة للاستعمال. "
            "لا يمكن ربط أي نصيحة موثوقة بهذا التنبيه."
        )

    ar = {
        "fait_mesure": fait_ar,
        "incertitudes": [
            "شرح حتمي: لم يستجب أي نموذج ذكاء اصطناعي.",
            "يجب على الفريق التحقق من قراءة OCR ومن العتبة المضبوطة.",
            "هذا تنبيه آلي وليس تشخيصاً طبياً.",
        ],
        "suggestions": [
            f"التحقق من قراءة {label_ar} ووحدتها في بيانات الآلة.",
            "مقارنة القياس بالعتبة المضبوطة لهذه الجلسة.",
            "تطبيق البروتوكول المحلي المعتمد؛ هذه التحققات تحتاج مصادقة طبية.",
        ],
    }
    return fr, ar


class AlertAnalysisAgent(BaseAgent):
    name = "alert_analysis"
    label = "Analyse des alertes"
    description = (
        "Explique une alerte déterministe en français et en arabe, distingue "
        "les faits mesurés des incertitudes et propose des vérifications."
    )
    version = "1.0.0"
    requires = ("monitoring.ai_service", "monitoring.models")

    def execute(self, *, correlation_id=None, alert=None, alert_id=None, use_ai=True, **kwargs):
        from monitoring.ai_service import AI_DISCLAIMER, explain_alert_bilingual

        try:
            resolved, kind = _resolve_alert(alert=alert, alert_id=alert_id)
        except (LookupError, ValueError) as exc:
            return self.result(
                correlation_id=correlation_id,
                status=STATUS_SKIPPED,
                output={"alert_id": str(alert_id or ""), "fr": {}, "ar": {}},
                warnings=[str(exc)],
                error=str(exc),
                error_code="alert_not_found",
            )

        fields = _alert_fields(resolved)
        fallback_fr, fallback_ar = _deterministic_bilingual(fields)

        ai_explanation = {"ok": False, "error_code": "disabled"}
        if use_ai:
            ai_explanation = explain_alert_bilingual(
                parameter=fields["parameter"] or "paramètre non précisé",
                severity=fields["severity"] or "inconnue",
                measured_value=fields["measured_value"],
                unit=fields["unit"] or "",
                threshold=fields["threshold"],
                threshold_type=fields["threshold_type"] or "non précisé",
                facts=fields["facts"],
            )

        ai_ok = bool(ai_explanation.get("ok"))
        if ai_ok:
            fr = ai_explanation.get("fr") or fallback_fr
            ar = ai_explanation.get("ar") or fallback_ar
        else:
            fr, ar = fallback_fr, fallback_ar

        warnings = []
        if not ai_ok:
            warnings.append(
                "Fournisseur IA indisponible : repli déterministe bilingue utilisé "
                f"({ai_explanation.get('error_code') or ai_explanation.get('error')})."
            )
        if fields["guidance"].get("status") != "ready":
            warnings.append(fields["guidance"].get("cause") or "Faits insuffisants.")

        output = {
            "alert_id": str(getattr(resolved, "id", "")),
            "alert_kind": kind,
            "parameter": fields["parameter"],
            "severity": fields["severity"],
            "measured_value": fields["measured_value"],
            "unit": fields["unit"],
            "threshold": fields["threshold"],
            "threshold_type": fields["threshold_type"],
            "guidance": fields["guidance"],
            "fr": fr,
            "ar": ar,
            "ai_generated": ai_ok,
            "provider": ai_explanation.get("provider"),
            "model": ai_explanation.get("model"),
            "disclaimer": ai_explanation.get("disclaimer") or AI_DISCLAIMER,
            "disclaimer_ar": DISCLAIMER_AR,
        }

        return self.result(
            correlation_id=correlation_id,
            status=STATUS_OK if ai_ok else STATUS_DEGRADED,
            output=output,
            warnings=warnings,
            input_summary={"alert_id": str(getattr(resolved, "id", ""))},
        )
