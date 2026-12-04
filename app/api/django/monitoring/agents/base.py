"""
monitoring/agents/base.py
------------------------
Socle commun des six agents de surveillance PFA-Dialyse.

Ce module ne réimplémente AUCUNE logique métier : il fournit uniquement
l'enveloppe d'exécution (identifiant de corrélation, chronométrage, capture
d'erreurs, journalisation dans `PipelineEvent`) utilisée par les agents qui
délèguent aux modules existants :

    * `monitoring.validation`      → validation des mesures ;
    * `monitoring.alerte`          → détection déterministe des alertes ;
    * `monitoring.ai_service`      → explication / conseil (IA facultative) ;
    * `monitoring.supervisor`      → contrôles techniques ;
    * `monitoring.notifications`   → livraison des notifications (outbox).

Règles :
  * un agent ne lève jamais vers l'appelant : il retourne un `AgentResult`
    structuré avec un statut explicite (`OK`, `DEGRADED`, `FAILED`,
    `SKIPPED`) ;
  * tout échec est journalisé (jamais silencieux) ;
  * aucune donnée sensible (image, secret, identité patient) n'est copiée
    dans le résumé d'entrée.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from django.utils import timezone

from monitoring.observability import new_correlation_id, record_event

logger = logging.getLogger(__name__)

# Statuts d'exécution d'un agent.
STATUS_OK = "OK"
STATUS_DEGRADED = "DEGRADED"
STATUS_FAILED = "FAILED"
STATUS_SKIPPED = "SKIPPED"

# Statuts de santé (même vocabulaire que `monitoring.supervisor`).
HEALTH_OK = "OK"
HEALTH_WARNING = "WARNING"
HEALTH_ERROR = "ERROR"

_SENSITIVE_KEY_MARKERS = ("key", "secret", "password", "token", "image_b64", "authorization")


def _now_iso() -> str:
    return timezone.now().isoformat()


def _json_safe(value: Any) -> Any:
    """Convertit une valeur en type sérialisable JSON, sans jamais lever."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(v) for v in value]
    return str(value)


def summarise_input(payload: dict) -> dict:
    """Résumé d'entrée sûr : masque les secrets et tronque les gros objets.

    Une image n'est jamais recopiée : seule sa présence et sa taille sont
    indiquées. Les identifiants restent lisibles (ils sont nécessaires au
    diagnostic) mais jamais un mot de passe ou une clé.
    """
    summary: dict[str, Any] = {}
    for key, value in (payload or {}).items():
        lowered = str(key).lower()
        if any(marker in lowered for marker in _SENSITIVE_KEY_MARKERS):
            if isinstance(value, str):
                summary[key] = f"<masqué:{len(value)}>"
            else:
                summary[key] = "<masqué>"
            continue
        if isinstance(value, (bytes, bytearray)):
            summary[key] = f"<binaire:{len(value)}>"
            continue
        if hasattr(value, "pk"):
            summary[key] = f"<{type(value).__name__}:{value.pk}>"
            continue
        if isinstance(value, str) and len(value) > 300:
            summary[key] = value[:300] + "…"
            continue
        summary[key] = _json_safe(value)
    return summary


@dataclass
class AgentResult:
    """Résultat structuré et sérialisable d'une exécution d'agent."""

    agent: str
    status: str
    ok: bool
    started_at: str
    duration_ms: int
    correlation_id: str
    input: dict = field(default_factory=dict)
    output: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    error: str | None = None
    error_code: str | None = None

    def as_dict(self) -> dict:
        return {
            "agent": self.agent,
            "status": self.status,
            "ok": self.ok,
            "started_at": self.started_at,
            "duration_ms": self.duration_ms,
            "correlation_id": self.correlation_id,
            "input": _json_safe(self.input),
            "output": _json_safe(self.output),
            "warnings": list(self.warnings),
            "error": self.error,
            "error_code": self.error_code,
        }


