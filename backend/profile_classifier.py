from __future__ import annotations

import re
import unicodedata
from typing import Any


CATEGORIES = {
    "Training",
    "Research",
    "Other",
}


TRAINING_INTERESTS = {
    "training.program_catalog_formats": "Program catalog and formats",
    "training.delivery_mode_duration": "Delivery mode and duration",
    "training.language": "Language",
    "training.credentials_backing": "Credentials and institutional backing",
    "training.organizational_group": "Organizational and group training",
    "training.subjects_covered": "Subjects covered",
    "training.target_audience_admission": "Target audience and admission",
    "training.prices_financial_options": "Prices and financial options",
}

TRAINING_TOPIC_INTERESTS = {
    "training.subject.leadership": {
        "label": "Leadership",
        "group": "training.subjects_covered",
        "phrases": [
            "leadership",
            "liderazgo",
            "lideranca",
            "liderança",
        ],
    },
    "training.subject.patient_safety": {
        "label": "Patient Safety",
        "group": "training.subjects_covered",
        "phrases": [
            "patient safety",
            "seguridad del paciente",
        ],
    },
    "training.subject.hospital_management": {
        "label": "Hospital Management",
        "group": "training.subjects_covered",
        "phrases": [
            "hospital management",
            "gestion hospitalaria",
            "administracion hospitalaria",
        ],
    },
    "training.subject.quality_improvement": {
        "label": "Quality Improvement",
        "group": "training.subjects_covered",
        "phrases": [
            "quality improvement",
            "mejora de calidad",
        ],
    },
}

RESEARCH_INTERESTS = {
    "research.survey_instrument": "Survey instrument",
    "research.participation_eligibility": "Participation and eligibility",
    "research.cost_benefits": "Cost and benefits",
    "research.timeline_logistics": "Timeline and logistics",
    "research.confidentiality_ethics": "Confidentiality and research ethics",
    "research.reports_benchmarking": "Reports and benchmarking",
    "research.network_scope": "Network scope",
    "research.publications_findings": "Publications and findings",
}

TRAINING_INTEREST_PHRASES = {
    "training.program_catalog_formats": [
        "program catalog",
        "training programs",
        "course catalog",
        "available programs",
        "catalogo de programas",
        "catálogo de programas",
        "programas de capacitacion",
        "programas de capacitación",
        "cursos disponibles",
    ],
    "training.delivery_mode_duration": [
        "online",
        "in person",
        "in-person",
        "virtual",
        "hybrid",
        "duration",
        "how long",
        "modalidad",
        "presencial",
        "hibrido",
        "híbrido",
        "duracion",
        "duración",
        "cuanto dura",
        "cuánto dura",
    ],
    "training.language": [
        "language",
        "english",
        "spanish",
        "portuguese",
        "idioma",
        "ingles",
        "inglés",
        "espanol",
        "español",
        "portugues",
        "portugués",
    ],
    "training.credentials_backing": [
        "certificate",
        "certification",
        "credential",
        "accreditation",
        "institutional backing",
        "university backed",
        "certificado",
        "certificacion",
        "certificación",
        "credencial",
        "acreditacion",
        "acreditación",
        "respaldo institucional",
    ],
    "training.organizational_group": [
        "training for our team",
        "training for our staff",
        "train our department heads",
        "department head training",
        "training for our organization",
        "capacitacion para nuestro equipo",
        "capacitacion para nuestro personal",
        "capacitacion para nuestra organizacion",
        "group training",
        "team training",
        "staff training",
        "organizational training",
        "train our staff",
        "train our team",
        "capacitacion grupal",
        "capacitación grupal",
        "capacitar a",
        "capacitar al personal",
        "capacitar a nuestro equipo",
        "capacitacion para la organizacion",
        "capacitación para la organización",
    ],
    "training.subjects_covered": [
        "subjects covered",
        "topics covered",
        "what do you teach",
        "training topics",
        "temas cubiertos",
        "temas de capacitacion",
        "que temas ensenan",
        "que temas enseñan",
    ],
    "training.target_audience_admission": [
        "who is it for",
        "target audience",
        "eligibility",
        "admission",
        "requirements",
        "prerequisites",
        "para quien",
        "para quién",
        "publico objetivo",
        "público objetivo",
        "admision",
        "admisión",
        "requisitos",
        "prerrequisitos",
    ],
    "training.prices_financial_options": [
        "price",
        "pricing",
        "cost",
        "tuition",
        "payment plan",
        "discount",
        "financial aid",
        "precio",
        "precios",
        "costo",
        "matricula",
        "matrícula",
        "plan de pago",
        "descuento",
        "ayuda financiera",
    ],
}


