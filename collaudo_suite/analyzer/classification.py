"""Classificazione tecnica per categorie basata su regole JSON configurabili."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

SEED_RULES = Path(__file__).resolve().parents[1] / "assets" / "Regole_classificazione.json"


class ClassificationRules:
    def __init__(self, path: str = "") -> None:
        self.path = Path(path).expanduser() if path else SEED_RULES
        raw = self.path.read_bytes()
        self.sha256 = hashlib.sha256(raw).hexdigest()
        data = json.loads(raw.decode("utf-8-sig"))
        if data.get("schema") != 1:
            raise ValueError("Schema regole non supportato (atteso 1).")
        self.categories = self._compile(data["categorie"], "categoria")

    @staticmethod
    def _compile(rows: list[dict[str, str]], label_key: str) -> list[tuple[str, re.Pattern[str]]]:
        result: list[tuple[str, re.Pattern[str]]] = []
        for row in rows:
            label = row[label_key].strip()
            pattern = row["pattern"].strip()
            if not label or not pattern:
                raise ValueError("Regola di classificazione vuota.")
            result.append((label, re.compile(pattern, re.IGNORECASE)))
        return result

    def classify(self, original: object, normalized: object = None) -> dict[str, str]:
        text = str(original) + "\n" + str(normalized or "")
        categories = sorted({label for label, rx in self.categories if rx.search(text)})
        return {"CATEGORIA PROPOSTA": " | ".join(categories) or "Non classificata"}

    @staticmethod
    def aggregate(classifications: list[dict[str, str]]) -> dict[str, str]:
        categories = sorted(
            {cat for r in classifications for cat in r["CATEGORIA PROPOSTA"].split(" | ") if cat != "Non classificata"}
        )
        return {"CATEGORIA PROPOSTA": " | ".join(categories) or "Non classificata"}
