"""Libreria locale di consultazione e risoluzione delle procedure tecniche Breton (§16).

Autore: Enrico Martini
Versione iniziale: 0.0.1
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import zlib
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

SUPPORTED_PROCEDURE_EXTENSIONS: tuple[str, ...] = (".docx", ".pdf", ".txt", ".md", ".markdown", ".html", ".htm")

_STOPWORDS = {
    "di", "del", "della", "delle", "dei", "degli", "da", "dal", "dalla", "in", "nel",
    "nella", "su", "sul", "sulla", "con", "per", "tra", "fra", "e", "o", "a", "al", "alla",
    "il", "lo", "la", "i", "gli", "le", "un", "uno", "una", "non", "che", "come", "si",
    "verificare", "controllare", "eseguire", "controllo", "verifica", "procedura", "macchina",
}

_REVISION_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:rev(?:isione)?\.?\s*[:#_-]\s*([A-Za-z0-9][A-Za-z0-9._-]*)"
    r"|rev(?:isione)?\.?\s+([A-Za-z0-9][A-Za-z0-9._-]*)"
    r"|rev(\d+[A-Za-z0-9._-]*))",
    re.IGNORECASE,
)
_MD_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")
_NUM_HEADING_RE = re.compile(r"^(?:sezione\s+\d+(?:\.\d+)*|\d+(?:\.\d+){0,2}[.)])\s+([A-Za-zÀ-ÖØ-öø-ÿ0-9].{2,90})$", re.IGNORECASE)
_FIELD_PREFIX_RE = re.compile(
    r"^\s*(?:[-*•]\s*)?(metodo|modalit[àa](?:\s+di\s+(?:prova|verifica))?|how|"
    r"tolleranz[ae]|criteri[oi]?\s+di\s+accettazione|accettazione|"
    r"strumentazion[ei]|strument[oi]|unit[àa]\s+di\s+misura|"
    r"condizion[ei]\s+di\s+prova|evidenz[ae](?:\s+richiesta)?|"
    r"sicurezza|avvertenz[ae]|famiglia(?:\s+macchina)?|modello(?:\s+macchina)?|"
    r"configurazione|componente|fase(?:\s+di\s+collaudo)?|tipologia(?:\s+controllo)?|revisione)\s*[:\-]\s*(.+)$",
    re.IGNORECASE,
)


def default_procedures_library_path() -> Path:
    """Restituisce il percorso locale dell'indice procedure tecniche (§16)."""
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(base) / "CollaudoSuite" / "procedures_library.json"


def _norm_tokens(text: str) -> set[str]:
    tokens = set(re.findall(r"[A-Za-z0-9À-ÖØ-öø-ÿ]+", str(text or "").casefold()))
    return {t for t in tokens if len(t) >= 3 and t not in _STOPWORDS}


