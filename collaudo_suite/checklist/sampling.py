"""Campionamento MAP basato sul rischio e tracciabilità audit (§17).

Autore: Enrico Martini
Versione iniziale: 0.0.1
"""

from __future__ import annotations

import hashlib
import random
import re
import secrets
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from ..analyzer.classification import ClassificationRules
from .core import (
    ChecklistItem,
    _find_header_index_any,
    _find_map_date_index,
    _find_map_header_row,
    _map_filter_matches,
    _map_row_metadata,
    _map_status_is_rejected,
    _norm_key,
    _row_value,
    _xlsx_rows_for_path,
    build_ticket_url,
    clean_text,
    map_period_bounds,
    sample_items_from_pool,
)
from .procedures import TechnicalProcedureLibrary
from .structured_controls import MISSING_TECH_DATA_LABEL, build_structured_control

SAMPLING_MODE_RANDOM = "random"
SAMPLING_MODE_RISK_MIXED = "risk_mixed"

MANDATORY_SAFETY_DEFINITIONS: tuple[dict[str, str], ...] = (
    {
        "title": "Verifica integrità circuito e funghi di arresto d'emergenza",
        "component": "Circuito di emergenza e sicurezze",
        "what": "Controllare integrità fisica, accessibilità e stato di ripristino di tutti i pulsanti di arresto d'emergenza prima dell'avviamento secondo procedura di sicurezza approvata.",
        "why": "Controllo obbligatorio di sicurezza non soggetto a campionamento.",
    },
    {
        "title": "Verifica integrità ripari mobili, interblocchi e barriere di protezione",
        "component": "Circuito di emergenza e sicurezze",
        "what": "Controllare fissaggio meccanico dei ripari, integrità delle barriere ottiche/interblocchi e segnalazione stato su diagnostica CNC secondo procedura approvata.",
        "why": "Controllo obbligatorio di sicurezza non soggetto a campionamento.",
    },
    {
        "title": "Verifica isolamento e assenza pressioni/energie residue su impianti ausiliari",
        "component": "Impianto pneumatico / idraulico",
        "what": "Controllare assenza di perdite, stato valvole di scarico energia e conformità pressioni nominali a manometro secondo scheda sicurezza approvata.",
        "why": "Controllo obbligatorio di sicurezza non soggetto a campionamento.",
    },
)


@dataclass(slots=True)
class RiskSamplingConfig:
    mode: str = SAMPLING_MODE_RANDOM
    total_target_count: int = 3
    critical_quota: int = 1
    recurrent_quota: int = 1
    recent_quota: int = 1
    random_quota: int = 1
    recent_days: int = 30
    random_seed: int | None = None
    include_mandatory_safety: bool = True

    def normalized_quotas(self, target_total: int) -> dict[str, int]:
        total = max(0, int(target_total))
        raw = {
            "critical": max(0, int(self.critical_quota)),
            "recurrent": max(0, int(self.recurrent_quota)),
            "recent": max(0, int(self.recent_quota)),
            "random": max(0, int(self.random_quota)),
        }
        if total == 0:
            return dict.fromkeys(raw, 0)
        raw_sum = sum(raw.values())
        if raw_sum <= 0:
            return {"critical": 0, "recurrent": 0, "recent": 0, "random": total}
        if raw_sum == total:
            return raw

        # Riscala proporzionalmente al totale richiesto preservando l'ordine di priorità rischio.
        scaled: dict[str, int] = {}
        remainders: list[tuple[float, int, str]] = []
        allocated = 0
        for idx, bucket in enumerate(("critical", "recurrent", "recent", "random")):
            exact = raw[bucket] * total / raw_sum
            floor_val = int(exact)
            scaled[bucket] = floor_val
            allocated += floor_val
            remainders.append((exact - floor_val, -idx, bucket))
        remainders.sort(reverse=True)
        for _, _, bucket in remainders[: max(0, total - allocated)]:
            scaled[bucket] += 1
        return scaled


