from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class AnalysisParams:
    files: list[str]
    keyword: str = ""
    threshold: int = 75
    min_occurrences: int = 2
    start_cell: str = "B14"
    target_col: str = "B"
    date_col: str = "E"
    owner_col: str = "J"
    owner_min_row: int = 13
    sheet_name: str = "Punti Aperti"
    analyze_all_sheets: bool = False
    stemming: bool = False
    algorithm: str = "semantico"  # semantico | combinato (compatibilita legacy)
    keyword_threshold: int = 70
    period_months: int = 12
    exhaustive_limit: int = 1800
    max_bucket_size: int = 900
    model_dir: str = ""
    dictionary_path: str = ""
    memory_path: str = ""
    use_memory: bool = True
    classification_path: str = ""
    # Parametri motore AI ibrido (OpenVINO + LLM locale)
    ai_mode: str = "IBRIDA"  # VELOCE | IBRIDA | APPROFONDITA
    embedding_model: str = "qwen3_embedding_0_6b"
    llm_model: str = "qwen3_4b_int4"
    llm_enabled: bool = True
    ai_device: str = "AUTO"  # AUTO | CPU | GPU | NPU
    ai_threads: int = 4
    ai_class_threshold: int = 70
    ai_use_cache: bool = True
    llm_model_dir: str = ""


@dataclass(slots=True)
class RowRecord:
    file_path: str
    file_name: str
    sheet: str
    row_index: int  # zero based pandas row index
    excel_row: int  # one based Excel row number
    target_col_index: int
    cell: str
    original_text: str
    normalized_text: str
    tokens: set[str] = field(default_factory=set)
    technical_codes: set[str] = field(default_factory=set)
    date_iso: str | None = None
    owner: str = ""
    raw_date: str = ""
    date_status: str = "VERIFICATA"
    order_id: str = ""
    order_identified: bool = False
    machine_config: str = ""
    file_sha256: str = ""
    file_revision: str = ""


@dataclass(slots=True)
class AnalysisReport:
    mode: str
    summary: list[dict[str, Any]] = field(default_factory=list)
    detail: list[dict[str, Any]] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    review_rows: list[dict[str, Any]] = field(default_factory=list)
    memory_rows: list[dict[str, Any]] = field(default_factory=list)
    concept_rows: list[dict[str, Any]] = field(default_factory=list)
    review_groups: list[dict[str, Any]] = field(default_factory=list)
    review_group_members: list[dict[str, Any]] = field(default_factory=list)
    isolated_records: list[dict[str, Any]] = field(default_factory=list)
    critical_records: list[dict[str, Any]] = field(default_factory=list)
    unclassified_records: list[dict[str, Any]] = field(default_factory=list)
    unverified_date_records: list[dict[str, Any]] = field(default_factory=list)
    excluded_records: list[dict[str, Any]] = field(default_factory=list)
    memory_conflicts: list[dict[str, Any]] = field(default_factory=list)
    file_audit: list[dict[str, Any]] = field(default_factory=list)
    order_summary: list[dict[str, Any]] = field(default_factory=list)

    @property
    def has_results(self) -> bool:
        return bool(self.summary or self.detail)
