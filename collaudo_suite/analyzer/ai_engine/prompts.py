"""Prompt tecnici strutturati, JSON Schema e validatori rigorosi per ragionamento LLM locale."""
from __future__ import annotations

import json
import math
import re
from typing import Any

PROMPT_VERSION = "1.3.0"

DECISION_ACCEPTED = "ACCEPTED"
DECISION_REJECTED = "REJECTED"
DECISION_REVIEW_REQUIRED = "REVIEW_REQUIRED"
DECISION_STATES = {
    DECISION_ACCEPTED,
    DECISION_REJECTED,
    DECISION_REVIEW_REQUIRED,
}

PAIR_STATES = {
    "equivalente",
    "correlata_differente",
    "non_correlata",
    "informazioni_insufficienti",
}

_ANOMALY_OPTIONAL_KEYS = (
    "modalita_guasto",
    "condizione_operativa",
    "causa_confermata",
)

ANOMALY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "componente": {"type": "string"},
        "asse": {"type": "string"},
        "codice_allarme": {"type": "string"},
        "sintomo": {"type": "string"},
        "modalita_guasto": {"type": "string"},
        "condizione_operativa": {"type": "string"},
        "causa_ipotetica": {"type": "string"},
        "causa_confermata": {"type": "string"},
        "intervento_correttivo": {"type": "string"},
        "descrizione_sintetica": {"type": "string"},
        "categoria_tecnica": {"type": "string"},
        "confidenza": {"type": "number", "minimum": 0.0, "maximum": 1.0},
    },
    "required": [
        "componente",
        "asse",
        "codice_allarme",
        "sintomo",
        "causa_ipotetica",
        "intervento_correttivo",
        "descrizione_sintetica",
        "categoria_tecnica",
        "confidenza",
    ],
    "additionalProperties": False,
}

PAIR_EVAL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "relazione": {
            "type": "string",
            "enum": [
                "equivalente",
                "correlata_differente",
                "non_correlata",
                "informazioni_insufficienti",
            ],
        },
        "accorpare": {"type": "boolean"},
        "confidenza": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "descrizione_comune": {"type": "string"},
        "motivazione": {"type": "string"},
    },
    "required": ["relazione", "accorpare", "confidenza", "descrizione_comune", "motivazione"],
    "additionalProperties": False,
}

CLUSTER_VALIDATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "coerente": {"type": "boolean"},
        "descrizione_sintetica": {"type": "string"},
        "componenti_coinvolti": {"type": "string"},
        "sintesi_sintomo": {"type": "string"},
        "intervento_tipico": {"type": "string"},
        "note_validazione": {"type": "string"},
    },
    "required": [
        "coerente",
        "descrizione_sintetica",
        "componenti_coinvolti",
        "sintesi_sintomo",
        "intervento_tipico",
        "note_validazione",
    ],
    "additionalProperties": False,
}


def build_anomaly_analysis_prompt(
    original_text: str,
    normalized_text: str,
    dict_context: dict[str, Any],
) -> str:
    ctx_json = json.dumps(dict_context, ensure_ascii=False)
    return (
        "Sei un ingegnere di collaudo CNC esperto di macchine utensili Breton.\n"
        "Analizza SOLO i dati reali forniti sotto. Non inventare codici, assi, misure o cause non supportate dal testo.\n"
        "Distingui chiaramente: componente interessato, sintomo osservato, modalita di guasto, "
        "condizione operativa, causa ipotetica, causa confermata (solo se esplicita nel testo) e azione correttiva. "
        "Non confondere mai il sintomo con la causa.\n"
        "Esprimi 'confidenza' come numero decimale tra 0.0 e 1.0.\n"
        "Rispondi ESCLUSIVAMENTE con un oggetto JSON valido con queste chiavi esatte:\n"
        '{"componente":"","asse":"","codice_allarme":"","sintomo":"","modalita_guasto":"",'
        '"condizione_operativa":"","causa_ipotetica":"","causa_confermata":"",'
        '"intervento_correttivo":"","descrizione_sintetica":"","categoria_tecnica":"","confidenza":0.0}\n'
        f"Testo originale: {original_text}\n"
        f"Testo normalizzato: {normalized_text}\n"
        f"Estratto dizionario pertinente: {ctx_json}\n"
    )


