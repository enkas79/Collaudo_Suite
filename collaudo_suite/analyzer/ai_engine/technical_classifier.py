"""Classificatore tecnico ibrido: regole deterministiche, contesto Breton e validazione LLM."""
from __future__ import annotations

from typing import Any

from ..classification import ClassificationRules
from .dictionary_manager import BretonDictionaryManager


class HybridTechnicalClassifier:
    """Combina regole JSON, dizionario Breton e opzionale estrazione LLM."""

    def __init__(
        self,
        rules: ClassificationRules,
        dictionary: BretonDictionaryManager,
        *,
        classification_threshold: float = 0.70,
    ) -> None:
        self.rules = rules
        self.dictionary = dictionary
        raw_thr = float(classification_threshold)
        self.classification_threshold = raw_thr / 100.0 if raw_thr > 1.0 else max(0.0, min(1.0, raw_thr))

    def classify_record(
        self,
        original_text: str,
        normalized_text: str,
        *,
        llm_info: dict[str, Any] | None = None,
    ) -> dict[str, str]:
        base = self.rules.classify(original_text, normalized_text)
        base_cat = base.get("CATEGORIA PROPOSTA", "Non classificata")

        norm_res = self.dictionary.normalize(original_text)
        concetti_breton = ", ".join(norm_res.matched_concepts)
        if not llm_info or not llm_info.get("valid_json") or llm_info.get("decision") == "REVIEW_REQUIRED":
            return {
                "CATEGORIA PROPOSTA": base_cat,
                "COMPONENTE_AI": "",
                "SINTOMO_AI": "",
                "MODALITA_GUASTO_AI": "",
                "CONDIZIONE_OPERATIVA_AI": "",
                "CAUSA_IPOTETICA_AI": "",
                "CAUSA_CONFERMATA_AI": "",
                "INTERVENTO_AI": "",
                "CONCETTO_DIZIONARIO_BRETON": concetti_breton,
            }

        raw_conf = float(llm_info.get("confidenza", 0.0) or 0.0)
        conf = raw_conf / 100.0 if raw_conf > 1.0 else raw_conf
        llm_cat = str(llm_info.get("categoria_tecnica", "") or "").strip()
        final_cat = base_cat
        if conf >= self.classification_threshold and llm_cat and llm_cat.casefold() != "non classificata":
            if base_cat == "Non classificata":
                final_cat = llm_cat
            elif llm_cat.casefold() not in base_cat.casefold():
                final_cat = f"{base_cat} | {llm_cat}"

        return {
            "CATEGORIA PROPOSTA": final_cat,
            "COMPONENTE_AI": str(llm_info.get("componente", "") or "").strip(),
            "SINTOMO_AI": str(llm_info.get("sintomo", "") or "").strip(),
            "MODALITA_GUASTO_AI": str(llm_info.get("modalita_guasto", "") or "").strip(),
            "CONDIZIONE_OPERATIVA_AI": str(llm_info.get("condizione_operativa", "") or "").strip(),
            "CAUSA_IPOTETICA_AI": str(llm_info.get("causa_ipotetica", "") or "").strip(),
            "CAUSA_CONFERMATA_AI": str(llm_info.get("causa_confermata", "") or "").strip(),
            "INTERVENTO_AI": str(llm_info.get("intervento_correttivo", "") or "").strip(),
            "CONCETTO_DIZIONARIO_BRETON": concetti_breton,
        }

    def aggregate_group(self, items: list[dict[str, str]]) -> dict[str, str]:
        base = self.rules.aggregate(
            [{"CATEGORIA PROPOSTA": it.get("CATEGORIA PROPOSTA", "Non classificata")} for it in items]
        )
        components = sorted({it.get("COMPONENTE_AI", "") for it in items if it.get("COMPONENTE_AI", "").strip()})
        modes = sorted({it.get("MODALITA_GUASTO_AI", "") for it in items if it.get("MODALITA_GUASTO_AI", "").strip()})
        breton = sorted(
            {
                part.strip()
                for it in items
                for part in it.get("CONCETTO_DIZIONARIO_BRETON", "").split(",")
                if part.strip()
            }
        )
        out = {
            "CATEGORIA PROPOSTA": base.get("CATEGORIA PROPOSTA", "Non classificata"),
            "COMPONENTI_AI": ", ".join(components),
            "CONCETTO_DIZIONARIO_BRETON": ", ".join(breton[:3]),
        }
        if modes:
            out["MODALITA_GUASTO_AI"] = ", ".join(modes[:3])
        return out
