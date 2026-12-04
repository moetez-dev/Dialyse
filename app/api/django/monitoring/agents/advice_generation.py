"""
monitoring/agents/advice_generation.py
--------------------------------------
Agent 4 — AdviceGenerationAgent.

Rôle : produire un conseil contextuel à partir d'une mesure ou d'une alerte.

Le fournisseur IA configuré (Gemini puis Ollama, via `ai_provider`) applique
déjà timeout, nombre d'essais borné et classification d'erreur. Cet agent
ajoute :
  * une normalisation des clés de mesure (sortie OCR ou télémétrie) ;
  * un repli déterministe sûr lorsque tous les fournisseurs échouent ;
  * l'interdiction explicite de présenter un conseil généré comme une
    décision médicale.

Un conseil de repli ne conclut jamais sur l'état du patient : il demande
seulement de confirmer la lecture et d'appliquer le protocole local.
"""

from monitoring.agents.base import (
    STATUS_DEGRADED,
    STATUS_OK,
    STATUS_SKIPPED,
    BaseAgent,
)

# Alias de clés rencontrés dans les sorties OCR / télémétrie.
_ALIASES = {
    "Qb": ("Qb", "qb", "Debit_sang", "debit_sang", "blood_flow"),
    "PA": ("PA", "pa", "pression_arterielle"),
    "PV": ("PV", "pv", "pression_veineuse"),
    "PTM": ("PTM", "ptm", "tmp"),
    "UF_rate": ("UF_rate", "uf_rate", "Taux_UF", "taux_uf"),
    "UF_volume": ("UF_volume", "uf_volume", "Volume_UF", "volume_uf"),
    "Heparin": ("Heparin", "heparin", "Heparine", "heparine"),
}


def normalise_measurement(data):
    """Normalise une charge utile de mesure vers les clés attendues."""
    if not isinstance(data, dict):
        return {}
    normalised = {}
    for canonical, aliases in _ALIASES.items():
        for alias in aliases:
            if alias in data and data[alias] is not None:
                normalised[canonical] = data[alias]
                break
    return normalised


def _fallback_advice(fields):
    """Conseils de repli volontairement non conclusifs."""
    present = [name for name, value in fields.items() if value is not None]
    advice = [
        "Le fournisseur IA est indisponible : aucun conseil généré n'est proposé.",
        "Confirmer la lecture des paramètres affichés sur le générateur.",
    ]
    if present:
        advice.append(
            "Paramètres à re-vérifier : " + ", ".join(sorted(present)) + "."
        )
    advice.append(
        "Appliquer le protocole clinique local ; ne pas modifier une prescription "
        "sur la seule base de cette aide automatique."
    )
    return advice


class AdviceGenerationAgent(BaseAgent):
    name = "advice_generation"
    label = "Génération de conseils"
    description = (
        "Génère un conseil contextuel via le fournisseur IA configuré, avec "
        "timeout, repli sûr et distinction explicite entre aide et décision."
    )
    version = "1.0.0"
    requires = ("monitoring.ai_service", "ai_provider")

    def execute(self, *, correlation_id=None, measurement=None, alert=None, alert_id=None, use_ai=True, **kwargs):
        from monitoring.ai_service import AI_DISCLAIMER, analyze_measurement

        # --- Cas 1 : conseil à partir d'une alerte existante --------------- #
        if alert is not None or alert_id:
            from monitoring.agents.alert_analysis import AlertAnalysisAgent

            analysis = AlertAnalysisAgent().run(
                alert=alert, alert_id=alert_id, use_ai=use_ai, correlation_id=correlation_id
            )
            guidance = (analysis.output or {}).get("guidance") or {}
            recommendations = list(guidance.get("recommendations") or [])
            advice = recommendations or _fallback_advice({})
            return self.result(
                correlation_id=correlation_id,
                status=STATUS_OK if analysis.status != "SKIPPED" else STATUS_SKIPPED,
                output={
                    "source": "alert_guidance",
                    "alert_id": (analysis.output or {}).get("alert_id"),
                    "advice": advice,
                    "urgent_escalation": bool(guidance.get("urgent_escalation")),
                    "fr": (analysis.output or {}).get("fr"),
                    "ar": (analysis.output or {}).get("ar"),
                    "ai_generated": bool((analysis.output or {}).get("ai_generated")),
                    "provider": (analysis.output or {}).get("provider"),
                    "fallback_used": not bool((analysis.output or {}).get("ai_generated")),
                    "disclaimer": AI_DISCLAIMER,
                },
                warnings=list(analysis.warnings),
                input_summary={"alert_id": str(alert_id or getattr(alert, "id", ""))},
            )

        # --- Cas 2 : conseil à partir d'une mesure ------------------------- #
        fields = normalise_measurement(measurement)
        if not fields:
            return self.result(
                correlation_id=correlation_id,
                status=STATUS_SKIPPED,
                output={"advice": [], "fallback_used": True},
                warnings=["Aucune mesure exploitable fournie."],
                error="measurement manquant ou vide",
                error_code="missing_measurement",
            )

        analysis = {"success": False, "error_code": "disabled"}
        if use_ai:
            analysis = analyze_measurement(fields)

        if analysis.get("success"):
            advice = []
            if analysis.get("recommendation"):
                advice.append(str(analysis["recommendation"]))
            if analysis.get("analysis"):
                advice.append(str(analysis["analysis"]))
            return self.result(
                correlation_id=correlation_id,
                status=STATUS_OK,
                output={
                    "source": "ai",
                    "risk_level": analysis.get("risk_level", "UNKNOWN"),
                    "advice": advice,
                    "analysis": analysis.get("analysis", ""),
                    "recommendation": analysis.get("recommendation", ""),
                    "ai_generated": True,
                    "provider": analysis.get("provider"),
                    "model": analysis.get("model"),
                    "fallback_used": False,
                    "disclaimer": AI_DISCLAIMER,
                },
                input_summary={"parameters": sorted(fields.keys())},
            )

        return self.result(
            correlation_id=correlation_id,
            status=STATUS_DEGRADED,
            output={
                "source": "deterministic_fallback",
                "risk_level": "UNKNOWN",
                "advice": _fallback_advice(fields),
                "ai_generated": False,
                "provider": analysis.get("provider"),
                "fallback_used": True,
                "error_code": analysis.get("error_code"),
                "disclaimer": AI_DISCLAIMER,
            },
            warnings=[
                "Fournisseur IA indisponible : repli déterministe non conclusif utilisé "
                f"({analysis.get('error_code') or analysis.get('error')})."
            ],
            input_summary={"parameters": sorted(fields.keys())},
        )