def build_pair_evaluation_prompt(
    text_a: str,
    norm_a: str,
    text_b: str,
    norm_b: str,
    dict_context: dict[str, Any],
    similarity_score: float,
) -> str:
    ctx_json = json.dumps(dict_context, ensure_ascii=False)
    return (
        "Sei un collaudatore tecnico Breton. Valuta se le due anomalie descrivono lo STESSO problema tecnico.\n"
        "Regole rigide:\n"
        "1. Classifica 'relazione' scegliendo SOLO tra: equivalente, correlata_differente, non_correlata, informazioni_insufficienti.\n"
        "2. Non equiparare MAI stati opposti (ON/OFF, porte aperte/chiuse), assi diversi (X/Y/Z/A/B/C) o codici allarme diversi.\n"
        "3. Imposta 'accorpare': true SOLO se 'relazione' == 'equivalente'.\n"
        "4. Non confondere correlazione con equivalenza (es. licenze mancanti != registrazione licenze incompleta).\n"
        "5. Esprimi 'confidenza' come numero decimale tra 0.0 e 1.0.\n"
        "Rispondi ESCLUSIVAMENTE con un oggetto JSON valido:\n"
        '{"relazione":"...","accorpare":false,"confidenza":0.0,"descrizione_comune":"","motivazione":""}\n'
        f"Similarita embedding preliminare: {similarity_score:.1f}/100\n"
        f"Anomalia A (orig): {text_a}\n"
        f"Anomalia A (norm): {norm_a}\n"
        f"Anomalia B (orig): {text_b}\n"
        f"Anomalia B (norm): {norm_b}\n"
        f"Estratto dizionario pertinente: {ctx_json}\n"
    )


def build_cluster_validation_prompt(
    representative_text: str,
    member_texts: list[str],
    dict_context: dict[str, Any],
) -> str:
    unique_samples = list(dict.fromkeys(member_texts))[:8]
    samples_str = "\n".join(f"- {m}" for m in unique_samples)
    ctx_json = json.dumps(dict_context, ensure_ascii=False)
    return (
        "Sei un revisore tecnico collaudo Breton. Verifica la coerenza di questo gruppo preliminare di anomalie.\n"
        "Non inventare dati assenti. Proponi una descrizione sintetica uniforme e tecnica in italiano.\n"
        "Rispondi ESCLUSIVAMENTE con un oggetto JSON valido:\n"
        '{"coerente":true,"descrizione_sintetica":"","componenti_coinvolti":"",'
        '"sintesi_sintomo":"","intervento_tipico":"","note_validazione":""}\n'
        f"Rappresentante: {representative_text}\n"
        f"Esempi del gruppo:\n{samples_str}\n"
        f"Estratto dizionario pertinente: {ctx_json}\n"
    )


def build_executive_summary_prompt(top_groups: list[dict[str, Any]]) -> str:
    payload = json.dumps(top_groups[:12], ensure_ascii=False)
    return (
        "Redigi una breve sintesi tecnica in italiano (massimo 6 righe puntate, nessuna frase inventata) "
        "basandoti esclusivamente sui gruppi principali sotto riportati:\n"
        f"{payload}\n"
    )


_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_CODE_FENCE_FULL_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL | re.IGNORECASE)


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"Costante JSON non consentita: {token}")


def confidence_to_percent(value: float) -> float:
    """Converte una confidenza interna [0.0, 1.0] in percentuale [0.0, 100.0] per la UI."""
    try:
        num = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(num):
        return 0.0
    clamped = max(0.0, min(1.0, num))
    return round(clamped * 100.0, 1)