@dataclass(slots=True)
class MapPoolCandidate:
    item: ChecklistItem
    ticket_date: date | None = None
    commercial_code: str = ""
    occurrences_hint: int = 1
    is_critical_rule: bool = False
    llm_only_severity: bool = False


@dataclass(slots=True)
class MapPopulationStats:
    dataset_version: str = "N/D"
    total_rows_read: int = 0
    rejected_status_count: int = 0
    empty_title_count: int = 0
    out_of_period_count: int = 0
    filter_mismatch_count: int = 0
    duplicate_skipped_count: int = 0
    eligible_pool_size: int = 0


@dataclass(slots=True)
class SamplingAudit:
    mode: str
    seed: int
    dataset_version: str
    filters: dict[str, Any] = field(default_factory=dict)
    population: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def summary_line(self) -> str:
        pop = self.population
        return (
            f"Modalità={self.mode} | Seed={self.seed} | Dataset={self.dataset_version} | "
            f"Popolazione MAP={pop.get('eligible_pool_size', 0)}/{pop.get('total_rows_read', 0)} "
            f"(Obb:{pop.get('mandatory_included', 0)}, Crit:{pop.get('critical_selected', 0)}, "
            f"Ric:{pop.get('recurrent_selected', 0)}, Rec:{pop.get('recent_selected', 0)}, "
            f"Cas:{pop.get('random_selected', 0)})"
        )


def compute_dataset_version(path: str | Path | None) -> str:
    if path is None:
        return "N/D"
    p = Path(path)
    if not p.is_file():
        return "N/D"
    h = hashlib.sha256()
    with open(p, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)
    stat = p.stat()
    return f"{p.name}@{h.hexdigest()[:12]} ({stat.st_size}B)"


def _normalize_topic_key(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9à-öø-ÿ]+", " ", str(text or "").casefold()).strip()
    tokens = [w for w in cleaned.split() if len(w) >= 3]
    return " ".join(tokens[:6]) or cleaned


def load_enriched_map_pool(
    path: str | Path,
    filter_text: str = "",
    *,
    source_label: str | None = None,
    reference_date: date | datetime | str | None = None,
    months_back: int | None = None,
    classification_rules: ClassificationRules | None = None,
) -> tuple[list[MapPoolCandidate], MapPopulationStats]:
    """Carica il pool MAP con date, frequenza ricorrente, criticità deterministica e statistiche popolazione."""
    p = Path(path)
    rows = _xlsx_rows_for_path(p)
    stats = MapPopulationStats(dataset_version=compute_dataset_version(p))
    if not rows:
        return [], stats

    header_row_idx, title_idx, code_idx, ticket_idx = _find_map_header_row(rows)
    headers = rows[header_row_idx]
    status_idx = _find_header_index_any(headers, ("Status", "Stato", "Ticket status", "Stato ticket"))
    date_idx = _find_map_date_index(headers)

    period_start: date | None = None
    period_end: date | None = None
    if months_back is not None:
        period_start, period_end = map_period_bounds(reference_date, int(months_back))
        if date_idx is None:
            raise ValueError(
                "Nel file MAP non trovo una colonna data utilizzabile per il filtro temporale. "
                "Sono riconosciuti, ad esempio: Last Modify, Last Modified, Data ultima modifica, "
                "Created Date, Data ticket o Data."
            )

    ticket_links, row_dates = _map_row_metadata(
        p,
        header_row_idx,
        ticket_idx,
        date_idx,
        require_dates=months_back is not None,
    )
    if months_back is not None and not row_dates:
        raise ValueError(
            "La colonna data del file MAP e stata riconosciuta, ma non contiene date valide. "
            "Verifica il formato delle date nel foglio Data."
        )

    rules = classification_rules or ClassificationRules()
    label = source_label or p.name
    raw_entries: list[tuple[ChecklistItem, date | None, str, bool]] = []
    topic_counts: Counter[str] = Counter()
    seen: set[str] = set()

    for excel_row, row in enumerate(rows[header_row_idx + 1 :], start=header_row_idx + 2):
        stats.total_rows_read += 1
        title = clean_text(_row_value(row, title_idx))
        commercial_code = _row_value(row, code_idx)
        ticket_number = _row_value(row, ticket_idx)

        if status_idx is not None and _map_status_is_rejected(_row_value(row, status_idx)):
            stats.rejected_status_count += 1
            continue
        if not title:
            stats.empty_title_count += 1
            continue
        row_date = row_dates.get(excel_row)
        if period_start is not None and period_end is not None and (row_date is None or row_date < period_start or row_date > period_end):
            stats.out_of_period_count += 1
            continue
        if not _map_filter_matches(commercial_code, title, ticket_number, filter_text):
            stats.filter_mismatch_count += 1
            continue

        key = _norm_key(f"{ticket_number} {title}")
        if key in seen:
            stats.duplicate_skipped_count += 1
            continue
        seen.add(key)

        topic_counts[_normalize_topic_key(title)] += 1
        cat_info = rules.classify(title, title)
        is_crit = "sicurezza" in str(cat_info.get("CATEGORIA PROPOSTA", "")).casefold()
        ticket_url = ticket_links.get(excel_row, "") or build_ticket_url(ticket_number)
        item = ChecklistItem(
            text=title,
            source=label,
            kind="MAP",
            ticket_number=ticket_number,
            ticket_url=ticket_url,
        )
        raw_entries.append((item, row_date, commercial_code, is_crit))

    candidates: list[MapPoolCandidate] = []
    for item, row_date, commercial_code, is_crit in raw_entries:
        occ_hint = max(1, topic_counts[_normalize_topic_key(item.text)])
        candidates.append(
            MapPoolCandidate(
                item=item,
                ticket_date=row_date,
                commercial_code=commercial_code,
                occurrences_hint=occ_hint,
                is_critical_rule=is_crit,
                llm_only_severity=False,
            )
        )
    stats.eligible_pool_size = len(candidates)
    return candidates, stats


