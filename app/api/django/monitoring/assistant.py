"""
monitoring/assistant.py
-----------------------
Assistant opérationnel autorisé.

Principes :
  * l'assistant est **déterministe** : il répond à partir de la base via une
    liste blanche d'outils, il n'invente aucune donnée ;
  * il est **autorisé** : chaque outil est filtré par le rôle de
    l'utilisateur, et les outils de parc ne sont jamais proposés à un
    soignant pour des données patient (et inversement) ;
  * il est **en lecture seule** : aucune action irréversible n'est exposed,
    donc aucune confirmation n'est requise dans cette version ;
  * la reformulation par modèle local est facultative et désactivée par
    défaut (`ASSISTANT_USE_LLM`).
"""

import logging
import re

from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

# Outils disponibles et conditions d'accès.
#  - clinical  : nécessite un accès au dossier de soin
#  - parc      : accès au parc matériel et à l'infrastructure (technicien)
#  - machines  : simple consultation de l'état des générateurs
#  - admin     : réservé à l'administration
TOOL_DEFINITIONS = {
    "system_health": {
        "label": "État du système",
        "scopes": {"admin", "parc"},
        "keywords": [
            "systeme", "système", "sante", "santé", "serveur", "mqtt", "broker",
            "ia", "ocr", "modele", "modèle", "infrastructure", "technique",
            "panne", "erreur", "supervision", "health",
        ],
    },
    "alerts_summary": {
        "label": "Synthèse des alertes",
        "scopes": {"clinical"},
        "keywords": [
            "alerte", "alertes", "alert", "critique", "danger",
            "seuil", "seuils", "avertissement", "non acquittee", "non acquittée",
        ],
    },
    "sessions_overview": {
        "label": "Séances en cours",
        "scopes": {"clinical"},
        "keywords": [
            "seance", "séance", "seances", "séances", "patient", "patients",
            "dialyse", "en cours", "surveillance", "session", "sessions",
        ],
    },
    "machine_status": {
        "label": "État du parc",
        "scopes": {"clinical", "parc", "machines"},
        "keywords": [
            "machine", "machines", "generateur", "générateur", "generateurs",
            "générateurs", "parc", "raspi", "raspberry", "maintenance",
            "disponible", "hors service", "occup",
        ],
    },
    "measurement_quality": {
        "label": "Qualité des mesures",
        "scopes": {"clinical"},
        "keywords": [
            "qualite", "qualité", "validation", "mesure", "mesures", "ocr",
            "extraction", "donnee", "donnée", "donnees", "données", "confiance",
        ],
    },
}


def user_scopes(user):
    """Périmètres autorisés pour un utilisateur donné."""
    scopes = set()
    if getattr(user, "is_admin", False):
        scopes.add("admin")
    if getattr(user, "can_view_clinical", False):
        scopes.add("clinical")
    if getattr(user, "is_technicien", False):
        # Le technicien entretient le parc et l'infrastructure, sans accès
        # au dossier de soin.
        scopes.add("parc")
    if getattr(user, "can_manage_machines", False):
        scopes.add("machines")
    return scopes


def allowed_tools(user):
    scopes = user_scopes(user)
    return [
        name
        for name, definition in TOOL_DEFINITIONS.items()
        if scopes & set(definition["scopes"])
    ]


def detect_intent(question):
    """Détermine l'outil le plus pertinent, sans tenir compte des droits.

    L'intention est déterminée sur l'ensemble des outils : si elle
    correspond à un outil interdit à l'utilisateur, la question est
    refusée explicitement plutôt que respondue par un autre outil.
    """
    text = (question or "").lower()
    best = None
    best_score = 0
    for name, definition in TOOL_DEFINITIONS.items():
        score = 0
        for keyword in definition["keywords"]:
            if keyword.lower() in text:
                score += len(keyword)
        if score > best_score:
            best_score = score
            best = name
    return best


