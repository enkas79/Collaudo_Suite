"""Prompt tecnici strutturati, JSON Schema e validatori per ragionamento LLM locale."""
from __future__ import annotations

import json
import re
from typing import Any

PROMPT_VERSION = "1.1.0"

PAIR_STATES = {
    "equivalente",
    "correlata_differente",
    "non_correlata",
    "informazioni_insufficienti",
}

ANOMALY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "componente": {"type": "string"},
        "asse": {"type": "string"},
        "codice_allarme": {"type": "string"},
        "sintomo": {"type": "string"},
        "causa_ipotetica": {"type": "string"},
        "intervento_correttivo": {"type": "string"},
        "descrizione_sintetica": {"type": "string"},
        "categoria_tecnica": {"type": "string"},
        "confidenza": {"type": "number"},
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
        "confidenza": {"type": "number"},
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
        "Distingui chiaramente sintomo, ipotesi causale (solo se deducibile) e intervento correttivo.\n"
        "Rispondi ESCLUSIVAMENTE con un oggetto JSON valido con queste chiavi esatte:\n"
        '{"componente":"","asse":"","codice_allarme":"","sintomo":"","causa_ipotetica":"",'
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
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def extract_json_object(raw_text: str) -> dict[str, Any] | None:
    """Estrae in modo sicuro un oggetto JSON da output LLM anche con <think> o markdown fence."""
    cleaned = _THINK_RE.sub("", str(raw_text or "")).strip()
    fence = _CODE_FENCE_RE.search(cleaned)
    if fence:
        cleaned = fence.group(1).strip()

    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end > start:
        snippet = cleaned[start : end + 1]
        try:
            parsed = json.loads(snippet)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return None


def validate_pair_payload(payload: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {
            "relazione": "informazioni_insufficienti",
            "accorpare": False,
            "confidenza": 0.0,
            "descrizione_comune": "",
            "motivazione": "Output LLM non interpretabile come JSON valido.",
            "valid_json": False,
        }
    rel = str(payload.get("relazione", "informazioni_insufficienti")).strip().lower()
    if rel not in PAIR_STATES:
        rel = "informazioni_insufficienti"
    accorpare = bool(payload.get("accorpare", False)) and rel == "equivalente"
    try:
        conf = max(0.0, min(100.0, float(payload.get("confidenza", 0.0))))
        if conf <= 1.0 and float(payload.get("confidenza", 0.0)) > 0:
            conf *= 100.0
    except (TypeError, ValueError):
        conf = 0.0
    return {
        "relazione": rel,
        "accorpare": accorpare,
        "confidenza": round(conf, 1),
        "descrizione_comune": str(payload.get("descrizione_comune", "") or "").strip(),
        "motivazione": str(payload.get("motivazione", "") or "").strip(),
        "valid_json": True,
    }


def validate_anomaly_payload(payload: dict[str, Any] | None, fallback_text: str) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {
            "componente": "",
            "asse": "",
            "codice_allarme": "",
            "sintomo": fallback_text,
            "causa_ipotetica": "",
            "intervento_correttivo": "",
            "descrizione_sintetica": fallback_text[:120],
            "categoria_tecnica": "Non classificata",
            "confidenza": 0.0,
            "valid_json": False,
        }
    try:
        conf = max(0.0, min(100.0, float(payload.get("confidenza", 0.0))))
        if conf <= 1.0 and float(payload.get("confidenza", 0.0)) > 0:
            conf *= 100.0
    except (TypeError, ValueError):
        conf = 0.0
    return {
        "componente": str(payload.get("componente", "") or "").strip(),
        "asse": str(payload.get("asse", "") or "").strip(),
        "codice_allarme": str(payload.get("codice_allarme", "") or "").strip(),
        "sintomo": str(payload.get("sintomo", "") or fallback_text).strip(),
        "causa_ipotetica": str(payload.get("causa_ipotetica", "") or "").strip(),
        "intervento_correttivo": str(payload.get("intervento_correttivo", "") or "").strip(),
        "descrizione_sintetica": str(payload.get("descrizione_sintetica", "") or fallback_text[:120]).strip(),
        "categoria_tecnica": str(payload.get("categoria_tecnica", "") or "Non classificata").strip(),
        "confidenza": round(conf, 1),
        "valid_json": True,
    }


def validate_cluster_payload(payload: dict[str, Any] | None, representative_text: str) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {
            "coerente": True,
            "descrizione_sintetica": representative_text,
            "componenti_coinvolti": "",
            "sintesi_sintomo": "",
            "intervento_tipico": "",
            "note_validazione": "Fallback deterministico (output LLM assente o non valido).",
            "valid_json": False,
        }
    return {
        "coerente": bool(payload.get("coerente", True)),
        "descrizione_sintetica": str(payload.get("descrizione_sintetica", "") or representative_text).strip(),
        "componenti_coinvolti": str(payload.get("componenti_coinvolti", "") or "").strip(),
        "sintesi_sintomo": str(payload.get("sintesi_sintomo", "") or "").strip(),
        "intervento_tipico": str(payload.get("intervento_tipico", "") or "").strip(),
        "note_validazione": str(payload.get("note_validazione", "") or "").strip(),
        "valid_json": True,
    }