RESEARCH_INTEREST_PHRASES = {
    "research.survey_instrument": [
        "survey",
        "questionnaire",
        "survey instrument",
        "instrument",
        "encuesta",
        "cuestionario",
        "instrumento de encuesta",
        "instrumento",
        "pesquisa",
        "questionario",
        "questionário",
    ],
    "research.participation_eligibility": [
        "participation",
        "eligibility",
        "who can participate",
        "requirements to participate",
        "participacion",
        "participación",
        "elegibilidad",
        "quien puede participar",
        "quién puede participar",
        "requisitos para participar",
    ],
    "research.cost_benefits": [
        "research cost",
        "participation cost",
        "benefits",
        "benefit of participating",
        "costo de investigacion",
        "costo de investigación",
        "costo de participacion",
        "costo de participación",
        "beneficios",
        "beneficio de participar",
    ],
    "research.timeline_logistics": [
        "timeline",
        "schedule",
        "deadline",
        "how long does the study take",
        "logistics",
        "cronograma",
        "calendario",
        "fecha limite",
        "fecha límite",
        "cuanto dura el estudio",
        "cuánto dura el estudio",
        "logistica",
        "logística",
    ],
    "research.confidentiality_ethics": [
        "confidentiality",
        "privacy",
        "research ethics",
        "ethical approval",
        "irb",
        "confidencialidad",
        "privacidad",
        "etica de investigacion",
        "ética de investigación",
        "aprobacion etica",
        "aprobación ética",
    ],
    "research.reports_benchmarking": [
        "report",
        "reports",
        "benchmark",
        "benchmarking",
        "comparison report",
        "informe",
        "informes",
        "comparacion",
        "comparación",
    ],
    "research.network_scope": [
        "network",
        "network scope",
        "participating hospitals",
        "participating organizations",
        "countries included",
        "red",
        "alcance de la red",
        "hospitales participantes",
        "organizaciones participantes",
        "paises incluidos",
        "países incluidos",
    ],
    "research.publications_findings": [
        "publication",
        "publications",
        "findings",
        "results",
        "published results",
        "publicacion",
        "publicación",
        "publicaciones",
        "hallazgos",
        "resultados",
        "resultados publicados",
    ],
}

def normalize_text(value: str) -> str:
    text = str(value or "").strip().lower()

    text = unicodedata.normalize("NFKD", text)
    text = "".join(
        character
        for character in text
        if not unicodedata.combining(character)
    )

    text = re.sub(r"[^a-z0-9\s-]", " ", text)
    text = re.sub(r"\s+", " ", text)

    return text.strip()

def _matches_any_phrase(text: str, phrases: list[str]) -> bool:
    normalized_text = normalize_text(text)

    for phrase in phrases:
        normalized_phrase = normalize_text(phrase)

        if not normalized_phrase:
            continue

        pattern = rf"(?<![a-z0-9]){re.escape(normalized_phrase)}(?![a-z0-9])"

        if re.search(pattern, normalized_text):
            return True

    return False

def _build_interest(
    interest_key: str,
    interest_label: str,
    category: str,
    group_key: str | None = None,
) -> dict[str, Any]:
    return {
        "key": interest_key,
        "label": interest_label,
        "category": category,
        "group": group_key,
    }

TRAINING_CONTEXT_PHRASES = [
    "training",
    "training program",
    "course",
    "workshop",
    "capacitacion",
    "capacitación",
    "curso",
    "formacao",
    "formação",
    "treinamento",
    "capacitacao",
    "capacitação",
    "congresso",
    "inscricao",
    "inscrição",
]

