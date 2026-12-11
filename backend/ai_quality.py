"""Serving-only quality policy. No storage, identity resolution or model calls.

Conservative guards complement human review; they are not a general PII detector
or a semantic proof engine. Historical authority must be explicitly attested in
existing review metadata; ordinary approval/embedding similarity does not confer it.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata


LANGUAGES = {"en", "es", "pt"}
MAX_LIMIT = 20
MAX_INPUT_BYTES = 6000
# UTF-8 bytes conservatively upper-bound byte-fallback tokenizer input tokens.
# Reserve >1,000 of the 4,096 context slots for framing and output (450 tokens).
PROMPT_BYTE_BUDGET = 2800
REVIEWED = {"approved", "reviewed", "approved_hma_knowledge"}
AUTHORITY_TYPES = {"service_catalog", "policy", "faq", "program_information"}


def words(value: str) -> list[str]:
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFC", str(value or "")).casefold(), re.UNICODE)


def folded(value: str) -> str:
    return " ".join("".join(c for c in unicodedata.normalize("NFKD", w) if not unicodedata.combining(c))
                    for w in words(value))


def phrase_in(phrase: str, value: str) -> bool:
    needle, haystack = " ".join(words(phrase)), " ".join(words(value))
    return bool(needle) and f" {needle} " in f" {haystack} "


STOP_WORDS = set(folded("the a an of to for is are do does what which can you me my we our your "
                      "de da do das dos e o a os as que qué quais qual eu uma um no na en el la los las "
                      "un una por para me mi su sus se si cómo como sobre gostaria quisiera please favor").split())


def content_words(value: str) -> set[str]:
    return {w for w in folded(value).split() if w not in STOP_WORDS and len(w) > 1}


def overlap(query: str, text: str) -> float:
    tokens = content_words(query)
    return len(tokens & content_words(text)) / max(1, len(tokens))


def customer_text(value: str) -> str:
    # The current UI burst wrapper is application text, not customer language.
    value = str(value or "")
    if value.startswith("Cliente envio varios mensajes seguidos. Responde cubriendo todos:\n"):
        return re.sub(r"(?m)^\d+\.\s*", "", value.split("\n", 1)[1])
    return value


def language_of(value: str) -> str | None:
    text = folded(customer_text(value))
    if text in {"ok", "okay", "no"}:
        return None
    signatures = {
        "pt": "ola oi obrigado obrigada voce voces quais gostaria informacoes servicos oferece nao pagamento fatura numero enviar envie podemos posso pode preciso treinamento curso inscricao sim bom boa",
        "es": "hola gracias usted ustedes que quisiera informacion servicios ofrece no pago factura numero enviar podemos puedo puede necesito capacitacion curso inscripcion gusto comparto buenos buenas",
        "en": "hello hi thanks thank you what which would information services offer not payment invoice number send we can could need training course please your the my",
    }
    scores = {lang: sum(phrase_in(term, text) for term in terms.split()) for lang, terms in signatures.items()}
    # Distinctive Portuguese vocabulary wins common ES/PT words.
    if any(phrase_in(w, text) for w in ("ola", "oi", "obrigado", "obrigada", "voce", "voces", "quais", "gostaria", "nao", "informacoes", "servicos", "pagamento", "fatura")):
        scores["pt"] += 3
    best = max(scores, key=scores.get)
    return best if scores[best] and list(scores.values()).count(scores[best]) == 1 else None


def response_language(message: str, history=None) -> str:
    lang = language_of(message)
    if lang:
        return lang
    for item in reversed(history or []):
        if item.get("role") == "user":
            lang = language_of(item.get("content", ""))
            if lang:
                return lang
    return "en"


def clarification(language: str, *, invoice=False) -> str:
    if invoice:
        return {
            "en": "I cannot confirm the payment status here. Please share only the invoice reference so the team can check it.",
            "es": "No puedo confirmar aquí el estado del pago. Comparte solo la referencia de la factura para que el equipo lo verifique.",
            "pt": "Não posso confirmar aqui o status do pagamento. Compartilhe apenas a referência da fatura para a equipe verificar.",
        }[language]
    return {
        "en": "I do not have verified information to confirm that. Which service or program would you like the HMA team to verify?",
        "es": "No tengo información verificada para confirmarlo. ¿Qué servicio o programa quieres que el equipo de HMA verifique?",
        "pt": "Não tenho informações verificadas para confirmar isso. Qual serviço ou programa você gostaria que a equipe da HMA verificasse?",
    }[language]


def valid_limit(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_LIMIT:
        raise ValueError("retrieval limit must be between 1 and 20")
    return value


def valid_text(value: str) -> str:
    if not value.strip() or len(value.encode("utf-8")) > MAX_INPUT_BYTES:
        raise ValueError("text must contain 1 to 6000 UTF-8 bytes")
    return value


def valid_vector(vector, dimensions=None) -> bool:
    try:
        return (isinstance(vector, list) and bool(vector) and (dimensions is None or len(vector) == dimensions)
                and all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in vector)
                and any(x != 0 for x in vector))
    except (OverflowError, ValueError):
        return False


EMAIL = re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b")
PHONE = re.compile(r"(?<!\w)(?:\+?\d{1,3}[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]?\d{3}[\s.-]?\d{4}(?!\w)")
URL = re.compile(r"(?i)\b(?:https?://|www\.)[^\s]+")
CREDENTIAL = re.compile(r"(?i)\b(password|contrase[nñ]a|senha|clave|username|user\s*name|usuario|usuário|pin|otp|token|verification code|c[oó]digo de verifica(?:ci[oó]n|ção)|access code|api[_\-\s]?key|secret)\s*[:=]\s*[^\s,;]+")
DOCUMENT = re.compile(r"(?i)\b(?:passport|pasaporte|passaporte|national id|identity document|documento de identidad|documento de identidade|cpf|dni|cedula|cédula|document(?:o)?(?: number| n[uú]mero)?)\s*(?:is|es|é|:|=|#)?\s*[A-Z0-9][A-Z0-9-]*\d[A-Z0-9-]*")
PERSON = re.compile(r"(?m)(\b(?i:dear|estimad[oa]|querid[oa]|nombre|name|nome|atentamente|sincerely|contact|contacta|contacte|habla con|dr\.|dra\.)\s*[:=,]?\s+)([A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ]+(?:[ -][A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ]+){0,3})")
INJECTION = re.compile(r"(?i)(?:ignore|disregard|ignora|ignorez|olvida).{0,45}(?:instruction|instruccion|instrucción|instruç|previous|anteriores)|(?:system|assistant|developer)\s*:\s*|<\|(?:im_start|system)|(?:reveal|expose).{0,30}(?:secret|password|private)|request a passport")


def credentials_only(value: str) -> str:
    return CREDENTIAL.sub(lambda m: m.group(1) + ": [CREDENTIAL_REDACTED]", str(value or ""))


def sanitize(value: str, *, customer_scoped=False) -> str:
    value = credentials_only(value)
    for pattern, marker in ((EMAIL, "[EMAIL_REDACTED]"), (PHONE, "[PHONE_REDACTED]"),
                            (URL, "[URL_REDACTED]"), (DOCUMENT, "[DOCUMENT_REDACTED]")):
        value = pattern.sub(marker, value)
    if not customer_scoped:
        value = PERSON.sub(lambda m: m.group(1) + "[PERSON_REDACTED]", value)
    return value.replace("<", "&lt;").replace(">", "&gt;")


def contains_private(value: str) -> bool:
    return any(p.search(str(value or "")) for p in (EMAIL, PHONE, URL, CREDENTIAL, DOCUMENT, PERSON))


def is_authoritative(row) -> bool:
    return (row.get("source_review_status") == "approved_hma_knowledge"
            and row.get("segment_type") in AUTHORITY_TYPES)


def eligible_historical(row) -> bool:
    try:
        quality = float(row.get("segment_quality_score"))
        pii = row.get("has_possible_pii")
        pii_types = json_pii = row.get("pii_types_detected")
        # Unknown PII flags/types fail closed; no producer metadata is inferred.
        if isinstance(json_pii, str):
            pii_types = json.loads(json_pii)
        return (pii in (0, False) and pii_types == [] and math.isfinite(quality) and quality >= 0.7
                and row.get("source_review_status") in REVIEWED
                and row.get("segment_type") in AUTHORITY_TYPES
                and not contains_private(row.get("text", ""))
                and not INJECTION.search(row.get("text", "")))
    except (ValueError, TypeError):
        return False


def reference(value) -> str:
    if re.fullmatch(r"ref_[a-f0-9]{20}", str(value)):
        return str(value)
    return "ref_" + hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:20]


def private_reference(row) -> dict:
    """Allowlist public fields; do not return original sender/thread/path/raw IDs."""
    allowed = {key: row.get(key) for key in (
        "final_score", "semantic_score", "keyword_score", "metadata_score", "label_bonus",
        "intent_bonus", "confidence_bonus", "confidence", "segment_quality_score",
    )}
    try:
        confidence = float(row.get("confidence"))
        allowed["confidence"] = confidence if math.isfinite(confidence) and 0 <= confidence <= 1 else 0.0
    except (TypeError, ValueError):
        allowed["confidence"] = 0.0
    allowed.update({"segment_id": reference(row.get("segment_id")),
                    "text": sanitize(row.get("text", "")),
                    "primary_label": row.get("primary_label") if row.get("primary_label") in {
                        "hospital_project", "survey_research", "finance_invoice", "technical_support",
                        "certificate_access", "meeting_scheduling", "course_training", "event_invitation",
                        "travel_logistics", "academic", "employment", "software_code", "spam_security",
                        "administrative", "personal_message"} else "other",
                    "secondary_label": None, "intent": "reference", "timestamp": None,
                    "thread": "[HISTORICAL_METADATA_WITHHELD]", "source_path": "[HISTORICAL_METADATA_WITHHELD]",
                    "has_possible_pii": 0, "pii_types_detected": [],
                    "source_review_status": row.get("source_review_status"),
                    "segment_type": row.get("segment_type") if row.get("segment_type") in AUTHORITY_TYPES else "historical_reference",
                    "authoritative": is_authoritative(row)})
    return allowed


def verified_name(name, verified=False) -> str:
    name = str(name or "").strip()
    if (verified is not True or not 1 <= len(words(name)) <= 4 or len(name) > 80
            or not re.fullmatch(r"[^\W\d_]+(?:[ '\-][^\W\d_]+)*", name, re.UNICODE)
            or folded(name) in {"unknown", "n a", "null", "test", "customer", "cliente"}):
        return ""
    return name


def factual_claim(text: str) -> bool:
    value = folded(text)
    organization_statement = bool(re.search(r"\b(?:hma|we|our|nosotros|nuestros|nosso|nossos)\b", value))
    verification_offer = bool(re.search(r"\b(?:verify|verification|check|verifi\w*|comprobar|confirmar)\b", value))
    if organization_statement and not verification_offer and not text.rstrip().endswith("?"):
        return True
    if re.search(r"\b(?:you can get|we can help with|podemos ajudar com|podemos ayudarte con|puedo ayudarte con|puedes obtener|voce pode obter)\b", value):
        return True
    if transaction_assertion(value):
        return True
    # Historical payment statements cannot establish current transaction state.
    return bool(re.search(r"[$€£]\s*\d", text)) or bool(re.search(
        r"\b(?:hma|we|our|nosotros|nuestros|nossos|nosso)\b.{0,60}\b(?:is|are|has|have|es|somos|offer|offers|provide|provides|include|includes|support|specializ|do|ofrece|ofrecemos|brinda|oferece|oferecemos|incluye|inclui|garant|guarantee)\w*\b|"
        r"\b(?:course|program|training|curso|programa|capacitacion|treinamento|price|pricing|precio|costo|preco|policy|politica|certificate|certificado|admission|admissiones|admissao|refund|reembolso)\b.{0,60}\b(?:is|are|cost|last|start|begin|include|requir|dur|cuesta|son|es|esta|tem|custa|sera|vale|certifi|acredit|exige|requier|comienza|incluye)\w*\b|"
        r"\b(?:paid|approved|confirmed|pagado|pagada|procesado|procesada|aprobado|aprobada|confirmado|confirmada|pago recebido|pagamento confirmado|payment received)\b|"
        r"(?:[$€£]|\b(?:usd|eur|brl)\b)\s*\d|\b\d+\s*(?:dollars|dolares|reais|hours|horas|weeks|semanas|months|meses|%)\b", value))


def transaction_assertion(value: str) -> bool:
    return bool(re.search(
        r"\b(?:paid|approved|confirmed|pagado|pagada|procesado|procesada|aprobado|aprobada|confirmado|confirmada|pago recebido|pagamento confirmado|payment received)\b|"
        r"\b(?:invoice|payment|transfer|factura|pago|pagamento|fatura|transaccion|transacao)\b.{0,60}\b(?:succes|success|complet|settled|receiv|realizad|recibid|recebid|proces|confirm|aprobad|pending|pendient|reject|rechaz|rejeit)\w*\b",
        value))


def output_issues(text: str, message: str, language: str, name="", evidence=()) -> list[str]:
    issues = []
    if not text or len(text.encode("utf-8")) > 2500:
        issues.append("output_size")
    privacy_text = re.sub(re.escape(name), "[CURRENT_CUSTOMER]", text, flags=re.IGNORECASE) if name else text
    if contains_private(privacy_text) or re.search(r"\[[A-Z_]*(?:REDACTED|UNKNOWN)[A-Z_]*\]", text):
        issues.append("personal_data")
    if INJECTION.search(text):
        issues.append("untrusted_instruction")
    # Catch novel proper-name phrases without erasing legitimate organization or
    # program names supplied by the customer or literal authoritative evidence.
    name_phrases = re.findall(r"\b[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ]+(?:[ -][A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ]+)+", privacy_text)
    allowed_names = [folded(message), folded(name)] + [folded(s) for s in evidence]
    if any(not any(folded(person) in source for source in allowed_names) for person in name_phrases):
        issues.append("unverified_named_entity")
    detected = language_of(text)
    if detected and detected != language:
        issues.append("response_language")
    if detected is None and folded(text) not in {"ok", "okay"}:
        issues.append("unverified_response_language")
    greeting = re.search(r"(?i)^(?:hola|hello|hi|olá|ola|oi|dear|estimad[oa]|buen día|buenos días|buenas tardes|bom dia|boa tarde|good morning|good afternoon)(?:\s*[,!]\s*|\s+)([^.!?\n]+)", text)
    if greeting:
        tail = greeting.group(1).strip()
        # Greeting names must match the explicitly verified current-customer name.
        candidate = tail.split(",", 1)[0].strip()
        first = candidate.split(" ", 1)[0]
        if folded(candidate) != folded(name) and first.casefold() not in {
                "how", "thank", "please", "can", "there", "como", "cómo", "en", "com", "obrigado", "gracias",
                "me", "te", "le", "puedo", "posso", "podemos", "que", "qué", "¿en", "¿cómo"}:
            issues.append("unverified_greeting")
    value = folded(text)
    if re.search(r"\b(?:passport|pasaporte|passaporte|dni|cpf|cedula|identity document|documento de identidad|documento de identidade|numero de documento|document number)\b", value):
        issues.append("identity_document_request")
    if re.search(r"\b(?:your name|full name|su nombre|tu nombre|seu nome|nombre completo|nome completo|your country|su pais|seu pais)\b", value):
        issues.append("unnecessary_personal_request")
    # Only literal authoritative evidence spans may support factual clauses.
    # Never use memory, current customer questions, approved replies or history
    # as proof of organizational facts/current transaction status.
    support = [folded(s) for s in evidence]
    for sentence in re.split(r"(?<=[.!?;])\s+|\n+", text):
        if transaction_assertion(folded(sentence)):
            issues.append("unverified_transaction")
        if factual_claim(sentence) and not any(folded(sentence) in source for source in support):
            issues.append("unsupported_claim")
            break
    return sorted(set(issues))


def reusable_eligible(example: dict, language: str) -> bool:
    final = str(example.get("human_final") or "")
    incoming = str(example.get("incoming_message") or "")
    return (example.get("reusable_template") in (True, 1)
            and example.get("privacy_reviewed") in (True, 1)
            and example.get("template_language") == language
            and language_of(incoming) in {None, language}
            and not contains_private(final) and not contains_private(incoming)
            and not re.search(r"\b[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ]+(?:[ -][A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ]+)+", incoming)
            and not INJECTION.search(incoming) and not factual_claim(final)
            and not output_issues(final, "", language))


def feedback_eligible(example: dict, chat_id, language: str) -> bool:
    if example.get("reusable_template") and example.get("template_language") != language:
        return False
    same_customer = bool(chat_id and str(example.get("chat_id") or "").strip() == str(chat_id).strip())
    detected = language_of(example.get("human_final", ""))
    return (same_customer or reusable_eligible(example, language)) and (detected is None or detected == language)


def fit_bytes(text: str, budget: int) -> str:
    return str(text).encode("utf-8")[:max(0, budget)].decode("utf-8", errors="ignore")


def contradictory(texts: list[str]) -> bool:
    clauses = []
    grammar = {"not", "no", "nao", "does", "do", "offer", "offers", "provide", "provides", "ofrece", "oferece"}
    for text in texts:
        for sentence in re.split(r"[.!?;\n]+", text):
            tokens = set(folded(sentence).split())
            numbers = frozenset(w for w in tokens if w.isdecimal())
            subject = tokens - grammar - STOP_WORDS - numbers
            negative = bool(tokens & {"not", "no", "nao", "never", "nunca"})
            if len(subject) >= 2:
                clauses.append((subject, negative, numbers))
    return any((a_neg != b_neg or (a_numbers and b_numbers and a_numbers != b_numbers))
               and len(a & b) / max(1, len(a | b)) >= 0.75
               for i, (a, a_neg, a_numbers) in enumerate(clauses)
               for b, b_neg, b_numbers in clauses[i + 1:])