def _normalize_confidence(raw: Any) -> float:
    """Valida e normalizza la confidenza esclusivamente nella scala interna [0.0, 1.0]."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError("Confidenza non numerica.")
    val = float(raw)
    if not math.isfinite(val):
        raise ValueError("Confidenza NaN o Infinity non consentita.")
    if val < 0.0 or val > 100.0:
        raise ValueError(f"Confidenza fuori intervallo consentito: {val}")
    if val > 1.0:
        val = val / 100.0
    return round(val, 4)


def _check_schema_keys(
    payload: Any,
    required_keys: list[str],
    *,
    optional_keys: tuple[str, ...] | list[str] = (),
) -> str | None:
    if not isinstance(payload, dict) or not payload:
        return "Payload JSON assente, vuoto o non oggetto."
    req_set = set(required_keys)
    allowed_set = req_set | set(optional_keys)
    got_set = set(payload.keys())
    missing = sorted(req_set - got_set)
    if missing:
        return f"Campi obbligatori mancanti: {', '.join(missing)}."
    extra = sorted(got_set - allowed_set)
    if extra:
        return f"Campi non previsti nello schema: {', '.join(extra)}."
    return None


def extract_json_object(raw_text: str) -> dict[str, Any] | None:
    """Estrae in modo rigoroso un singolo oggetto JSON da output LLM (solo <think> e code-fence ammessi)."""
    cleaned = _THINK_RE.sub("", str(raw_text or "")).strip()
    if not cleaned:
        return None

    fence = _CODE_FENCE_FULL_RE.fullmatch(cleaned)
    if fence:
        cleaned = fence.group(1).strip()

    if not cleaned.startswith("{") or not cleaned.endswith("}"):
        return None

    try:
        parsed = json.loads(cleaned, parse_constant=_reject_json_constant)
    except Exception:
        return None
    if isinstance(parsed, dict) and parsed:
        return parsed
    return None


def build_error_pair_result(reason: str) -> dict[str, Any]:
    return {
        "relazione": "informazioni_insufficienti",
        "accorpare": False,
        "confidenza": 0.0,
        "descrizione_comune": "",
        "motivazione": reason,
        "valid_json": False,
        "decision": DECISION_REVIEW_REQUIRED,
        "error_reason": reason,
    }


def build_error_anomaly_result(fallback_text: str, reason: str) -> dict[str, Any]:
    return {
        "componente": "",
        "asse": "",
        "codice_allarme": "",
        "sintomo": fallback_text,
        "modalita_guasto": "",
        "condizione_operativa": "",
        "causa_ipotetica": "",
        "causa_confermata": "",
        "intervento_correttivo": "",
        "descrizione_sintetica": fallback_text[:120],
        "categoria_tecnica": "Non classificata",
        "confidenza": 0.0,
        "valid_json": False,
        "decision": DECISION_REVIEW_REQUIRED,
        "error_reason": reason,
    }


def build_error_cluster_result(representative_text: str, reason: str) -> dict[str, Any]:
    return {
        "coerente": False,
        "descrizione_sintetica": representative_text,
        "componenti_coinvolti": "",
        "sintesi_sintomo": "",
        "intervento_tipico": "",
        "note_validazione": reason,
        "valid_json": False,
        "decision": DECISION_REVIEW_REQUIRED,
        "error_reason": reason,
    }


def validate_pair_payload(payload: dict[str, Any] | None) -> dict[str, Any]:
    key_err = _check_schema_keys(payload, PAIR_EVAL_SCHEMA["required"])
    if key_err is not None:
        return build_error_pair_result(
            "Output LLM non interpretabile come JSON valido." if payload is None else key_err
        )
    assert isinstance(payload, dict)

    raw_rel = payload["relazione"]
    raw_acc = payload["accorpare"]
    raw_desc = payload["descrizione_comune"]
    raw_mot = payload["motivazione"]

    if not isinstance(raw_rel, str):
        return build_error_pair_result("Campo 'relazione' non stringa.")
    rel = raw_rel.strip().lower()
    if rel not in PAIR_STATES:
        return build_error_pair_result(f"Valore 'relazione' non ammesso: {raw_rel!r}.")

    if not isinstance(raw_acc, bool):
        return build_error_pair_result("Campo 'accorpare' non booleano.")

    if not isinstance(raw_desc, str) or not isinstance(raw_mot, str):
        return build_error_pair_result("Campi testuali ('descrizione_comune'/'motivazione') non stringa.")

    try:
        conf = _normalize_confidence(payload["confidenza"])
    except ValueError as exc:
        return build_error_pair_result(str(exc))

    accorpare = raw_acc and rel == "equivalente"
    if rel == "equivalente":
        decision = DECISION_ACCEPTED if accorpare else DECISION_REVIEW_REQUIRED
    elif rel in {"correlata_differente", "non_correlata"}:
        decision = DECISION_REJECTED
    else:
        decision = DECISION_REVIEW_REQUIRED

    return {
        "relazione": rel,
        "accorpare": accorpare,
        "confidenza": conf,
        "descrizione_comune": raw_desc.strip(),
        "motivazione": raw_mot.strip(),
        "valid_json": True,
        "decision": decision,
        "error_reason": "",
    }


def validate_anomaly_payload(payload: dict[str, Any] | None, fallback_text: str) -> dict[str, Any]:
    key_err = _check_schema_keys(
        payload,
        ANOMALY_SCHEMA["required"],
        optional_keys=_ANOMALY_OPTIONAL_KEYS,
    )
    if key_err is not None:
        return build_error_anomaly_result(
            fallback_text,
            "Output LLM non interpretabile come JSON valido." if payload is None else key_err,
        )
    assert isinstance(payload, dict)

    str_fields = (
        "componente",
        "asse",
        "codice_allarme",
        "sintomo",
        "causa_ipotetica",
        "intervento_correttivo",
        "descrizione_sintetica",
        "categoria_tecnica",
    )
    for field_name in str_fields:
        if not isinstance(payload[field_name], str):
            return build_error_anomaly_result(fallback_text, f"Campo '{field_name}' non stringa.")

    for opt_name in _ANOMALY_OPTIONAL_KEYS:
        if opt_name in payload and not isinstance(payload[opt_name], str):
            return build_error_anomaly_result(fallback_text, f"Campo '{opt_name}' non stringa.")

    try:
        conf = _normalize_confidence(payload["confidenza"])
    except ValueError as exc:
        return build_error_anomaly_result(fallback_text, str(exc))

    sintomo = payload["sintomo"].strip() or fallback_text
    desc_sint = payload["descrizione_sintetica"].strip() or fallback_text[:120]
    cat_tec = payload["categoria_tecnica"].strip() or "Non classificata"
    decision = DECISION_ACCEPTED if conf > 0.0 else DECISION_REVIEW_REQUIRED

    return {
        "componente": payload["componente"].strip(),
        "asse": payload["asse"].strip(),
        "codice_allarme": payload["codice_allarme"].strip(),
        "sintomo": sintomo,
        "modalita_guasto": str(payload.get("modalita_guasto", "") or "").strip(),
        "condizione_operativa": str(payload.get("condizione_operativa", "") or "").strip(),
        "causa_ipotetica": payload["causa_ipotetica"].strip(),
        "causa_confermata": str(payload.get("causa_confermata", "") or "").strip(),
        "intervento_correttivo": payload["intervento_correttivo"].strip(),
        "descrizione_sintetica": desc_sint,
        "categoria_tecnica": cat_tec,
        "confidenza": conf,
        "valid_json": True,
        "decision": decision,
        "error_reason": "",
    }


def validate_cluster_payload(payload: dict[str, Any] | None, representative_text: str) -> dict[str, Any]:
    key_err = _check_schema_keys(payload, CLUSTER_VALIDATION_SCHEMA["required"])
    if key_err is not None:
        return build_error_cluster_result(
            representative_text,
            "Validazione gruppo non disponibile (output LLM assente o non valido)."
            if payload is None
            else key_err,
        )
    assert isinstance(payload, dict)

    raw_coerente = payload["coerente"]
    if not isinstance(raw_coerente, bool):
        return build_error_cluster_result(representative_text, "Campo 'coerente' non booleano.")

    str_fields = (
        "descrizione_sintetica",
        "componenti_coinvolti",
        "sintesi_sintomo",
        "intervento_tipico",
        "note_validazione",
    )
    for field_name in str_fields:
        if not isinstance(payload[field_name], str):
            return build_error_cluster_result(representative_text, f"Campo '{field_name}' non stringa.")

    decision = DECISION_ACCEPTED if raw_coerente else DECISION_REJECTED
    return {
        "coerente": raw_coerente,
        "descrizione_sintetica": payload["descrizione_sintetica"].strip() or representative_text,
        "componenti_coinvolti": payload["componenti_coinvolti"].strip(),
        "sintesi_sintomo": payload["sintesi_sintomo"].strip(),
        "intervento_tipico": payload["intervento_tipico"].strip(),
        "note_validazione": payload["note_validazione"].strip(),
        "valid_json": True,
        "decision": decision,
        "error_reason": "",
    }