def detect_tool(question, user):
    """Détermine l'outil autorisé le plus pertinent, ou None."""
    candidates = allowed_tools(user)
    if not candidates:
        return None

    intent = detect_intent(question)
    if intent is not None:
        if intent in candidates:
            return intent
        # L'intention est claire mais l'outil correspondant est interdit :
        # la question est refusée plus bas, pas respondue par un autre outil.
        return None

    # Aucune intention explicite : on renvoie l'état général du système
    # s'il est autorisé, sinon la synthèse des alertes.
    fallback = [name for name in ("system_health", "alerts_summary") if name in candidates]
    return fallback[0] if fallback else None


def _tool_system_health():
    from monitoring.supervisor import collect_checks

    report = collect_checks()
    lines = [f"État global : {report['status']}."]
    for check in report["checks"]:
        lines.append(f"- {check['name']} : {check['status']} — {check['detail']}")
    return "\n".join(lines), report


def _tool_alerts_summary():
    from monitoring.models import Alerte

    actifs = Alerte.objects.filter(status__in=["NEW", "ACK", "IN_PROGRESS"])
    total = actifs.count()
    critiques = actifs.filter(niveau__in=["RED", "HIGH", "CRITIQUE"]).count()
    avertissements = actifs.filter(niveau__in=["YELLOW", "MEDIUM", "ATTENTION"]).count()
    non_acquittes = actifs.filter(status="NEW").count()
    lignes = [
        f"Alertes actives : {total} (critiques : {critiques}, avertissements : {avertissements}).",
        f"Alertes en attente d'acquittement : {non_acquittes}.",
    ]
    recents = actifs.order_by("-timestamp")[:5]
    for alert in recents:
        lignes.append(f"- [{alert.niveau}] {alert.message} ({alert.timestamp:%d/%m %H:%M})")
    donnees = {
        "total": total,
        "critiques": critiques,
        "avertissements": avertissements,
        "non_acquittes": non_acquittes,
    }
    return "\n".join(lignes), donnees


def _tool_sessions_overview():
    from seances.models import Seance

    sessions = (
        Seance.objects.filter(status="en cours")
        .select_related("patient", "machine")
        .order_by("session_date", "start_hour")
    )
    lignes = [f"Séances en cours : {sessions.count()}."]
    for session in sessions:
        lignes.append(
            f"- {session.patient} · machine {session.machine.machine_id if session.machine else 'inconnue'}"
            f" · début {session.start_hour or '—'}"
        )
    return "\n".join(lignes), {"count": sessions.count()}


def _tool_machine_status():
    from machines.models import Machine

    total = Machine.objects.count()
    pretes = Machine.objects.filter(status="Prete").count()
    maintenance = Machine.objects.filter(status="Maintenance").count()
    hors_service = Machine.objects.filter(status="Hors Service").count()
    lignes = [
        f"Parc : {total} générateur(s) — {pretes} prêt(s), "
        f"{maintenance} en maintenance, {hors_service} hors service."
    ]
    for machine in Machine.objects.order_by("machine_id")[:20]:
        lignes.append(f"- {machine.machine_id} : {machine.status}")
    return "\n".join(lignes), {
        "total": total,
        "pretes": pretes,
        "maintenance": maintenance,
        "hors_service": hors_service,
    }


def _tool_measurement_quality():
    from datetime import timedelta

    from monitoring.models import LiveMeasurement

    recent = LiveMeasurement.objects.filter(
        timestamp__gte=timezone.now() - timedelta(hours=24)
    )
    total = recent.count()
    valides = recent.filter(status_validation="VALIDATED").count()
    incertaines = recent.filter(status_validation="UNCERTAIN").count()
    invalides = recent.filter(status_validation__in=["INVALID", "EXTRACTION_FAILED"]).count()
    lignes = [
        f"Mesures des dernières 24 h : {total}.",
        f"- validées : {valides}",
        f"- incertaines : {incertaines}",
        f"- rejetées / extraction en échec : {invalides}",
    ]
    return "\n".join(lignes), {
        "total": total,
        "valides": valides,
        "incertaines": incertaines,
        "invalides": invalides,
    }


