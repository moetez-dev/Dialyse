"""
monitoring/agents/measurement_validation.py
-------------------------------------------
Agent 1 — MeasurementValidationAgent.

Rôle : valider et normaliser les mesures extraites (OCR/VLM/télémétrie) avant
toute persistance ou décision. Délègue entièrement à
`monitoring.validation.validate_dialysis_data` : les bornes de plausibilité,
la détection d'inversion PA/PV et la conservation du statut par champ sont
donc identiques au reste du pipeline (aucune règle dupliquée).

Garanties :
  * une valeur inconnue ou aberrante reste explicitement absente ;
  * une extraction en échec n'est jamais transformée en mesure ;
  * le statut par champ et la version des règles sont conservés.
"""

from monitoring.agents.base import (
    STATUS_DEGRADED,
    STATUS_OK,
    BaseAgent,
)


class MeasurementValidationAgent(BaseAgent):
    name = "measurement_validation"
    label = "Validation des mesures"
    description = (
        "Valide la plausibilité des mesures extraites, normalise les valeurs, "
        "conserve le statut par champ et le motif de rejet."
    )
    version = "1.0.0"
    requires = ("monitoring.validation",)

    def execute(self, *, correlation_id=None, data=None, **kwargs):
        from monitoring.validation import (
            EXTRACTION_FAILED,
            STATUS_INVALID,
            validate_dialysis_data,
        )

        if data is None:
            return self.result(
                correlation_id=correlation_id,
                status=STATUS_DEGRADED,
                output={
                    "validated_data": {},
                    "validation_status": None,
                    "decision_eligible": False,
                },
                warnings=["Aucune donnée de mesure fournie."],
                error="data manquant",
                error_code="missing_data",
            )

        result = validate_dialysis_data(data)
        validation_status = result.get("status")
        decision_eligible = validation_status not in (
            STATUS_INVALID,
            "EXTRACTION_FAILED",
            EXTRACTION_FAILED,
            None,
            "",
        )

        warnings = list(result.get("errors", []) or [])
        extraction_status = result.get("extraction_status")
        if extraction_status == "FAILED":
            warnings.append(
                "Extraction en échec : aucune valeur ne sera utilisée pour une décision."
            )

        # L'agent a exécuté correctement même si les données sont rejetées :
        # le résultat porte le statut métier, l'orphelin n'est pas un crash.
        status = STATUS_OK
        if extraction_status in ("FAILED", "NO_DATA") or validation_status in (
            STATUS_INVALID,
        ):
            status = STATUS_DEGRADED

        return self.result(
            correlation_id=correlation_id,
            status=status,
            output={
                "validated_data": result.get("validated_data", {}),
                "validation_status": validation_status,
                "extraction_status": extraction_status,
                "field_status": result.get("field_status", {}),
                "errors": result.get("errors", []),
                "rules_version": result.get("rules_version"),
                "decision_eligible": decision_eligible,
            },
            warnings=warnings,
            input_summary={"fields": sorted((data or {}).keys()) if isinstance(data, dict) else []},
        )