VENDOR_OFFER_PHRASES = [
    "offer our services",
    "ofrecer nuestros servicios",
    "oferecer nossos servicos",
    "oferecer nossos serviços",
]

RESEARCH_CONTEXT_PHRASES = [
    "research",
    "research study",
    "study",
    "survey",
    "participation",
    "investigacion",
    "investigación",
    "estudio",
    "encuesta",
    "participacion",
    "participación",
    "pesquisa",
    "estudo",
    "questionario",
    "questionário",
    "investigacao",
    "investigação",
]

AMBIGUOUS_INTEREST_PAIRS = [
    (
        "training.target_audience_admission",
        "research.participation_eligibility",
    ),
    (
        "training.delivery_mode_duration",
        "research.timeline_logistics",
    ),
    (
        "training.prices_financial_options",
        "research.cost_benefits",
    ),
]

def _find_positive_interests(text: str) -> list[dict[str, Any]]:
    matches: list[dict[str, Any]] = []

    for interest_key, topic in TRAINING_TOPIC_INTERESTS.items():
        if _matches_any_phrase(text, topic["phrases"]):
            matches.append(
                _build_interest(
                    interest_key=interest_key,
                    interest_label=topic["label"],
                    category="Training",
                    group_key=topic["group"],
                )
            )

    for interest_key, phrases in TRAINING_INTEREST_PHRASES.items():
        if _matches_any_phrase(text, phrases):
            matches.append(
                _build_interest(
                    interest_key=interest_key,
                    interest_label=TRAINING_INTERESTS[interest_key],
                    category="Training",
                    group_key=interest_key,
                )
            )

    for interest_key, phrases in RESEARCH_INTEREST_PHRASES.items():
        if _matches_any_phrase(text, phrases):
            matches.append(
                _build_interest(
                    interest_key=interest_key,
                    interest_label=RESEARCH_INTERESTS[interest_key],
                    category="Research",
                    group_key=interest_key,
                )
            )

    return _resolve_category_ambiguities(text, matches)

