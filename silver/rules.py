"""Chargement et validation des règles Silver (``config/silver/rules.yml``).

Le moteur ne contient AUCUNE règle métier en dur : il interroge ce module pour savoir
si une règle est active et avec quels paramètres. Garanties :

- une règle ``EN_ATTENTE`` ne peut pas être active (refus au chargement) ;
- ``require()`` lève ``RuleNotActive`` pour une règle en attente ou désactivée, ce qui
  empêche toute exécution automatique d'une règle non validée ;
- l'empreinte SHA-256 du fichier est calculée pour la traçabilité (``silver_run``).
"""
from __future__ import annotations

import datetime as dt
import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

RULES_PATH = Path(__file__).resolve().parent.parent / "config" / "silver" / "rules.yml"

STATUSES = ("VALIDEE", "EN_ATTENTE")
TYPES = ("transformation", "controle", "detection", "diagnostic")
REQUIRED_FIELDS = ("id", "version", "titre", "categorie", "type", "statut", "active",
                   "justification", "validateur", "date", "source")


class RulesError(ValueError):
    """Fichier de règles invalide."""


class RuleNotActive(RuntimeError):
    """Tentative d'exécution d'une règle en attente ou désactivée."""


@dataclass(frozen=True)
class Rule:
    id: str
    version: int
    titre: str
    categorie: str
    type: str
    statut: str
    active: bool
    justification: str
    validateur: str | None
    date: dt.date
    source: str
    parametres: dict[str, Any] = field(default_factory=dict)

    @property
    def executable(self) -> bool:
        return self.statut == "VALIDEE" and self.active

    def ref(self) -> str:
        """Référence courte « id@version », utilisée dans les journaux."""
        return f"{self.id}@v{self.version}"


@dataclass(frozen=True)
class RuleSet:
    version: str
    date: dt.date
    reference_batch_id: str
    allowed_batch_ids: tuple[str, ...]
    expected_bronze_rules_version: str
    expected_volumes: dict[str, int]
    rules: dict[str, Rule]
    sha256: str
    path: str

    def get(self, rule_id: str) -> Rule:
        try:
            return self.rules[rule_id]
        except KeyError:
            raise RulesError(f"règle inconnue : {rule_id}") from None

    def is_active(self, rule_id: str) -> bool:
        return self.get(rule_id).executable

    def require(self, rule_id: str) -> Rule:
        """Renvoie la règle si elle est validée ET active ; sinon lève RuleNotActive."""
        rule = self.get(rule_id)
        if not rule.executable:
            raise RuleNotActive(
                f"{rule_id} ({rule.statut}, active={rule.active}) : exécution refusée")
        return rule

    def params(self, rule_id: str) -> dict[str, Any]:
        return self.require(rule_id).parametres

    def by_status(self, statut: str) -> list[Rule]:
        return [r for r in self.rules.values() if r.statut == statut]


def _as_date(value: Any, where: str) -> dt.date:
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value))
    except ValueError:
        raise RulesError(f"{where} : date invalide") from None


def _parse_rule(raw: dict, index: int) -> Rule:
    where = f"règle n°{index + 1} ({raw.get('id', '?')})"
    missing = [f for f in REQUIRED_FIELDS if f not in raw]
    if missing:
        raise RulesError(f"{where} : champs manquants {missing}")
    unknown = set(raw) - set(REQUIRED_FIELDS) - {"parametres"}
    if unknown:
        raise RulesError(f"{where} : champs inconnus {sorted(unknown)}")
    if raw["statut"] not in STATUSES:
        raise RulesError(f"{where} : statut {raw['statut']!r} hors {STATUSES}")
    if raw["type"] not in TYPES:
        raise RulesError(f"{where} : type {raw['type']!r} hors {TYPES}")
    if not isinstance(raw["active"], bool):
        raise RulesError(f"{where} : 'active' doit être un booléen")
    if not isinstance(raw["version"], int) or raw["version"] < 0:
        raise RulesError(f"{where} : version entière positive attendue")
    if raw["statut"] == "EN_ATTENTE" and raw["active"]:
        raise RulesError(f"{where} : une règle EN_ATTENTE ne peut pas être active")
    if raw["statut"] == "VALIDEE":
        if not raw["validateur"]:
            raise RulesError(f"{where} : une règle VALIDEE doit avoir un validateur")
        if raw["version"] < 1:
            raise RulesError(f"{where} : une règle VALIDEE a une version >= 1")
    if not str(raw["justification"]).strip():
        raise RulesError(f"{where} : justification vide")
    params = raw.get("parametres") or {}
    if not isinstance(params, dict):
        raise RulesError(f"{where} : 'parametres' doit être un dictionnaire")
    return Rule(
        id=str(raw["id"]), version=raw["version"], titre=str(raw["titre"]),
        categorie=str(raw["categorie"]), type=raw["type"], statut=raw["statut"],
        active=raw["active"], justification=" ".join(str(raw["justification"]).split()),
        validateur=raw["validateur"], date=_as_date(raw["date"], where),
        source=str(raw["source"]), parametres=params,
    )


def parse_rules(content: bytes, path: str = "<mémoire>") -> RuleSet:
    """Analyse et valide le contenu YAML d'un fichier de règles."""
    data = yaml.safe_load(content.decode("utf-8"))
    if not isinstance(data, dict):
        raise RulesError("racine YAML : dictionnaire attendu")
    for key in ("version", "date", "lot_bronze_reference", "lots_bronze_autorises",
                "regles_typage_bronze_attendues", "regles"):
        if key not in data:
            raise RulesError(f"clé racine manquante : {key}")
    rules: dict[str, Rule] = {}
    for i, raw in enumerate(data["regles"]):
        rule = _parse_rule(raw, i)
        if rule.id in rules:
            raise RulesError(f"identifiant de règle en double : {rule.id}")
        rules[rule.id] = rule
    allowed = tuple(str(b) for b in data["lots_bronze_autorises"])
    reference = str(data["lot_bronze_reference"])
    if reference not in allowed:
        raise RulesError("le lot de référence doit figurer dans lots_bronze_autorises")
    return RuleSet(
        version=str(data["version"]), date=_as_date(data["date"], "racine"),
        reference_batch_id=reference, allowed_batch_ids=allowed,
        expected_bronze_rules_version=str(data["regles_typage_bronze_attendues"]),
        expected_volumes={k: int(v) for k, v in (data.get("controles_lot_reference") or {}).items()},
        rules=rules, sha256=hashlib.sha256(content).hexdigest(), path=path,
    )


def load_rules(path: Path | str = RULES_PATH) -> RuleSet:
    path = Path(path)
    return parse_rules(path.read_bytes(), path=str(path))


def rules_table(ruleset: RuleSet) -> list[dict]:
    """Vue tabulaire des règles (Notebook, rapports)."""
    return [{"id": r.id, "version": r.version, "statut": r.statut, "active": r.active,
             "type": r.type, "categorie": r.categorie, "titre": r.titre,
             "validateur": r.validateur or "—", "date": r.date.isoformat(), "source": r.source}
            for r in ruleset.rules.values()]
