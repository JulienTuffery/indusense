"""Journalisation des transformations Silver.

Chaque entrée référence la règle appliquée (``id@version``), la table, l'action et un
comptage. Les détails ne contiennent que des comptages, des identifiants techniques ou
des codes machine : aucune donnée personnelle, aucune valeur de connexion.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from silver.rules import Rule


@dataclass(frozen=True)
class JournalEntry:
    rule_ref: str
    table: str
    action: str
    count: int
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class TransformationJournal:
    entries: list[JournalEntry] = field(default_factory=list)

    def record(self, rule: Rule | str, table: str, action: str, count: int, **details: Any) -> None:
        ref = rule.ref() if isinstance(rule, Rule) else rule
        self.entries.append(JournalEntry(ref, table, action, int(count), details))

    def to_list(self) -> list[dict]:
        return [asdict(e) for e in self.entries]

    def total(self, rule_id: str, action: str | None = None) -> int:
        return sum(e.count for e in self.entries
                   if e.rule_ref.split("@")[0] == rule_id and (action is None or e.action == action))