def _resolve_category_ambiguities(
    text: str,
    matches: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    training_context = _matches_any_phrase(text, TRAINING_CONTEXT_PHRASES)
    research_context = _matches_any_phrase(text, RESEARCH_CONTEXT_PHRASES)

    if training_context and research_context:
        return matches

    by_key = {interest["key"]: interest for interest in matches}

    for training_key, research_key in AMBIGUOUS_INTEREST_PAIRS:
        if training_key not in by_key and research_key not in by_key:
            continue

        if training_context:
            by_key.pop(research_key, None)
        elif research_context:
            by_key.pop(training_key, None)
        else:
            by_key.pop(training_key, None)
            by_key.pop(research_key, None)

    return list(by_key.values())

NEGATIVE_PATTERNS = [
    r"\bnot interested in\b",
    r"\bno longer interested in\b",
    r"\bnot interested anymore\b",
    r"\bdon t want\b",
    r"\bdo not want\b",
    r"\bno longer want\b",
    r"\bnot relevant\b",
    r"\bya no me interesa\b",
    r"\bya no nos interesa\b",
    r"\bno me interesa\b",
    r"\bno nos interesa\b",
    r"\bno quiero\b",
    r"\bno queremos\b",
    r"\bya no quiero\b",
    r"\bya no queremos\b",
]

DO_NOT_CONTACT_PATTERNS = [
    r"\bdo not contact me\b",
    r"\bdon t contact me\b",
    r"\bdo not contact us\b",
    r"\bdon t contact us\b",
    r"\bstop contacting me\b",
    r"\bstop contacting us\b",
    r"\bdo not message me\b",
    r"\bdon t message me\b",
    r"\bplease stop messaging me\b",
    r"\bplease stop contacting me\b",
    r"\bno me contacten\b",
    r"\bno me contacte\b",
    r"\bno nos contacten\b",
    r"\bno nos contacte\b",
    r"\bno me escriban\b",
    r"\bno nos escriban\b",
    r"\bdejen de contactarme\b",
    r"\bdejen de contactarnos\b",
    # Portuguese
    r"\bnao (me|nos) (contate|contatem|contacte|contactem|procure|procurem|ligue|liguem|escreva|escrevam|mande|mandem|envie|enviem)\b",
    r"\bnao (entre|entrem) (mais )?em contato\b",
    r"\b(pare|parem) de (me|nos) (enviar|mandar|contatar|contactar|escrever|ligar|procurar)\b",
    r"\bnao (quero|queremos) (mais )?receber (mensagens|mensagem|contato|contatos|ligacoes)\b",
    r"\b(me|nos) (remova|removam|retire|retirem|tire|tirem|exclua|excluam) da (sua )?lista\b",
    r"\b(remova|removam|retire|retirem|tire|tirem|exclua|excluam)-(me|nos) da (sua )?lista\b",
]

def _detect_do_not_contact(text: str) -> bool:
    normalized_text = normalize_text(text)

    return any(
        re.search(pattern, normalized_text)
        for pattern in DO_NOT_CONTACT_PATTERNS
    )

def _contains_rejection_signal(text: str) -> bool:
    normalized_text = normalize_text(text)

    return any(
        re.search(pattern, normalized_text)
        for pattern in NEGATIVE_PATTERNS
    )

def _find_rejected_interests(text: str) -> list[dict[str, Any]]:
    if not _contains_rejection_signal(text):
        return []

    matches: list[dict[str, Any]] = []

    for interest_key, topic in TRAINING_TOPIC_INTERESTS.items():
        if _matches_any_phrase(text, topic["phrases"]):
            matches.append(
                _build_interest(
                    interest_key=interest_key,
                    interest_label=topic["label"],
                    category="Training",
                    group_key=topic["group"],
                )
            )

    for interest_key, phrases in TRAINING_INTEREST_PHRASES.items():
        if _matches_any_phrase(text, phrases):
            matches.append(
                _build_interest(
                    interest_key=interest_key,
                    interest_label=TRAINING_INTERESTS[interest_key],
                    category="Training",
                    group_key=interest_key,
                )
            )

    for interest_key, phrases in RESEARCH_INTEREST_PHRASES.items():
        if _matches_any_phrase(text, phrases):
            matches.append(
                _build_interest(
                    interest_key=interest_key,
                    interest_label=RESEARCH_INTERESTS[interest_key],
                    category="Research",
                    group_key=interest_key,
                )
            )

    return matches

def _classify_interest_operations(
    text: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    clauses = [
        clause.strip()
        for clause in re.split(
            r"\b(?:but|however|pero|sin embargo)\b|[.!?;]+",
            text,
            flags=re.IGNORECASE,
        )
        if clause.strip()
    ]

    active_by_key: dict[str, dict[str, Any]] = {}
    inactive_by_key: dict[str, dict[str, Any]] = {}

    for clause in clauses:
        clause_interests = _find_positive_interests(clause)

        if not clause_interests:
            continue

        is_rejection = _contains_rejection_signal(clause)

        for interest in clause_interests:
            key = interest["key"]

            if is_rejection:
                active_by_key.pop(key, None)
                inactive_by_key[key] = interest
            else:
                inactive_by_key.pop(key, None)
                active_by_key[key] = interest

    return list(active_by_key.values()), list(inactive_by_key.values())

def classify_profile_text(text: str) -> dict[str, Any]:
    if _detect_do_not_contact(text):
        return {
            "categories": [],
            "activate_interests": [],
            "deactivate_interests": [],
            "activate_programs": [],
            "deactivate_programs": [],
            "do_not_contact": True,
        }

    activate_interests, deactivate_interests = _classify_interest_operations(text)

    categories: list[str] = []

    for interest in activate_interests + deactivate_interests:
        category = interest["category"]

        if category not in categories:
            categories.append(category)

    if not categories and not _matches_any_phrase(text, VENDOR_OFFER_PHRASES):
        if _matches_any_phrase(text, TRAINING_CONTEXT_PHRASES):
            categories.append("Training")

        if _matches_any_phrase(text, RESEARCH_CONTEXT_PHRASES):
            categories.append("Research")

    return {
        "categories": categories,
        "activate_interests": activate_interests,
        "deactivate_interests": deactivate_interests,
        "activate_programs": [],
        "deactivate_programs": [],
        "do_not_contact": None,
    }