def build_mandatory_safety_items(
    *,
    machine_config: str = "",
    procedure_library: TechnicalProcedureLibrary | None = None,
) -> list[ChecklistItem]:
    """Genera i controlli obbligatori di sicurezza (mai soggetti a campionamento)."""
    items: list[ChecklistItem] = []
    for idx, entry in enumerate(MANDATORY_SAFETY_DEFINITIONS, start=1):
        structured = build_structured_control(
            origin_anomaly=entry["what"],
            title=entry["title"],
            machine_config=machine_config,
            category="Sicurezza",
            occurrences=1,
            corrective_action="",
            llm_only=False,
            procedure_library=procedure_library,
            test_phase="Pre-avviamento / Sicurezze",
            control_type="Obbligatorio di sicurezza",
        )
        structured.control_id = f"SEC-OBB-{idx:02d}"
        structured.why_check = entry["why"]
        structured.criticality = "Obbligatorio di sicurezza (non campionabile)"
        if structured.how_method == MISSING_TECH_DATA_LABEL:
            structured.how_method = f"{entry['what']} ({MISSING_TECH_DATA_LABEL})"
        items.append(
            ChecklistItem(
                text=structured.compact_text(),
                source="Sicurezza obbligatoria Breton",
                kind="SICUREZZA",
                ticket_number="",
                ticket_url="",
                structured=structured.to_dict(),
                risk_bucket="Obbligatorio sicurezza",
                validation_status=structured.validation_status,
                origin_kind=structured.origin_kind,
            )
        )
    return items