class BaseAgent:
    """Enveloppe d'exécution commune.

    Une sous-classe définit :
      * `name`       : identifiant stable (snake_case) ;
      * `label`      : libellé lisible ;
      * `description` : rôle fonctionnel ;
      * `requires`   : modules Python dont dépend l'agent (santé) ;
      * `execute()`  : logique métier, retourne un `AgentResult`.
    """

    name = "agent"
    label = "Agent"
    description = ""
    version = "1.0.0"
    requires: tuple[str, ...] = ()
    # Rôle technique de l'événement de journalisation (type existant).
    event_type = "SUPERVISION"

    # ------------------------------------------------------------------ #
    #  Exécution                                                         #
    # ------------------------------------------------------------------ #
    def run(self, *, correlation_id: str | None = None, **payload) -> AgentResult:
        """Exécute l'agent, en capturant et journalisant toute erreur.

        Ne lève jamais : un échec produit un `AgentResult` avec
        `status=FAILED` et le message d'erreur, afin que l'orchestrateur
        puisse décider de continuer ou non.
        """
        correlation = correlation_id or new_correlation_id(f"agent-{self.name}")
        started_at = _now_iso()
        started = time.monotonic()

        try:
            result = self.execute(correlation_id=correlation, **payload)
        except Exception as exc:  # aucune exception ne doit s'échapper
            duration_ms = int((time.monotonic() - started) * 1000)
            logger.warning(
                "[AGENT:%s] échec (%s)", self.name, type(exc).__name__
            )
            self._record(
                severity="ERROR",
                message=f"Échec de l'agent ({type(exc).__name__})",
                correlation_id=correlation,
                duration_ms=duration_ms,
                details={"agent": self.name, "error": str(exc)[:500]},
            )
            return AgentResult(
                agent=self.name,
                status=STATUS_FAILED,
                ok=False,
                started_at=started_at,
                duration_ms=duration_ms,
                correlation_id=correlation,
                input=summarise_input(payload),
                error=f"{type(exc).__name__}: {exc}",
                error_code=type(exc).__name__,
            )

        if not isinstance(result, AgentResult):
            raise TypeError(
                f"{type(self).__name__}.execute() doit retourner un AgentResult"
            )

        # Les métriques de l'enveloppe priment sur celles de l'implémentation.
        result.started_at = started_at
        result.correlation_id = correlation
        result.duration_ms = int((time.monotonic() - started) * 1000)
        if not result.input:
            result.input = summarise_input(payload)

        severity = {
            STATUS_OK: "INFO",
            STATUS_DEGRADED: "WARNING",
            STATUS_SKIPPED: "INFO",
            STATUS_FAILED: "ERROR",
        }.get(result.status, "INFO")
        self._record(
            severity=severity,
            message=f"Agent {self.name} : {result.status}",
            correlation_id=correlation,
            duration_ms=result.duration_ms,
            details={
                "agent": self.name,
                "status": result.status,
                "warnings": result.warnings[:10],
                "error": result.error,
            },
        )
        return result

    def execute(self, **payload) -> AgentResult:  # pragma: no cover - abstrait
        raise NotImplementedError

    # ------------------------------------------------------------------ #
    #  Aides de construction du résultat                                 #
    # ------------------------------------------------------------------ #
    def result(
        self,
        *,
        correlation_id: str,
        status: str = STATUS_OK,
        output: dict | None = None,
        warnings: list[str] | None = None,
        error: str | None = None,
        error_code: str | None = None,
        input_summary: dict | None = None,
    ) -> AgentResult:
        return AgentResult(
            agent=self.name,
            status=status,
            ok=status in (STATUS_OK, STATUS_DEGRADED),
            started_at=_now_iso(),
            duration_ms=0,
            correlation_id=correlation_id or new_correlation_id(f"agent-{self.name}"),
            input=input_summary or {},
            output=output or {},
            warnings=list(warnings or []),
            error=error,
            error_code=error_code,
        )

    # ------------------------------------------------------------------ #
    #  Santé                                                             #
    # ------------------------------------------------------------------ #
    def health(self) -> dict:
        """Contrôle de disponibilité de l'agent (imports + base)."""
        checks = []
        for module_path in self.requires:
            try:
                __import__(module_path)
                checks.append(
                    {"component": module_path, "status": HEALTH_OK, "detail": "module importable"}
                )
            except Exception as exc:
                checks.append(
                    {
                        "component": module_path,
                        "status": HEALTH_ERROR,
                        "detail": f"import impossible ({type(exc).__name__})",
                    }
                )

        try:
            from django.db import connection

            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchone()
            checks.append(
                {"component": "database", "status": HEALTH_OK, "detail": "répond"}
            )
        except Exception as exc:
            checks.append(
                {
                    "component": "database",
                    "status": HEALTH_ERROR,
                    "detail": f"injoignable ({type(exc).__name__})",
                }
            )

        status = HEALTH_OK
        if any(c["status"] == HEALTH_ERROR for c in checks):
            status = HEALTH_ERROR
        elif any(c["status"] == HEALTH_WARNING for c in checks):
            status = HEALTH_WARNING
        return {
            "agent": self.name,
            "label": self.label,
            "status": status,
            "checks": checks,
        }

    def describe(self) -> dict:
        return {
            "name": self.name,
            "label": self.label,
            "description": self.description,
            "version": self.version,
            "requires": list(self.requires),
        }

    # ------------------------------------------------------------------ #
    #  Journalisation                                                    #
    # ------------------------------------------------------------------ #
    def _record(self, *, severity, message, correlation_id, duration_ms, details):
        record_event(
            self.event_type,
            component=f"agent.{self.name}",
            severity=severity,
            message=message,
            correlation_id=correlation_id,
            duration_ms=duration_ms,
            details=details,
        )