def _norm_compare_value(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", str(text or "").strip().casefold())
    cleaned = cleaned.replace(",", ".")
    return cleaned


def _format_citation(doc_name: str, doc_revision: str, section_title: str) -> str:
    rev = f" rev. {doc_revision.strip()}" if doc_revision and doc_revision.strip() else ""
    sec = f" — §{section_title.strip()}" if section_title and section_title.strip() else ""
    return f"{doc_name.strip()}{rev}{sec}"


def _extract_structured_fields_from_lines(lines: Sequence[str]) -> dict[str, str]:
    extracted: dict[str, str] = {}
    for line in lines:
        m = _FIELD_PREFIX_RE.match(str(line or "").strip())
        if not m:
            continue
        raw_key = m.group(1).casefold()
        val = re.sub(r"\s+", " ", m.group(2)).strip()
        if not val:
            continue
        if raw_key.startswith(("metodo", "modalit", "how")):
            extracted["method_text"] = val
        elif raw_key.startswith("tolleranz"):
            extracted["tolerance_text"] = val
        elif "accettazione" in raw_key:
            extracted["acceptance_criteria"] = val
        elif raw_key.startswith("strument"):
            extracted["instrumentation"] = val
        elif raw_key.startswith("unit"):
            extracted["unit_of_measure"] = val
        elif raw_key.startswith("condizion"):
            extracted["test_conditions"] = val
        elif raw_key.startswith("evidenz"):
            extracted["required_evidence"] = val
        elif raw_key.startswith(("sicurezza", "avvertenz")):
            extracted["safety_notes"] = val
        elif raw_key.startswith("famiglia"):
            extracted["machine_family"] = val
        elif raw_key.startswith("modello"):
            extracted["machine_model"] = val
        elif raw_key.startswith("configurazione"):
            extracted["configuration"] = val
        elif raw_key.startswith("componente"):
            extracted["component"] = val
        elif raw_key.startswith("fase"):
            extracted["test_phase"] = val
        elif raw_key.startswith("tipologia"):
            extracted["control_type"] = val
        elif raw_key.startswith("revisione"):
            extracted["doc_revision"] = val
    return extracted


def _detect_revision(text: str, filename: str) -> str:
    stem = Path(filename).stem
    m_name = _REVISION_RE.search(stem)
    if m_name:
        val = next((g for g in m_name.groups() if g), "")
        return val.strip("._- ,;:")
    m_body = _REVISION_RE.search(text[:2500])
    if m_body:
        val = next((g for g in m_body.groups() if g), "")
        return val.strip(".,;: ")
    return ""


@dataclass(slots=True)
class ProcedureSection:
    section_id: str
    doc_name: str
    doc_path: str
    doc_format: str
    doc_revision: str
    section_title: str
    body_text: str
    machine_family: str = ""
    machine_model: str = ""
    configuration: str = ""
    component: str = ""
    test_phase: str = ""
    control_type: str = ""
    method_text: str = ""
    tolerance_text: str = ""
    acceptance_criteria: str = ""
    instrumentation: str = ""
    unit_of_measure: str = ""
    test_conditions: str = ""
    required_evidence: str = ""
    safety_notes: str = ""
    approved: bool = True
    doc_sha256: str = ""
    imported_at: str = ""

    def citation(self) -> str:
        return _format_citation(self.doc_name, self.doc_revision, self.section_title)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> ProcedureSection:
        return cls(
            section_id=str(payload.get("section_id", "") or ""),
            doc_name=str(payload.get("doc_name", "") or ""),
            doc_path=str(payload.get("doc_path", "") or ""),
            doc_format=str(payload.get("doc_format", "") or ""),
            doc_revision=str(payload.get("doc_revision", "") or ""),
            section_title=str(payload.get("section_title", "") or ""),
            body_text=str(payload.get("body_text", "") or ""),
            machine_family=str(payload.get("machine_family", "") or ""),
            machine_model=str(payload.get("machine_model", "") or ""),
            configuration=str(payload.get("configuration", "") or ""),
            component=str(payload.get("component", "") or ""),
            test_phase=str(payload.get("test_phase", "") or ""),
            control_type=str(payload.get("control_type", "") or ""),
            method_text=str(payload.get("method_text", "") or ""),
            tolerance_text=str(payload.get("tolerance_text", "") or ""),
            acceptance_criteria=str(payload.get("acceptance_criteria", "") or ""),
            instrumentation=str(payload.get("instrumentation", "") or ""),
            unit_of_measure=str(payload.get("unit_of_measure", "") or ""),
            test_conditions=str(payload.get("test_conditions", "") or ""),
            required_evidence=str(payload.get("required_evidence", "") or ""),
            safety_notes=str(payload.get("safety_notes", "") or ""),
            approved=bool(payload.get("approved", True)),
            doc_sha256=str(payload.get("doc_sha256", "") or ""),
            imported_at=str(payload.get("imported_at", "") or ""),
        )


@dataclass(slots=True)
class ProcedureConflict:
    field_name: str
    values: list[str]
    citations: list[str]
    message: str


@dataclass(slots=True)
class ProcedureResolution:
    matched_sections: list[ProcedureSection] = field(default_factory=list)
    conflicts: list[ProcedureConflict] = field(default_factory=list)
    has_conflict: bool = False
    method_text: str = ""
    tolerance_text: str = ""
    acceptance_criteria: str = ""
    instrumentation: str = ""
    unit_of_measure: str = ""
    test_conditions: str = ""
    required_evidence: str = ""
    safety_notes: str = ""
    reference_procedure: str = ""
    reference_revision: str = ""
    reference_section: str = ""
    citations: list[str] = field(default_factory=list)


class _SimpleHTMLSectionParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._heading_tags = {"h1", "h2", "h3", "h4"}
        self._block_tags = {"p", "li", "tr", "div", "section", "article"}
        self._in_heading = False
        self._skip_depth = 0
        self._buf: list[str] = []
        self.events: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        low = tag.lower()
        if low in {"script", "style"}:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if low in self._heading_tags:
            self._flush("line")
            self._in_heading = True
        elif low in self._block_tags:
            self._flush("heading" if self._in_heading else "line")
        elif low == "td" or low == "th":
            if self._buf:
                self._buf.append(" | ")
        elif low == "br":
            self._flush("line")

    def handle_endtag(self, tag: str) -> None:
        low = tag.lower()
        if low in {"script", "style"} and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if low in self._heading_tags:
            self._flush("heading")
            self._in_heading = False
        elif low in self._block_tags:
            self._flush("line")

    def handle_data(self, data: str) -> None:
        if not self._skip_depth and data:
            self._buf.append(data)

    def _flush(self, kind: str) -> None:
        text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
        self._buf.clear()
        if text:
            self.events.append((kind, text))


def _sections_from_line_stream(
    events: Sequence[tuple[str, str]],
    *,
    doc_path: Path,
    doc_format: str,
    doc_sha256: str,
    imported_at: str,
    approved: bool,
    metadata_overrides: dict[str, str] | None = None,
) -> list[ProcedureSection]:
    overrides = {k: str(v or "").strip() for k, v in (metadata_overrides or {}).items()}
    doc_name = doc_path.name
    full_text = "\n".join(text for _, text in events)
    doc_revision = overrides.get("doc_revision") or _detect_revision(full_text, doc_name)

    grouped: list[tuple[str, list[str]]] = []
    cur_title = "Documento completo"
    cur_lines: list[str] = []
    for kind, text in events:
        if kind == "heading":
            if cur_lines:
                grouped.append((cur_title, cur_lines))
                cur_lines = []
            cur_title = text.strip()
        else:
            cur_lines.append(text.strip())
    if cur_lines or not grouped:
        grouped.append((cur_title, cur_lines))

    sections: list[ProcedureSection] = []
    for idx, (sec_title, lines) in enumerate(grouped, start=1):
        body = "\n".join(line for line in lines if line).strip()
        if not body and len(grouped) > 1:
            continue
        fields = _extract_structured_fields_from_lines(lines)
        sec_rev = overrides.get("doc_revision") or fields.get("doc_revision") or doc_revision
        raw_id = f"{doc_sha256}:{idx}:{sec_title}"
        section_id = hashlib.sha256(raw_id.encode("utf-8")).hexdigest()[:16]
        sections.append(
            ProcedureSection(
                section_id=section_id,
                doc_name=doc_name,
                doc_path=str(doc_path),
                doc_format=doc_format,
                doc_revision=sec_rev,
                section_title=sec_title,
                body_text=body or sec_title,
                machine_family=overrides.get("machine_family") or fields.get("machine_family", ""),
                machine_model=overrides.get("machine_model") or fields.get("machine_model", ""),
                configuration=overrides.get("configuration") or fields.get("configuration", ""),
                component=overrides.get("component") or fields.get("component", ""),
                test_phase=overrides.get("test_phase") or fields.get("test_phase", ""),
                control_type=overrides.get("control_type") or fields.get("control_type", ""),
                method_text=fields.get("method_text", ""),
                tolerance_text=fields.get("tolerance_text", ""),
                acceptance_criteria=fields.get("acceptance_criteria", ""),
                instrumentation=fields.get("instrumentation", ""),
                unit_of_measure=fields.get("unit_of_measure", ""),
                test_conditions=fields.get("test_conditions", ""),
                required_evidence=fields.get("required_evidence", ""),
                safety_notes=fields.get("safety_notes", ""),
                approved=approved,
                doc_sha256=doc_sha256,
                imported_at=imported_at,
            )
        )
    return sections


def _parse_txt_or_markdown(path: Path) -> list[tuple[str, str]]:
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    events: list[tuple[str, str]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m_md = _MD_HEADING_RE.match(line)
        if m_md:
            events.append(("heading", m_md.group(2).strip()))
            continue
        if _NUM_HEADING_RE.match(line) and ":" not in line[:25]:
            events.append(("heading", line))
            continue
        events.append(("line", line))
    return events


def _parse_html(path: Path) -> list[tuple[str, str]]:
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    parser = _SimpleHTMLSectionParser()
    parser.feed(raw)
    parser.close()
    return parser.events


def _parse_docx(path: Path) -> list[tuple[str, str]]:
    from docx import Document

    doc = Document(str(path))
    events: list[tuple[str, str]] = []
    for section in doc.sections:
        for hdr_para in section.header.paragraphs:
            txt = hdr_para.text.strip()
            if txt:
                events.append(("line", txt))
        break
    for para in doc.paragraphs:
        txt = re.sub(r"\s+", " ", para.text or "").strip()
        if not txt:
            continue
        style_name = str(getattr(para.style, "name", "") or "").casefold()
        if "heading" in style_name or "titolo" in style_name or (_NUM_HEADING_RE.match(txt) and ":" not in txt[:25]):
            events.append(("heading", txt))
        else:
            events.append(("line", txt))
    for table in doc.tables:
        for row in table.rows:
            cells = [re.sub(r"\s+", " ", cell.text or "").strip() for cell in row.cells]
            non_empty = [c for c in cells if c]
            if not non_empty:
                continue
            if len(non_empty) == 2 and ":" not in non_empty[0]:
                events.append(("line", f"{non_empty[0]}: {non_empty[1]}"))
            else:
                events.append(("line", " | ".join(non_empty)))
    return events


def _fallback_pdf_extract_text(raw_bytes: bytes) -> str:
    """Estrazione testuale PDF di emergenza senza Qt (stream FlateDecode / letterali BT..ET)."""
    chunks: list[str] = []
    for m in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", raw_bytes, re.DOTALL):
        stream_data = m.group(1)
        try:
            decoded = zlib.decompress(stream_data).decode("latin-1", errors="ignore")
        except Exception:
            decoded = stream_data.decode("latin-1", errors="ignore")
        for lit in re.findall(r"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj", decoded):
            cleaned = lit.replace(r"\(", "(").replace(r"\)", ")").replace(r"\\", "\\")
            if cleaned.strip():
                chunks.append(cleaned.strip())
    return "\n".join(chunks)


def _parse_pdf(path: Path) -> list[tuple[str, str]]:
    pages_text: list[str] = []
    qt_used = False
    try:
        from PySide6.QtCore import QCoreApplication
        from PySide6.QtPdf import QPdfDocument

        if QCoreApplication.instance() is None:
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            QCoreApplication([])
        doc = QPdfDocument()
        status = doc.load(str(path))
        if status == QPdfDocument.Error.None_:
            qt_used = True
            try:
                for page_idx in range(doc.pageCount()):
                    txt = doc.getAllText(page_idx).text()
                    if txt and txt.strip():
                        pages_text.append(txt)
            finally:
                doc.close()
    except Exception:
        qt_used = False

    if not qt_used or not pages_text:
        fallback = _fallback_pdf_extract_text(path.read_bytes())
        if fallback:
            pages_text = [fallback]

    events: list[tuple[str, str]] = []
    for page_idx, page_txt in enumerate(pages_text, start=1):
        has_explicit_heading = False
        for raw_line in page_txt.splitlines():
            line = re.sub(r"\s+", " ", raw_line).strip()
            if not line:
                continue
            if _NUM_HEADING_RE.match(line) and ":" not in line[:25]:
                has_explicit_heading = True
                events.append(("heading", line))
            else:
                events.append(("line", line))
        if not has_explicit_heading and len(pages_text) > 1:
            events.insert(max(0, len(events) - len(page_txt.splitlines())), ("heading", f"Pagina {page_idx}"))
    return events


def parse_procedure_document(
    path: str | Path,
    *,
    approved: bool = True,
    metadata_overrides: dict[str, str] | None = None,
) -> list[ProcedureSection]:
    """Analizza un documento tecnico locale (DOCX, PDF, TXT, Markdown, HTML)."""
    source = Path(path)
    if not source.is_file():
        raise FileNotFoundError(f"Documento procedura non trovato: {source}")
    suffix = source.suffix.lower()
    if suffix not in SUPPORTED_PROCEDURE_EXTENSIONS:
        raise ValueError(
            f"Formato procedura non supportato ({suffix}). Formati supportati: DOCX, PDF, TXT, Markdown, HTML."
        )

    doc_sha256 = hashlib.sha256(source.read_bytes()).hexdigest()
    imported_at = datetime.now().isoformat(timespec="seconds")

    if suffix == ".docx":
        events = _parse_docx(source)
        doc_format = "docx"
    elif suffix == ".pdf":
        events = _parse_pdf(source)
        doc_format = "pdf"
    elif suffix in {".html", ".htm"}:
        events = _parse_html(source)
        doc_format = "html"
    elif suffix in {".md", ".markdown"}:
        events = _parse_txt_or_markdown(source)
        doc_format = "markdown"
    else:
        events = _parse_txt_or_markdown(source)
        doc_format = "txt"

    if not events:
        events = [("line", source.stem)]

    return _sections_from_line_stream(
        events,
        doc_path=source,
        doc_format=doc_format,
        doc_sha256=doc_sha256,
        imported_at=imported_at,
        approved=approved,
        metadata_overrides=metadata_overrides,
    )


class TechnicalProcedureLibrary:
    """Archivio locale consultabile delle procedure tecniche Breton approvate (§16)."""

    SCHEMA_VERSION = 1

    def __init__(self, library_path: str | Path | None = None) -> None:
        self.path = Path(library_path) if library_path else default_procedures_library_path()
        self.sections: list[ProcedureSection] = []
        self.load()

    def load(self) -> None:
        if not self.path.is_file():
            self.sections = []
            return
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            rows = payload.get("sections", []) if isinstance(payload, dict) else []
            self.sections = [ProcedureSection.from_dict(r) for r in rows if isinstance(r, dict)]
        except Exception:
            self.sections = []

    def save(self) -> Path:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema": self.SCHEMA_VERSION,
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "sections": [sec.to_dict() for sec in self.sections],
        }
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)
        return self.path

    def import_document(
        self,
        path: str | Path,
        *,
        approved: bool = True,
        metadata_overrides: dict[str, str] | None = None,
    ) -> list[ProcedureSection]:
        parsed = parse_procedure_document(path, approved=approved, metadata_overrides=metadata_overrides)
        doc_path_str = str(Path(path))
        doc_sha = parsed[0].doc_sha256 if parsed else ""
        self.sections = [
            sec for sec in self.sections
            if sec.doc_path != doc_path_str and (not doc_sha or sec.doc_sha256 != doc_sha)
        ]
        self.sections.extend(parsed)
        self.save()
        return parsed

    def remove_document(self, doc_name_or_path: str) -> int:
        before = len(self.sections)
        target = str(doc_name_or_path or "").strip()
        self.sections = [sec for sec in self.sections if sec.doc_path != target and sec.doc_name != target]
        removed = before - len(self.sections)
        if removed:
            self.save()
        return removed

    def set_document_approved(self, doc_name_or_path: str, approved: bool) -> int:
        target = str(doc_name_or_path or "").strip()
        updated = 0
        for sec in self.sections:
            if sec.doc_path == target or sec.doc_name == target:
                sec.approved = bool(approved)
                updated += 1
        if updated:
            self.save()
        return updated

    def update_section_metadata(self, section_id: str, **updates: object) -> bool:
        allowed = {
            "machine_family", "machine_model", "configuration", "component",
            "test_phase", "control_type", "doc_revision", "approved",
            "method_text", "tolerance_text", "acceptance_criteria",
            "instrumentation", "unit_of_measure", "test_conditions",
            "required_evidence", "safety_notes",
        }
        for sec in self.sections:
            if sec.section_id == section_id:
                for key_name, val in updates.items():
                    if key_name not in allowed:
                        continue
                    if key_name == "approved":
                        sec.approved = bool(val)
                    else:
                        setattr(sec, key_name, str(val or "").strip())
                self.save()
                return True
        return False

    def search_sections(
        self,
        *,
        query: str = "",
        machine_family: str = "",
        machine_model: str = "",
        configuration: str = "",
        component: str = "",
        test_phase: str = "",
        control_type: str = "",
        approved_only: bool = False,
    ) -> list[ProcedureSection]:
        q_tokens = _norm_tokens(query)
        results: list[tuple[float, ProcedureSection]] = []
        for sec in self.sections:
            if approved_only and not sec.approved:
                continue
            if machine_family and machine_family.casefold() not in sec.machine_family.casefold():
                continue
            if machine_model and machine_model.casefold() not in sec.machine_model.casefold():
                continue
            if configuration and configuration.casefold() not in sec.configuration.casefold():
                continue
            if component and component.casefold() not in sec.component.casefold():
                continue
            if test_phase and test_phase.casefold() not in sec.test_phase.casefold():
                continue
            if control_type and control_type.casefold() not in sec.control_type.casefold():
                continue

            score = 1.0
            if q_tokens:
                haystack = " ".join([
                    sec.section_title, sec.component, sec.body_text,
                    sec.method_text, sec.tolerance_text, sec.machine_model, sec.machine_family,
                ])
                sec_tokens = _norm_tokens(haystack)
                overlap = q_tokens & sec_tokens
                if not overlap:
                    continue
                score = len(overlap) / max(1, len(q_tokens))
                if sec.component and sec.component.casefold() in query.casefold():
                    score += 0.5
            results.append((score, sec))
        results.sort(key=lambda item: (-item[0], item[1].doc_name, item[1].section_title))
        return [sec for _, sec in results]

    def resolve_for_control(
        self,
        query_text: str,
        *,
        machine_family: str = "",
        machine_model: str = "",
        configuration: str = "",
        component: str = "",
        test_phase: str = "",
        control_type: str = "",
    ) -> ProcedureResolution:
        """Risolve metodi/tolleranze usando SOLO procedure approvate e segnalando eventuali conflitti."""
        q_tokens = _norm_tokens(query_text) | _norm_tokens(component)
        if not q_tokens:
            return ProcedureResolution()

        scored: list[tuple[float, ProcedureSection]] = []
        for sec in self.sections:
            if not sec.approved:
                continue
            if machine_family and sec.machine_family and machine_family.casefold() not in sec.machine_family.casefold():
                continue
            if machine_model and sec.machine_model and machine_model.casefold() not in sec.machine_model.casefold():
                continue
            if configuration and sec.configuration and configuration.casefold() not in sec.configuration.casefold():
                continue
            if test_phase and sec.test_phase and test_phase.casefold() not in sec.test_phase.casefold():
                continue
            if control_type and sec.control_type and control_type.casefold() not in sec.control_type.casefold():
                continue

            sec_tokens = _norm_tokens(
                " ".join([sec.section_title, sec.component, sec.body_text, sec.method_text, sec.tolerance_text])
            )
            overlap = q_tokens & sec_tokens
            if not overlap:
                continue
            ratio = len(overlap) / max(1, min(len(q_tokens), 6))
            comp_bonus = 0.45 if (sec.component and (sec.component.casefold() in query_text.casefold() or (component and component.casefold() in sec.component.casefold()))) else 0.0
            total_score = ratio + comp_bonus
            if total_score >= 0.45 or (len(overlap) >= 2) or comp_bonus > 0:
                scored.append((total_score, sec))

        if not scored:
            return ProcedureResolution()

        scored.sort(key=lambda item: (-item[0], item[1].doc_name, item[1].section_title))
        best_score = scored[0][0]
        # Considera rilevanti le sezioni vicine al miglior match per evidenziare eventuali fonti discordanti.
        matched = [sec for sc, sec in scored if sc >= max(0.45, best_score - 0.35)]
        citations = [sec.citation() for sec in matched]

        conflicts: list[ProcedureConflict] = []
        resolved_fields: dict[str, str] = {}
        checked_attrs = (
            ("tolerance_text", "Tolleranza"),
            ("acceptance_criteria", "Criterio di accettazione"),
            ("method_text", "Modalità di verifica (HOW)"),
            ("unit_of_measure", "Unità di misura"),
            ("instrumentation", "Strumentazione"),
            ("test_conditions", "Condizioni di prova"),
            ("required_evidence", "Evidenza richiesta"),
            ("safety_notes", "Avvertenze sicurezza"),
        )
        for attr, label in checked_attrs:
            distinct: dict[str, tuple[str, list[str]]] = {}
            for sec in matched:
                raw_val = str(getattr(sec, attr, "") or "").strip()
                if not raw_val:
                    continue
                norm_val = _norm_compare_value(raw_val)
                if norm_val not in distinct:
                    distinct[norm_val] = (raw_val, [sec.citation()])
                else:
                    distinct[norm_val][1].append(sec.citation())
            if len(distinct) > 1:
                vals = [v for v, _ in distinct.values()]
                cites = [", ".join(cs) for _, cs in distinct.values()]
                conflicts.append(
                    ProcedureConflict(
                        field_name=label,
                        values=vals,
                        citations=[c for _, cs in distinct.values() for c in cs],
                        message=(
                            f"Fonti approvate discordanti su '{label}': "
                            + " vs ".join(f"'{v}' ({c})" for v, c in zip(vals, cites, strict=True))
                        ),
                    )
                )
                resolved_fields[attr] = ""
            elif len(distinct) == 1:
                resolved_fields[attr] = next(iter(distinct.values()))[0]
            else:
                resolved_fields[attr] = ""

        primary = matched[0]
        return ProcedureResolution(
            matched_sections=matched,
            conflicts=conflicts,
            has_conflict=bool(conflicts),
            method_text=resolved_fields.get("method_text", ""),
            tolerance_text=resolved_fields.get("tolerance_text", ""),
            acceptance_criteria=resolved_fields.get("acceptance_criteria", ""),
            instrumentation=resolved_fields.get("instrumentation", ""),
            unit_of_measure=resolved_fields.get("unit_of_measure", ""),
            test_conditions=resolved_fields.get("test_conditions", ""),
            required_evidence=resolved_fields.get("required_evidence", ""),
            safety_notes=resolved_fields.get("safety_notes", ""),
            reference_procedure=primary.doc_name,
            reference_revision=primary.doc_revision or "N/D",
            reference_section=primary.section_title,
            citations=citations,
        )