def select_checklist_controls(
    candidates: Sequence[MapPoolCandidate],
    config: RiskSamplingConfig,
    *,
    population_stats: MapPopulationStats | None = None,
    filters_meta: dict[str, Any] | None = None,
    reference_date: date | None = None,
    machine_config: str = "",
    external_controls: Sequence[ChecklistItem] = (),
    procedure_library: TechnicalProcedureLibrary | None = None,
) -> tuple[list[ChecklistItem], list[ChecklistItem], SamplingAudit]:
    """Esegue la selezione MAP in modalità Casuale classica oppure Mista basata sul rischio (§17).

    Ritorna ``(mandatory_safety_items, selected_map_items, sampling_audit)``.
    I controlli obbligatori di sicurezza non sono mai soggetti a campionamento.
    """
    effective_seed = int(config.random_seed) if config.random_seed is not None else (secrets.randbelow(2_147_483_646) + 1)
    pop_stats = population_stats or MapPopulationStats(eligible_pool_size=len(candidates))
    ref_date = reference_date or date.today()
    warnings: list[str] = []

    external_keys = {_norm_key(item.text) for item in external_controls}

    if config.mode == SAMPLING_MODE_RANDOM:
        raw_pool = [c.item for c in candidates]
        picked, sample_warnings = sample_items_from_pool(
            raw_pool,
            config.total_target_count,
            kind="MAP",
            seed=effective_seed,
            label="segnalazioni MAP",
        )
        warnings.extend(sample_warnings)
        enriched_picked: list[ChecklistItem] = []
        for item in picked:
            structured = build_structured_control(
                origin_anomaly=item.text,
                machine_config=machine_config,
                tickets=[item.ticket_number] if item.ticket_number else (),
                procedure_library=procedure_library,
            )
            enriched_picked.append(
                ChecklistItem(
                    text=item.text,
                    source=item.source,
                    kind="MAP",
                    ticket_number=item.ticket_number,
                    ticket_url=item.ticket_url,
                    structured=structured.to_dict(),
                    risk_bucket="Casuale",
                    validation_status=structured.validation_status,
                    origin_kind=structured.origin_kind,
                )
            )
        audit = SamplingAudit(
            mode=SAMPLING_MODE_RANDOM,
            seed=effective_seed,
            dataset_version=pop_stats.dataset_version,
            filters=dict(filters_meta or {}),
            population={
                "total_rows_read": pop_stats.total_rows_read,
                "rejected_status_count": pop_stats.rejected_status_count,
                "out_of_period_count": pop_stats.out_of_period_count,
                "filter_mismatch_count": pop_stats.filter_mismatch_count,
                "eligible_pool_size": pop_stats.eligible_pool_size or len(candidates),
                "mandatory_included": 0,
                "critical_selected": 0,
                "recurrent_selected": 0,
                "recent_selected": 0,
                "random_selected": len(enriched_picked),
                "total_selected": len(enriched_picked),
            },
            warnings=warnings,
        )
        return [], enriched_picked, audit

    # Modalità MISTA BASATA SUL RISCHIO (§17)
    mandatory_items: list[ChecklistItem] = []
    if config.include_mandatory_safety:
        mandatory_items = build_mandatory_safety_items(
            machine_config=machine_config,
            procedure_library=procedure_library,
        )

    used_keys: set[str] = set(external_keys) | {_norm_key(m.text) for m in mandatory_items}
    available = [c for c in candidates if _norm_key(c.item.text) not in used_keys]

    target_count = max(0, int(config.total_target_count))
    if target_count > len(available):
        warnings.append(
            f"Richiesti {target_count} controlli MAP, disponibili {len(available)} nel pool filtrato."
        )
        target_count = len(available)

    quotas = config.normalized_quotas(target_count)
    rng = random.Random(effective_seed)

    def _to_checklist_item(cand: MapPoolCandidate, bucket_label: str) -> ChecklistItem:
        category = "Sicurezza" if cand.is_critical_rule else ""
        structured = build_structured_control(
            origin_anomaly=cand.item.text,
            machine_config=cand.commercial_code or machine_config,
            category=category,
            occurrences=cand.occurrences_hint,
            tickets=[cand.item.ticket_number] if cand.item.ticket_number else (),
            llm_only=cand.llm_only_severity,
            procedure_library=procedure_library,
        )
        return ChecklistItem(
            text=cand.item.text,
            source=cand.item.source,
            kind="MAP",
            ticket_number=cand.item.ticket_number,
            ticket_url=cand.item.ticket_url,
            structured=structured.to_dict(),
            risk_bucket=bucket_label,
            validation_status=structured.validation_status,
            origin_kind=structured.origin_kind,
        )

    selected_items: list[ChecklistItem] = []
    picked_keys: set[str] = set(used_keys)
    counts_by_bucket = {"critical": 0, "recurrent": 0, "recent": 0, "random": 0}

    def _take_from(ordered_pool: list[MapPoolCandidate], limit: int, bucket_key: str, bucket_label: str) -> None:
        if limit <= 0:
            return
        for cand in ordered_pool:
            if counts_by_bucket[bucket_key] >= limit:
                break
            k = _norm_key(cand.item.text)
            if k in picked_keys:
                continue
            picked_keys.add(k)
            selected_items.append(_to_checklist_item(cand, bucket_label))
            counts_by_bucket[bucket_key] += 1

    # 1) Critici (solo regole deterministiche / sicurezza confermata, mai solo LLM per gravità definitiva)
    critical_pool = [
        c for c in available
        if c.is_critical_rule and not c.llm_only_severity
    ]
    rng.shuffle(critical_pool)
    critical_pool.sort(key=lambda c: (-c.occurrences_hint, -(c.ticket_date.toordinal() if c.ticket_date else 0)))
    _take_from(critical_pool, quotas["critical"], "critical", "Critico (Sicurezza)")

    # 2) Ricorrenti
    recurrent_pool = [c for c in available if c.occurrences_hint >= 2]
    recurrent_pool.sort(
        key=lambda c: (-c.occurrences_hint, -(c.ticket_date.toordinal() if c.ticket_date else 0), c.item.text)
    )
    _take_from(recurrent_pool, quotas["recurrent"], "recurrent", "Ricorrente")

    # 3) Recenti
    recent_cutoff_ord = ref_date.toordinal() - max(1, int(config.recent_days))
    recent_pool = [
        c for c in available
        if c.ticket_date is not None and c.ticket_date.toordinal() >= recent_cutoff_ord
    ]
    if not recent_pool:
        recent_pool = [c for c in available if c.ticket_date is not None]
    recent_pool.sort(key=lambda c: (-(c.ticket_date.toordinal() if c.ticket_date else 0), -c.occurrences_hint))
    _take_from(recent_pool, quotas["recent"], "recent", "Recente")

    # 4) Casuali + completamento fino a target_count se qualche bucket era scarso
    remaining_for_random = [c for c in available if _norm_key(c.item.text) not in picked_keys]
    rng.shuffle(remaining_for_random)
    missing_slots = max(0, target_count - len(selected_items))
    random_limit = max(quotas["random"], missing_slots)
    _take_from(remaining_for_random, min(random_limit, missing_slots), "random", "Casuale")

    audit = SamplingAudit(
        mode=SAMPLING_MODE_RISK_MIXED,
        seed=effective_seed,
        dataset_version=pop_stats.dataset_version,
        filters={
            **(filters_meta or {}),
            "quotas": quotas,
            "recent_days": int(config.recent_days),
            "include_mandatory_safety": bool(config.include_mandatory_safety),
        },
        population={
            "total_rows_read": pop_stats.total_rows_read,
            "rejected_status_count": pop_stats.rejected_status_count,
            "empty_title_count": pop_stats.empty_title_count,
            "out_of_period_count": pop_stats.out_of_period_count,
            "filter_mismatch_count": pop_stats.filter_mismatch_count,
            "eligible_pool_size": pop_stats.eligible_pool_size or len(candidates),
            "mandatory_included": len(mandatory_items),
            "critical_selected": counts_by_bucket["critical"],
            "recurrent_selected": counts_by_bucket["recurrent"],
            "recent_selected": counts_by_bucket["recent"],
            "random_selected": counts_by_bucket["random"],
            "total_selected": len(mandatory_items) + len(selected_items),
        },
        warnings=warnings,
    )
    return mandatory_items, selected_items, audit