TOOL_FUNCTIONS = {
    "system_health": _tool_system_health,
    "alerts_summary": _tool_alerts_summary,
    "sessions_overview": _tool_sessions_overview,
    "machine_status": _tool_machine_status,
    "measurement_quality": _tool_measurement_quality,
}


def _llm_rephrase(question, deterministic_answer):
    """Reformulation facultative par le fournisseur IA configuré.

    Désactivée par défaut : le modèle peut être absent, lent, ou produire une
    réponse non vérifiable. La réponse déterministe reste la référence ; le
    modèle ne fait que reformuler, sans jamais introduire de donnée absente
    du contexte. Gemini (fournisseur principal) est utilisé s'il est
    configuré, Ollama en repli local.
    """
    if not getattr(settings, "ASSISTANT_USE_LLM", False):
        return None
    try:
        import ai_provider

        result = ai_provider.generate_text(
            (
                "Tu reformules un compte rendu opérationnel en français. "
                "N'ajoute aucune information absente du texte fourni.\n\n"
                f"Question : {question}\n\nCompte rendu :\n{deterministic_answer}"
            ),
            temperature=0.0,
            ollama_url=getattr(settings, "OLLAMA_CHAT_URL", None),
            ollama_model=getattr(settings, "OLLAMA_MODEL", None),
            ollama_timeout=20,
        )
        if not result.ok or not result.text:
            return None
        return result.text.strip() or None
    except Exception as exc:
        logger.info("Reformulation LLM indisponible (%s)", type(exc).__name__)
        return None


def answer(question, user):
    """Répond à une question opérationnelle.

    Retourne un dictionnaire : `answer`, `tool`, `data`, `allowed_tools`,
    `refused`.
    """
    question = (question or "").strip()
    max_length = int(getattr(settings, "ASSISTANT_MAX_QUESTION_LENGTH", 500))
    if not question:
        return {
            "answer": "La question est vide.",
            "tool": None,
            "data": {},
            "allowed_tools": allowed_tools(user),
            "refused": True,
            "reason": "empty_question",
        }
    if len(question) > max_length:
        return {
            "answer": (
                f"La question est trop longue (maximum {max_length} caractères)."
            ),
            "tool": None,
            "data": {},
            "allowed_tools": allowed_tools(user),
            "refused": True,
            "reason": "question_too_long",
        }

    tool = detect_tool(question, user)
    if tool is None:
        intent = detect_intent(question)
        if intent is not None:
            return {
                "answer": (
                    "Cette question porte sur des données hors de votre périmètre. "
                    "Outils disponibles : "
                    + (", ".join(allowed_tools(user)) or "aucun")
                    + "."
                ),
                "tool": None,
                "data": {},
                "allowed_tools": allowed_tools(user),
                "refused": True,
                "reason": "tool_not_permitted",
            }
        return {
            "answer": (
                "Aucune question opérationnelle n'est accessible avec votre rôle. "
                "Outils disponibles : "
                + (", ".join(allowed_tools(user)) or "aucun")
                + "."
            ),
            "tool": None,
            "data": {},
            "allowed_tools": allowed_tools(user),
            "refused": True,
            "reason": "no_permitted_tool",
        }

    handler = TOOL_FUNCTIONS[tool]
    texte, donnees = handler()
    reformulation = _llm_rephrase(question, texte)
    if reformulation:
        texte = reformulation

    return {
        "answer": texte,
        "tool": tool,
        "tool_label": TOOL_DEFINITIONS[tool]["label"],
        "data": donnees,
        "allowed_tools": allowed_tools(user),
        "refused": False,
    }


def sanitise_question(text):
    """Neutralise les espaces et caractères de contrôle d'une question."""
    return re.sub(r"[\x00-\x1f\x7f]", " ", text or "").strip()
