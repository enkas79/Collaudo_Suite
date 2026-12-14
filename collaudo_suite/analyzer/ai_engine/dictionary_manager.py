"""Gestione integrata del dizionario tecnico CSV e delle regole sinonimi/concetti Breton."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..semantic import TechnicalDictionary, compatible

BRETON_DICT_SEED = Path(__file__).resolve().parents[2] / "assets" / "Dizionario_sinonimi_Breton.json"

# Parole chiave di contesto per evitare normalizzazioni ambigue fuori dominio (es. "ALL", "CU", "MU", "RAM").
_CONTEXT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "Contesto magazzino / utensili": ("utensil", "magazzin", "pinza", "cambio", "mandrino", "cono", "hsk", "iso"),
    "Utensili / pinze": ("utensil", "pinz", "cambio", "post", "magazzin", "tasca"),
    "Quadro / centralina elettrica": ("quadro", "centralin", "elettric", "frigo", "condizionat", "climatizz", "filtro"),
    "Copertura superiore": ("soffiett", "cielo", "tetto", "copert", "trave", "port"),
    "Gruppo carro/RAM HAWX": ("hawx", "carro", "montant", "z", "vertical", "testa"),
    "Impianto lubrorefrigerazione": ("nebbia", "olio", "lubr", "ugell", "aria", "refriger", "spruz"),
    "Posa cavi": ("cav", "guain", "caten", "portacav", "calz"),
    "Funzione software": ("software", "cnc", "siemens", "plc", "evit", "collision", "interfer", "anticoll"),
    "Movimento assi": ("ass", "jog", "avanzament", "feed", "rapido", "volantino", "g0", "g1"),
    "Documentazione": ("odv", "ordine", "vendita", "manual", "schem", "librett", "istruzion", "targhett", "document"),
    "Qualità": ("nc", "non conform", "collaud", "difett", "rilievo"),
    "Feedback lineare": ("riga", "ottic", "heidenhain", "fagor", "transdut", "encoder"),
    "Impianto vuoto": ("vuoto", "ventos", "vacuo", "pressost"),
    "Postazione operatore": ("pulsant", "console", "pulpit", "volantin", "operat", "hmi"),
    "Identificazione": ("targhett", "etichett", "matricol", "ce", "serial"),
    "Arresto / battuta": ("gioco", "invers", "lash", "backlash", "asse"),
    "Controllo geometrico": ("ortogon", "perpend", "rettilin", "squadr", "planar", "laser"),
    "Errore angolare": ("becchegg", "roll", "imbard", "inclin", "angol"),
    "Misura utensili": ("tastat", "blm", "laser", "preset", "misura", "utensil"),
    "Protezione elettrica": ("terra", "pe", "equipot", "isolam", "differenz"),
    "Organi in movimento": ("pericol", "nastr", "giall", "ner", "sicurezz", "ripar"),
    "Stesso oggetto e procedura": ("tarat", "calibr", "azzeram", "laser", "asse", "tastat"),
    "Trasmissione e guide": ("riduttor", "guid", "pattin", "cremaglier", "pignone", "gioco"),
    "Attuatori ed elettrovalvole": ("elettrovalvol", "cilindr", "pneumat", "idraulic", "finecorsa"),
}

_PROTECTED_TERMS = (
    # Non alterare codici C..., valori mm/min, assi espliciti, stati ON/OFF
    r"(?:\b[A-Z]{1,3}\d{3,}[A-Z0-9._-]*\b|\b[+-]?\d+(?:[.,]\d+)?\s*(?:mm/min|mm|bar|vdc|vac|hz|kw|°c|c)?\b)"
)
_PROTECTED_RE = re.compile(_PROTECTED_TERMS, re.IGNORECASE)


@dataclass(slots=True)
class TermRule:
    code: str
    normalized_term: str
    variant: str
    required_context: str
    mode: str
    preserve_note: str
    regex: re.Pattern[str]


@dataclass(slots=True)
class ConceptRule:
    code: str
    concept_name: str
    variant: str
    required_context: str
    preserve_note: str


@dataclass(slots=True)
class NormalizationResult:
    original_text: str
    normalized_text: str
    applied_rules: list[str] = field(default_factory=list)
    matched_concepts: list[str] = field(default_factory=list)


class BretonDictionaryManager:
    """Gestore avanzato dizionario Breton + dizionario CSV esistente.

    - Preserva sempre separatamente ``original_text`` e ``normalized_text``.
    - Applica normalizzazioni sensibili al contesto senza alterare codici, assi,
      valori numerici, stati ON/OFF o negazioni.
    - Recupera dinamicamente SOLO le voci pertinenti al prompt LLM (no dump intero).
    """

    def __init__(
        self,
        csv_path: str = "",
        breton_json_path: str | Path | None = None,
    ) -> None:
        self.csv_dict = TechnicalDictionary(csv_path)
        json_path = Path(breton_json_path).expanduser() if breton_json_path else BRETON_DICT_SEED
        self.breton_path = json_path
        self.term_rules: list[TermRule] = []
        self.concept_rules: list[ConceptRule] = []
        self.evidences: list[dict[str, Any]] = []
        self.instructions: list[dict[str, str]] = []
        self.breton_sha256 = ""

        if json_path.is_file():
            raw = json_path.read_bytes()
            self.breton_sha256 = hashlib.sha256(raw).hexdigest()
            payload = json.loads(raw.decode("utf-8-sig"))
            for row in payload.get("terms", []):
                variant = TechnicalDictionary.clean(row.get("Variante", ""))
                canonical = TechnicalDictionary.clean(row.get("Termine normalizzato", ""))
                if not variant or not canonical or variant == canonical:
                    continue
                rx = re.compile(r"(?<![\w.])" + re.escape(variant) + r"(?![\w.])")
                self.term_rules.append(
                    TermRule(
                        code=str(row.get("Codice", "")).strip(),
                        normalized_term=canonical,
                        variant=variant,
                        required_context=str(row.get("Contesto richiesto", "")).strip(),
                        mode=str(row.get("Modalita", "")).strip(),
                        preserve_note=str(row.get("Non accorpare / preservare", "")).strip(),
                        regex=rx,
                    )
                )
            self.term_rules.sort(key=lambda r: (-len(r.variant), r.variant))

            for row in payload.get("concept_proposals", []):
                variant = TechnicalDictionary.clean(row.get("Variante", ""))
                cname = str(row.get("Termine normalizzato", "")).strip()
                if variant and cname:
                    self.concept_rules.append(
                        ConceptRule(
                            code=str(row.get("Codice", "")).strip(),
                            concept_name=cname,
                            variant=variant,
                            required_context=str(row.get("Contesto richiesto", "")).strip(),
                            preserve_note=str(row.get("Non accorpare / preservare", "")).strip(),
                        )
                    )
            self.evidences = list(payload.get("evidences", []))
            self.instructions = list(payload.get("instructions", []))

        combined = f"{self.csv_dict.sha256}:{self.breton_sha256}".encode()
        self.combined_sha256 = hashlib.sha256(combined).hexdigest()

    @staticmethod
    def _context_matches(cleaned_text: str, required_context: str) -> bool:
        if not required_context:
            return True
        hints = _CONTEXT_KEYWORDS.get(required_context)
        if not hints:
            return True
        return any(tok in cleaned_text for tok in hints)

    def normalize(self, text: str) -> NormalizationResult:
        """Restituisce un oggetto con testo originale preservato e testo normalizzato separato."""
        original = str(text or "")
        cleaned = self.csv_dict.clean(original)
        # 1. Normalizzazione base approvata CSV esistente
        work = self.csv_dict.normalize(cleaned)
        applied: list[str] = []

        # 2. Normalizzazione contestuale Breton (T*) preservando token/codici numerici
        protected_spans: list[tuple[int, int]] = [m.span() for m in _PROTECTED_RE.finditer(work)]
        for rule in self.term_rules:
            if rule.mode == "Contesto" and not self._context_matches(work, rule.required_context):
                continue
            # Evita di sostituire "all" se seguito da parola inglese comune
            if rule.variant == "all" and re.search(r"\ball\s+(?:the|axes|in|ready|right|good|ok)\b", work):
                continue
            # Sostituzione sicura solo se fuori da codici protetti (es. T001 vs SW)
            if rule.regex.search(work):
                new_work = []
                last = 0
                changed = False
                for m in rule.regex.finditer(work):
                    s, e = m.span()
                    if any(ps <= s and e <= pe for ps, pe in protected_spans) and re.search(r"\d", work[s:e]):
                        continue
                    new_work.append(work[last:s])
                    new_work.append(rule.normalized_term)
                    last = e
                    changed = True
                if changed:
                    new_work.append(work[last:])
                    work = "".join(new_work)
                    applied.append(f"{rule.code}:{rule.variant}->{rule.normalized_term}")
                    protected_spans = [m.span() for m in _PROTECTED_RE.finditer(work)]

        work = " ".join(work.split())
        matched_concepts: list[str] = []
        for c in self.concept_rules:
            if c.variant in work or (
                len(c.variant.split()) >= 2 and all(w in work for w in c.variant.split()[:3] if len(w) > 3)
            ):
                label = f"{c.code} {c.concept_name}"
                if label not in matched_concepts:
                    matched_concepts.append(label)

        return NormalizationResult(
            original_text=original,
            normalized_text=work,
            applied_rules=applied,
            matched_concepts=matched_concepts[:5],
        )

    def normalize_text(self, text: str) -> str:
        return self.normalize(text).normalized_text

    def retrieve_relevant_context(self, text: str, *, limit: int = 8) -> dict[str, Any]:
        """Estrae dinamicamente solo voci del dizionario utili per questa anomalia."""
        cleaned = self.csv_dict.clean(text)
        norm_res = self.normalize(text)
        tokens = set(re.findall(r"[a-zà-öø-ÿ0-9]{2,}", cleaned + " " + norm_res.normalized_text))

        relevant_terms: list[dict[str, str]] = []
        seen_terms: set[tuple[str, str]] = set()
        for rule in self.term_rules:
            var_tokens = set(re.findall(r"[a-zà-öø-ÿ0-9]{2,}", rule.variant))
            term_tokens = set(re.findall(r"[a-zà-öø-ÿ0-9]{2,}", rule.normalized_term))
            if (var_tokens & tokens) or (term_tokens & tokens):
                k = (rule.code, rule.normalized_term)
                if k not in seen_terms:
                    seen_terms.add(k)
                    relevant_terms.append(
                        {
                            "codice": rule.code,
                            "variante": rule.variant,
                            "termine_normalizzato": rule.normalized_term,
                            "contesto": rule.required_context,
                            "non_accorpare": rule.preserve_note,
                        }
                    )
                if len(relevant_terms) >= limit:
                    break

        relevant_concepts: list[dict[str, str]] = []
        seen_concepts: set[str] = set()
        for cr in self.concept_rules:
            c_tokens = set(re.findall(r"[a-zà-öø-ÿ0-9]{3,}", cr.variant + " " + cr.concept_name.lower()))
            overlap = len(c_tokens & tokens)
            if overlap >= 2 and cr.code not in seen_concepts:
                seen_concepts.add(cr.code)
                relevant_concepts.append(
                    {
                        "codice": cr.code,
                        "concetto": cr.concept_name,
                        "contesto": cr.required_context,
                        "non_accorpare": cr.preserve_note,
                    }
                )
            if len(relevant_concepts) >= max(3, limit // 2):
                break

        return {
            "applied_normalizations": norm_res.applied_rules[:limit],
            "relevant_terms": relevant_terms,
            "candidate_concepts": relevant_concepts,
        }

    def check_technical_conflict(self, text_a: str, text_b: str) -> str | None:
        """Verifica vincoli tecnici espliciti (assi, fluidi, stati opposti, negazioni, codici, licenze)."""
        from ..semantic import _extract_explicit_axes, _extract_fluids

        la = self.csv_dict.clean(text_a)
        lb = self.csv_dict.clean(text_b)

        axes_a = _extract_explicit_axes(la)
        axes_b = _extract_explicit_axes(lb)
        if axes_a and axes_b and axes_a != axes_b:
            return (
                f"Assi macchina differenti ({', '.join(sorted(a.upper() for a in axes_a))} "
                f"vs {', '.join(sorted(b.upper() for b in axes_b))})"
            )

        fluids_a = _extract_fluids(la)
        fluids_b = _extract_fluids(lb)
        if fluids_a and fluids_b and fluids_a.isdisjoint(fluids_b):
            return f"Fluidi/impianti differenti ({', '.join(sorted(fluids_a))} vs {', '.join(sorted(fluids_b))})"

        # Contrasti di stato espliciti dalle Istruzioni Breton e regole dominio §11
        state_pairs = (
            (r"\bporte?\s+apert[ae]\b", r"\bporte?\s+chius[ae]\b", "Stato porte opposto (aperte vs chiuse)"),
            (r"\b(?:accesso|stato)?\s*\bon\b", r"\b(?:accesso|stato)?\s*\boff\b", "Stato ON vs OFF opposto"),
            (r"\bapert[oa]\b", r"\bchius[oa]\b", "Stato aperto vs chiuso opposto"),
            (r"\bsinistr[oa]\b|\bsx\b", r"\bdestr[oa]\b|\bdx\b", "Lato sinistro vs destro opposto"),
            (
                r"\b(?:alt[oaie]|superiore|superiori|sopra)\b",
                r"\b(?:bass[oaie]|inferiore|inferiori|sotto)\b",
                "Posizione/soglia opposta (alto vs basso)",
            ),
            (
                r"\b(?:eccessiv[oaie]|tropp[oa]\s+alt[oa]|sovrapressione)\b",
                r"\b(?:insufficient[ei]|assenza\s+di|mancanza\s+di|senza\s+gioc[oa]|sottopressione)\b",
                "Livello/gioco/pressione opposto (eccesso vs assenza)",
            ),
            (
                r"\b(?:non\s+si\s+avvia|non\s+parte|mancato\s+avvio)\b",
                r"\b(?:non\s+si\s+arresta|non\s+si\s+ferma|mancato\s+arresto)\b",
                "Stato funzionale opposto (avvio vs arresto)",
            ),
            (
                r"\b(?:non\s+sale|salita)\b",
                r"\b(?:non\s+scende|discesa|cade)\b",
                "Direzione movimento opposta (salita vs discesa)",
            ),
            (
                r"\b(?:mancato\s+intervento|non\s+interviene)\b",
                r"\b(?:intervento\s+intempestivo|falso\s+intervento)\b",
                "Comportamento protezione opposto (mancato vs intempestivo)",
            ),
            (
                r"\bmancan(?:o|te|ti|za)\b|\bnon\s+ordinat[aei]\b",
                r"\bda\s+registrare\b|\bda\s+completare\b|\bregistrazione\b",
                "Licenze mancanti vs registrazione incompleta",
            ),
        )
        for rx_pos, rx_neg, reason in state_pairs:
            a1, a2 = bool(re.search(rx_pos, la)), bool(re.search(rx_neg, la))
            b1, b2 = bool(re.search(rx_pos, lb)), bool(re.search(rx_neg, lb))
            if (a1 and b2 and not a2 and not b1) or (a2 and b1 and not a1 and not b2):
                return reason

        if not compatible(text_a, text_b):
            return "Incompatibilità tecnica rilevata dalle regole (negazione, valore numerico, codice o documento)."
        return None
