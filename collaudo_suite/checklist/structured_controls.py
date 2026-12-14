"""Generazione e gestione dei controlli operativi strutturati (§15, §16).

Autore: Enrico Martini
Versione iniziale: 0.0.1
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from .procedures import ProcedureResolution, TechnicalProcedureLibrary

MISSING_TECH_DATA_LABEL = "Dato tecnico non disponibile – Richiesta validazione dell'operatore"
CONFLICT_TECH_DATA_LABEL = "Conflitto tra fonti tecniche – Richiesta decisione dell'operatore"

ORIGIN_AI_GENERATED = "AI_GENERATED"
ORIGIN_APPROVED_PROCEDURE = "APPROVED_PROCEDURE"
ORIGIN_OPERATOR_VALIDATED = "OPERATOR_VALIDATED"

VALIDATION_NEEDS_OPERATOR = "Generato (AI/Regole) - Da validare"
VALIDATION_APPROVED_PROC = "Basato su procedura approvata (da confermare in collaudo)"
VALIDATION_CONFLICT = "Conflitto fonti tecniche - Richiesta decisione operatore"
VALIDATION_OPERATOR_OK = "Validato operatore"

_HAZARD_RE = re.compile(
    r"\b(emergenz[ae]|ripar[io]|protezion[ei]|barriera|interblocco|laser|alta\s+tensione|"
    r"400\s*v|230\s*v|quadro\s+elettrico|mandrino\s+in\s+rotazione|movimento\s+non\s+comandato|"
    r"schiacciamento|taglio|scoppio|sovrapressione|fuga\s+olio|esclusione\s+sicurezza)\b",
    re.IGNORECASE,
)

_COMPONENT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Asse X", re.compile(r"\bass[ei]\s*x\b", re.IGNORECASE)),
    ("Asse Y", re.compile(r"\bass[ei]\s*y\b", re.IGNORECASE)),
    ("Asse Z", re.compile(r"\bass[ei]\s*z\b", re.IGNORECASE)),
    ("Asse A", re.compile(r"\bass[ei]\s*a\b", re.IGNORECASE)),
    ("Asse C", re.compile(r"\bass[ei]\s*c\b", re.IGNORECASE)),
    ("Elettromandrino / Mandrino", re.compile(r"\b(elettro)?mandrin[oi]\b", re.IGNORECASE)),
    ("Circuito di emergenza e sicurezze", re.compile(r"\b(emergenz[ae]|fungo|ripar[io]|interblocc[oi]|barriera)\b", re.IGNORECASE)),
    ("Impianto idraulico / centralina", re.compile(r"\b(centralina\s+idraulica|idraulic[oa]|olio|pressostato\s+olio)\b", re.IGNORECASE)),
    ("Impianto pneumatico", re.compile(r"\b(pneumatic[oa]|aria\s+compressa|elettrovalvol[ae]|ventos[ae])\b", re.IGNORECASE)),
    ("Sensore / Finecorsa", re.compile(r"\b(sensor[ei]|finecorsa|microinterruttore|fotocellula|tastatore)\b", re.IGNORECASE)),
    ("Encoder / Riga ottica", re.compile(r"\b(encoder|riga\s+ottica|trasduttore)\b", re.IGNORECASE)),
    ("Magazzino utensili / Cambio utensile", re.compile(r"\b(magazzino\s+utensil[ei]|cambio\s+utensile|pinza\s+utensile)\b", re.IGNORECASE)),
    ("Riduttore / Trasmissione", re.compile(r"\b(riduttor[ei]|cremaglier[ae]|pignone|vite\s+a\s+ricircolo|cuscinett[oi])\b", re.IGNORECASE)),
    ("Guide / Pattini / Soffietti", re.compile(r"\b(guid[ae]|pattin[oi]|soffiett[oi]|raschiaolio)\b", re.IGNORECASE)),
    ("CNC / Quadro elettrico / PLC", re.compile(r"\b(cnc|plc|inverter|azionamento|quadro\s+elettrico|connettor[ei])\b", re.IGNORECASE)),
)

_SYMPTOM_TEMPLATES: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (
        re.compile(r"\b(perdita|trafilamento|gocciolamento|fuga)\b", re.IGNORECASE),
        "Controllo tenuta e integrità circuito",
        "Ispezionare raccordi, guarnizioni, tubazioni e collettori interessati per escludere perdite o trafilamenti in condizioni statiche e di esercizio controllato.",
    ),
    (
        re.compile(r"\b(non\s+interviene|mancato\s+intervento|non\s+rileva|non\s+legge|guast[oa]|difettos[oa])\b", re.IGNORECASE),
        "Controllo stato segnale e fissaggio trasduttore",
        "Verificare integrità meccanica, corretto fissaggio, allineamento, cablaggio e cambio di stato logico/analogico del dispositivo rispetto allo stato di riposo e attivazione.",
    ),
    (
        re.compile(r"\b(gioco|allentat[oa]|vibrazion[ei]|rumoros)\b", re.IGNORECASE),
        "Controllo serraggio meccanico e assenza giochi anomali",
        "Verificare il serraggio degli elementi di fissaggio, l'integrità dei componenti di trasmissione/scorrimento e l'assenza di giochi o vibrazioni anomale secondo procedura approvata.",
    ),
    (
        re.compile(r"\b(fuori\s+tolleranza|errore\s+quota|derive|precisione|planarità|ortogonalità)\b", re.IGNORECASE),
        "Controllo geometrico e verifica scostamento dimensionale",
        "Eseguire il controllo dimensionale/geometrico sull'elemento interessato con strumentazione tarata confrontando i valori rilevati con i limiti della procedura approvata.",
    ),
    (
        re.compile(r"\b(allarme|errore|fault|blocco)\b", re.IGNORECASE),
        "Controllo diagnostica allarmi e condizioni di ripristino",
        "Verificare la presenza/assenza di allarmi attivi o storici su CNC/PLC, la coerenza dei segnali di ingresso/uscita e l'integrità delle connessioni del sottosistema segnalato.",
    ),
    (
        re.compile(r"\b(pressione|portata|livello|temperatura)\b", re.IGNORECASE),
        "Controllo parametro di processo e regolazione",
        "Verificare il valore di esercizio e la stabilità del parametro indicato confrontando la lettura della strumentazione con la procedura tecnica approvata.",
    ),
)


def _clean_text_line(value: object) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    text = re.sub(r"^(?:(?:[-•*\u2022]+|\d+[.)]+)\s*)+", "", text).strip()
    return text


def _detect_component(text: str) -> str:
    for label, rx in _COMPONENT_PATTERNS:
        if rx.search(text):
            return label
    return "Sottosistema da identificare"


def _is_hazardous_context(text: str, category: str = "") -> bool:
    if "sicurezza" in str(category or "").casefold():
        return True
    return bool(_HAZARD_RE.search(text or ""))


def _make_control_id(origin_anomaly: str, component: str, machine_config: str) -> str:
    seed = f"{origin_anomaly.strip().casefold()}|{component.casefold()}|{machine_config.casefold()}"
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8].upper()
    return f"CTRL-{digest}"


@dataclass(slots=True)
class StructuredControl:
    """Controllo operativo strutturato completo (5W+1H, tolleranze, procedure, validazione)."""

    control_id: str
    title: str
    machine_config: str = ""
    component: str = ""
    origin_anomaly: str = ""
    what_check: str = ""
    why_check: str = ""
    who_role: str = ""
    when_phase: str = ""
    where_location: str = ""
    how_method: str = MISSING_TECH_DATA_LABEL
    test_conditions: str = MISSING_TECH_DATA_LABEL
    instrumentation: str = MISSING_TECH_DATA_LABEL
    unit_of_measure: str = MISSING_TECH_DATA_LABEL
    acceptance_criteria: str = MISSING_TECH_DATA_LABEL
    tolerance: str = MISSING_TECH_DATA_LABEL
    required_evidence: str = MISSING_TECH_DATA_LABEL
    reference_procedure: str = MISSING_TECH_DATA_LABEL
    reference_revision: str = MISSING_TECH_DATA_LABEL
    reference_section: str = ""
    procedure_citations: list[str] = field(default_factory=list)
    map_tickets: list[str] = field(default_factory=list)
    anomaly_frequency: str = "1 occorrenza"
    criticality: str = "Da valutare (richiesta validazione operatore)"
    validation_status: str = VALIDATION_NEEDS_OPERATOR
    origin_kind: str = ORIGIN_AI_GENERATED
    safety_warning: str = ""
    conflicts: list[str] = field(default_factory=list)
    validated_by: str = ""
    validated_at: str = ""
    validation_notes: str = ""

    def mark_operator_validated(self, operator_name: str, notes: str = "") -> None:
        self.origin_kind = ORIGIN_OPERATOR_VALIDATED
        self.validation_status = VALIDATION_OPERATOR_OK
        self.validated_by = str(operator_name or "").strip() or "Operatore"
        self.validated_at = datetime.now().isoformat(timespec="seconds")
        if notes.strip():
            self.validation_notes = notes.strip()

    def compact_text(self) -> str:
        """Restituisce testo operativo leggibile per la cella Controllo nella tabella Checklist."""
        base = self.what_check or self.title
        if self.component and self.component != "Sottosistema da identificare" and self.component.casefold() not in base.casefold():
            base = f"[{self.component}] {base}"
        if self.safety_warning:
            base = f"[SICUREZZA] {base}"
        return base

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> StructuredControl:
        tickets_raw = payload.get("map_tickets", [])
        tickets = [str(t).strip() for t in tickets_raw if str(t).strip()] if isinstance(tickets_raw, Sequence) and not isinstance(tickets_raw, str) else ([str(tickets_raw).strip()] if tickets_raw else [])
        cites_raw = payload.get("procedure_citations", [])
        cites = [str(c).strip() for c in cites_raw if str(c).strip()] if isinstance(cites_raw, Sequence) and not isinstance(cites_raw, str) else []
        conflicts_raw = payload.get("conflicts", [])
        conflicts = [str(c).strip() for c in conflicts_raw if str(c).strip()] if isinstance(conflicts_raw, Sequence) and not isinstance(conflicts_raw, str) else []
        return cls(
            control_id=str(payload.get("control_id", "") or ""),
            title=str(payload.get("title", "") or ""),
            machine_config=str(payload.get("machine_config", "") or ""),
            component=str(payload.get("component", "") or ""),
            origin_anomaly=str(payload.get("origin_anomaly", "") or ""),
            what_check=str(payload.get("what_check", "") or ""),
            why_check=str(payload.get("why_check", "") or ""),
            who_role=str(payload.get("who_role", "") or ""),
            when_phase=str(payload.get("when_phase", "") or ""),
            where_location=str(payload.get("where_location", "") or ""),
            how_method=str(payload.get("how_method", "") or MISSING_TECH_DATA_LABEL),
            test_conditions=str(payload.get("test_conditions", "") or MISSING_TECH_DATA_LABEL),
            instrumentation=str(payload.get("instrumentation", "") or MISSING_TECH_DATA_LABEL),
            unit_of_measure=str(payload.get("unit_of_measure", "") or MISSING_TECH_DATA_LABEL),
            acceptance_criteria=str(payload.get("acceptance_criteria", "") or MISSING_TECH_DATA_LABEL),
            tolerance=str(payload.get("tolerance", "") or MISSING_TECH_DATA_LABEL),
            required_evidence=str(payload.get("required_evidence", "") or MISSING_TECH_DATA_LABEL),
            reference_procedure=str(payload.get("reference_procedure", "") or MISSING_TECH_DATA_LABEL),
            reference_revision=str(payload.get("reference_revision", "") or MISSING_TECH_DATA_LABEL),
            reference_section=str(payload.get("reference_section", "") or ""),
            procedure_citations=cites,
            map_tickets=tickets,
            anomaly_frequency=str(payload.get("anomaly_frequency", "1 occorrenza") or "1 occorrenza"),
            criticality=str(payload.get("criticality", "") or "Da valutare (richiesta validazione operatore)"),
            validation_status=str(payload.get("validation_status", VALIDATION_NEEDS_OPERATOR) or VALIDATION_NEEDS_OPERATOR),
            origin_kind=str(payload.get("origin_kind", ORIGIN_AI_GENERATED) or ORIGIN_AI_GENERATED),
            safety_warning=str(payload.get("safety_warning", "") or ""),
            conflicts=conflicts,
            validated_by=str(payload.get("validated_by", "") or ""),
            validated_at=str(payload.get("validated_at", "") or ""),
            validation_notes=str(payload.get("validation_notes", "") or ""),
        )


def build_structured_control(
    *,
    origin_anomaly: str,
    title: str = "",
    machine_config: str = "",
    category: str = "",
    technical_codes: str = "",
    occurrences: int = 1,
    involved_orders: object = None,
    responsible: str = "",
    tickets: Sequence[str] | str = (),
    symptom: str = "",
    failure_mode: str = "",
    operating_condition: str = "",
    confirmed_cause: str = "",
    corrective_action: str = "",
    llm_only: bool = False,
    procedure_library: TechnicalProcedureLibrary | None = None,
    test_phase: str = "",
    control_type: str = "",
) -> StructuredControl:
    """Trasforma un'anomalia o un suggerimento in controllo operativo strutturato (§15).

    Non inventa tolleranze o procedure: senza fonte tecnica approvata o validazione
    esplicita imposta sempre ``MISSING_TECH_DATA_LABEL``.
    """
    anomaly_clean = _clean_text_line(origin_anomaly)
    combined_context = " | ".join(
        p for p in (anomaly_clean, symptom, failure_mode, technical_codes, category) if p
    )
    component = _detect_component(combined_context)
    if technical_codes and technical_codes.strip():
        where_location = f"{component} (cod. {technical_codes.strip()})"
    else:
        where_location = component

    hazardous = _is_hazardous_context(combined_context, category)

    # Titolo e WHAT operativi (senza anteporre meccanicamente "Verificare " al testo grezzo)
    matched_title = ""
    matched_what = ""
    for rx, tmpl_title, tmpl_what in _SYMPTOM_TEMPLATES:
        if rx.search(combined_context):
            matched_title = f"{tmpl_title} — {component}"
            matched_what = f"{tmpl_what} Riferimento anomalia: {anomaly_clean}."
            break

    if not matched_title:
        clean_title = _clean_text_line(title)
        if clean_title and not clean_title.casefold().startswith("verificare:"):
            matched_title = f"{clean_title} — {component}"
        else:
            matched_title = f"Controllo operativo funzionale — {component}"
    if not matched_what:
        if corrective_action and not hazardous:
            matched_what = (
                f"Controllare {component.lower()} in relazione al fenomeno '{anomaly_clean}'; "
                f"eseguire riscontro finale rispetto all'azione tipica segnalata ({_clean_text_line(corrective_action)})."
            )
        else:
            matched_what = (
                f"Controllare stato, integrità e corretto comportamento funzionale di {component.lower()} "
                f"a fronte dell'anomalia segnalata: {anomaly_clean}."
            )

    if title and _clean_text_line(title) and not _clean_text_line(title).casefold().startswith("verificare:"):
        final_title = _clean_text_line(title)
    else:
        final_title = matched_title

    # Frequenza reale
    occ_num = max(1, int(occurrences or 1))
    freq_parts = [f"{occ_num} occorrenz{'a' if occ_num == 1 else 'e'}"]
    if isinstance(involved_orders, int) and involved_orders > 0:
        freq_parts.append(f"{involved_orders} commess{'a' if involved_orders == 1 else 'e'}")
    frequency_label = " / ".join(freq_parts)

    # WHY – Motivazione tecnica reale
    why_parts = [f"Prevenire la ricorrenza dell'anomalia ({frequency_label})."]
    if hazardous:
        why_parts.insert(0, "Controllo critico per la sicurezza operativa macchina/operatore.")
    if confirmed_cause and confirmed_cause.strip() and confirmed_cause.strip().upper() != "N/D":
        why_parts.append(f"Causa confermata registrata: {confirmed_cause.strip()}.")
    elif failure_mode and failure_mode.strip():
        why_parts.append(f"Modalità di guasto rilevata: {failure_mode.strip()}.")
    why_check = " ".join(why_parts)

    # WHO / WHEN
    who_role = responsible.strip() if responsible and responsible.strip() and responsible.strip().upper() != "N/D" else "Collaudatore / Responsabile collaudo (da confermare)"
    when_phase = test_phase.strip() or ("Pre-avviamento / Sicurezze" if hazardous else (operating_condition.strip() or "Collaudo funzionale (da confermare)"))

    # Criticità: mai gravità definitiva automatica basata solo su LLM (§17)
    if "sicurezza" in str(category or "").casefold():
        criticality = "Alta (regola Sicurezza — richiesta validazione operatore)"
    elif occ_num >= 3:
        criticality = f"Media-Alta (ricorrente: {occ_num} occorrenze — da validare)"
    elif llm_only:
        criticality = "Stima preliminare AI — Richiesta validazione dell'operatore"
    else:
        criticality = "Standard — Da validare in collaudo"

    # Risoluzione procedura tecnica approvata (§16)
    resolution = ProcedureResolution()
    if procedure_library is not None:
        resolution = procedure_library.resolve_for_control(
            combined_context,
            machine_model=machine_config,
            component=component,
            test_phase=test_phase,
            control_type=control_type,
        )

    conflicts = [c.message for c in resolution.conflicts]
    safety_warning = ""
    if hazardous and not resolution.matched_sections:
        safety_warning = (
            "ATTENZIONE SICUREZZA: non eseguire manovre attive, sblocchi o esclusioni di protezioni "
            "basandosi solo sulla descrizione del guasto. Richiedere procedura approvata o istruzioni di sicurezza."
        )

    if resolution.has_conflict:
        validation_status = VALIDATION_CONFLICT
        origin_kind = ORIGIN_AI_GENERATED
        how_method = resolution.method_text or CONFLICT_TECH_DATA_LABEL
        tolerance = resolution.tolerance_text or CONFLICT_TECH_DATA_LABEL
        acceptance_criteria = resolution.acceptance_criteria or CONFLICT_TECH_DATA_LABEL
        instrumentation = resolution.instrumentation or MISSING_TECH_DATA_LABEL
        unit_of_measure = resolution.unit_of_measure or MISSING_TECH_DATA_LABEL
        test_conditions = resolution.test_conditions or MISSING_TECH_DATA_LABEL
        required_evidence = resolution.required_evidence or MISSING_TECH_DATA_LABEL
        reference_procedure = " ; ".join(resolution.citations) or MISSING_TECH_DATA_LABEL
        reference_revision = resolution.reference_revision or MISSING_TECH_DATA_LABEL
        reference_section = resolution.reference_section
    elif resolution.matched_sections:
        validation_status = VALIDATION_APPROVED_PROC
        origin_kind = ORIGIN_APPROVED_PROCEDURE
        how_method = resolution.method_text or MISSING_TECH_DATA_LABEL
        tolerance = resolution.tolerance_text or MISSING_TECH_DATA_LABEL
        acceptance_criteria = resolution.acceptance_criteria or MISSING_TECH_DATA_LABEL
        instrumentation = resolution.instrumentation or MISSING_TECH_DATA_LABEL
        unit_of_measure = resolution.unit_of_measure or MISSING_TECH_DATA_LABEL
        test_conditions = resolution.test_conditions or (operating_condition.strip() or MISSING_TECH_DATA_LABEL)
        required_evidence = resolution.required_evidence or MISSING_TECH_DATA_LABEL
        reference_procedure = resolution.reference_procedure or MISSING_TECH_DATA_LABEL
        reference_revision = resolution.reference_revision or MISSING_TECH_DATA_LABEL
        reference_section = resolution.reference_section
        if resolution.safety_notes:
            safety_warning = resolution.safety_notes
    else:
        validation_status = VALIDATION_NEEDS_OPERATOR
        origin_kind = ORIGIN_AI_GENERATED
        if hazardous:
            how_method = f"NON eseguire manovre attive senza procedura approvata. {MISSING_TECH_DATA_LABEL}"
        else:
            how_method = MISSING_TECH_DATA_LABEL
        tolerance = MISSING_TECH_DATA_LABEL
        acceptance_criteria = MISSING_TECH_DATA_LABEL
        instrumentation = MISSING_TECH_DATA_LABEL
        unit_of_measure = MISSING_TECH_DATA_LABEL
        test_conditions = operating_condition.strip() or MISSING_TECH_DATA_LABEL
        required_evidence = MISSING_TECH_DATA_LABEL
        reference_procedure = MISSING_TECH_DATA_LABEL
        reference_revision = MISSING_TECH_DATA_LABEL
        reference_section = ""

    if isinstance(tickets, str):
        map_tickets = [t.strip() for t in re.split(r"[,;\s]+", tickets) if t.strip()]
    else:
        map_tickets = [str(t).strip() for t in tickets if str(t).strip()]

    return StructuredControl(
        control_id=_make_control_id(anomaly_clean, component, machine_config),
        title=final_title,
        machine_config=machine_config.strip() or "Non specificata",
        component=component,
        origin_anomaly=anomaly_clean,
        what_check=matched_what,
        why_check=why_check,
        who_role=who_role,
        when_phase=when_phase,
        where_location=where_location,
        how_method=how_method,
        test_conditions=test_conditions,
        instrumentation=instrumentation,
        unit_of_measure=unit_of_measure,
        acceptance_criteria=acceptance_criteria,
        tolerance=tolerance,
        required_evidence=required_evidence,
        reference_procedure=reference_procedure,
        reference_revision=reference_revision,
        reference_section=reference_section,
        procedure_citations=list(resolution.citations),
        map_tickets=map_tickets,
        anomaly_frequency=frequency_label,
        criticality=criticality,
        validation_status=validation_status,
        origin_kind=origin_kind,
        safety_warning=safety_warning,
        conflicts=conflicts,
    )
