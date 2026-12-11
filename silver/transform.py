"""Moteur de transformation Bronze -> Silver (en mémoire, déterministe, sans écriture).

Les règles viennent de ``config/silver/rules.yml`` (``silver.rules``). Ce module ne
contient aucune règle métier en dur : il applique les règles VALIDÉES et actives, et
refuse d'exécuter une règle en attente (``RuleSet.require``).

Fonctions principales :
- conversion des types (``Converter``) : Decimal pour les mesures, aucune perte ;
- déduplication des réémissions (``deduplicate_emissions``) ;
- construction des entités et de leur provenance (``build_*``) ;
- correction des maintenances (``build_maintenances``) ;
- contrôle des références (``check_references``) ;
- bilan de rapprochement (``reconcile``).

Toute anomalie bloquante est collectée dans ``SilverBuild.issues`` : une construction
avec des anomalies ne doit jamais être persistée. Les messages ne contiennent que des
noms de colonnes, des positions source et des identifiants techniques.
"""
from __future__ import annotations

import datetime as dt
import re
import uuid
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

from silver.journal import TransformationJournal
from silver.models import EXCLUDED_PERSONAL_COLUMNS, INCIDENT_TYPE_COLUMNS
from silver.rules import RuleSet

UTC = dt.timezone.utc
NUMBER = re.compile(r"[+-]?\d+(\.\d+)?")
INTEGER = re.compile(r"[+-]?\d+")
OFFSET_SUFFIX = re.compile(r"^(?P<base>.+?)(?P<sign>[+-])(?P<hh>\d{2})(?::?(?P<mm>\d{2}))?$")

MEASURES = ("temperature_c", "pressure_bar", "voltage_mean_v", "rotation_mean_rpm")


# ---------------------------------------------------------------------------
# Anomalies
# ---------------------------------------------------------------------------
class ConversionError(ValueError):
    """Valeur non convertible ; le message ne contient jamais la valeur source."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class BuildIssue:
    code: str                 # ex. conversion, identifiant_double, reference_orpheline
    rule_ref: str
    table: str
    message: str
    count: int = 1
    examples: tuple = ()      # positions source ou identifiants techniques (jamais de valeur personnelle)


# ---------------------------------------------------------------------------
# Conversion des types
# ---------------------------------------------------------------------------
class Converter:
    """Conversions texte -> types Silver, paramétrées par rules.yml."""

    def __init__(self, ruleset: RuleSet):
        miss = ruleset.params("SIL-MISS-01")
        self.strip = bool(miss.get("ignorer_espaces", True))
        self.casefold = bool(miss.get("ignorer_casse", True))
        self.tokens = frozenset(self._norm(t) for t in miss["jetons"])
        typ = ruleset.params("SIL-TYP-01")
        self.true_values = frozenset(typ["booleen_vrai"])
        self.false_values = frozenset(typ["booleen_faux"])
        t = ruleset.params("SIL-TIME-01")
        self.fmt_telemetry = t["format_telemetrie"]
        self.fmt_date = t["format_incident_date"]
        self.fmt_time = t["format_incident_heure"]
        self.source_tz = dt.timezone(dt.timedelta(minutes=int(t["decalage_minutes"])))
        self.fmt_maintenance = ruleset.params("SIL-TIME-02")["format_maintenance"]
        self.missing_counter: Counter = Counter()   # (colonne, jeton normalisé) -> nombre

    def _norm(self, value: str) -> str:
        v = value.strip() if self.strip else value
        return v.casefold() if self.casefold else v

    def is_missing(self, value: str | None) -> bool:
        """SIL-MISS-01 : NULL SQL, chaîne vide, « NULL », « N/A » (selon rules.yml)."""
        return value is None or self._norm(value) in self.tokens

    def _missing(self, value: str | None, column: str) -> bool:
        if self.is_missing(value):
            self.missing_counter[(column, "NULL SQL" if value is None else repr(self._norm(value)))] += 1
            return True
        return False

    # -- valeurs scalaires --------------------------------------------------
    def decimal(self, value: str | None, column: str) -> Decimal | None:
        if self._missing(value, column):
            return None
        v = value.strip()
        if not NUMBER.fullmatch(v):
            raise ConversionError("nombre décimal attendu")
        try:
            return Decimal(v)        # aucune conversion par float : précision conservée
        except InvalidOperation:
            raise ConversionError("nombre décimal invalide") from None

    def integer(self, value: str | None, column: str) -> int | None:
        if self._missing(value, column):
            return None
        v = value.strip()
        if not INTEGER.fullmatch(v):
            raise ConversionError("entier attendu")
        return int(v)

    def boolean(self, value: str | None, column: str) -> bool | None:
        if self._missing(value, column):
            return None
        v = value.strip()
        if v in self.true_values:
            return True
        if v in self.false_values:
            return False
        raise ConversionError("booléen attendu")

    def date(self, value: str | None, column: str) -> dt.date | None:
        if self._missing(value, column):
            return None
        try:
            return dt.date.fromisoformat(value.strip())
        except ValueError:
            raise ConversionError("date AAAA-MM-JJ attendue") from None

    def text(self, value: str | None, column: str) -> str | None:
        """Texte descriptif : absence reconnue -> NULL, sinon valeur inchangée."""
        return None if self._missing(value, column) else value

    def identifier(self, value: str | None) -> str:
        """SIL-TYP-02 : identifiant recopié à l'identique ; absent -> anomalie."""
        if self.is_missing(value):
            raise ConversionError("identifiant absent")
        return value

    # -- horodatages ------------------------------------------------------------
    def telemetry_ts(self, value: str | None) -> dt.datetime:
        """SIL-TIME-01 : heure source en UTC+0 -> instant aware."""
        if self.is_missing(value):
            raise ConversionError("horodatage absent")
        try:
            naive = dt.datetime.strptime(value.strip(), self.fmt_telemetry)
        except ValueError:
            raise ConversionError("horodatage de télémétrie hors format") from None
        return naive.replace(tzinfo=self.source_tz).astimezone(UTC)

    def incident_ts(self, date_value: str | None, time_value: str | None) -> dt.datetime:
        """SIL-TIME-01 : date + heure de l'incident, en UTC+0."""
        if self.is_missing(date_value) or self.is_missing(time_value):
            raise ConversionError("date ou heure d'incident absente")
        try:
            d = dt.datetime.strptime(date_value.strip(), self.fmt_date).date()
            t = dt.datetime.strptime(time_value.strip(), self.fmt_time).time()
        except ValueError:
            raise ConversionError("date ou heure d'incident hors format") from None
        return dt.datetime.combine(d, t, tzinfo=self.source_tz).astimezone(UTC)

    def maintenance_ts(self, value: str | None) -> tuple[dt.datetime, int]:
        """SIL-TIME-02 : instant avec décalage explicite ; renvoie (instant UTC, décalage en minutes)."""
        if self.is_missing(value):
            raise ConversionError("horodatage de maintenance absent")
        m = OFFSET_SUFFIX.match(value.strip())
        if not m:
            raise ConversionError("décalage horaire explicite attendu")
        try:
            naive = dt.datetime.strptime(m["base"], self.fmt_maintenance)
        except ValueError:
            raise ConversionError("horodatage de maintenance hors format") from None
        minutes = int(m["hh"]) * 60 + int(m["mm"] or 0)
        minutes = -minutes if m["sign"] == "-" else minutes
        tz = dt.timezone(dt.timedelta(minutes=minutes))
        return naive.replace(tzinfo=tz).astimezone(UTC), minutes


# ---------------------------------------------------------------------------
# Résultat d'une construction en mémoire
# ---------------------------------------------------------------------------
@dataclass
class DedupStats:
    bronze_rows: int = 0
    observations: int = 0
    multiple_groups: int = 0
    group_sizes: dict[int, int] = field(default_factory=dict)     # taille -> nombre de groupes
    superseded: int = 0


@dataclass
class SilverBuild:
    batch_id: str
    rules_version: str
    rules_sha256: str
    tables: dict[str, list[dict]] = field(default_factory=dict)  # table Silver -> lignes (sans silver_run_id)
    issues: list[BuildIssue] = field(default_factory=list)
    journal: TransformationJournal = field(default_factory=TransformationJournal)
    dedup: DedupStats = field(default_factory=DedupStats)
    reconciliation: list[dict] = field(default_factory=list)
    invariants: list[dict] = field(default_factory=list)
    exclusions: dict[str, list[dict]] = field(default_factory=dict)    # table -> exclusions tracées

    @property
    def ok(self) -> bool:
        return not self.issues and all(i["ok"] for i in self.invariants)

    def rows(self, table: str) -> list[dict]:
        return self.tables.get(table, [])


def _issue(build: SilverBuild, code: str, rule_ref: str, table: str, message: str,
           examples: Iterable = ()) -> None:
    ex = tuple(examples)
    build.issues.append(BuildIssue(code, rule_ref, table, message, max(len(ex), 1), ex[:20]))


def _prov(row: dict, **extra) -> dict:
    return {"batch_id": uuid.UUID(str(row["batch_id"])), "source_record_index": row["source_record_index"],
            "row_checksum": row["row_checksum"], **extra}


def _check_unique_ids(build: SilverBuild, table: str, ids: list[tuple[str, int]], ruleset: RuleSet) -> None:
    """SIL-TYP-02 : un identifiant en double bloque (aucune règle de consolidation validée)."""
    counts = Counter(i for i, _ in ids)
    dup = sorted(i for i, n in counts.items() if n > 1)
    if dup:
        _issue(build, "identifiant_double", ruleset.get("SIL-TYP-02").ref(), table,
               f"{len(dup)} identifiant(s) en double sans règle de consolidation validée", dup)


# ---------------------------------------------------------------------------
# Machines
# ---------------------------------------------------------------------------
def build_machines(build: SilverBuild, rows: list[dict], conv: Converter, ruleset: RuleSet) -> None:
    ruleset.require("SIL-TYP-02")
    entities, prov, errors, ids = [], [], [], []
    for r in rows:
        try:
            code = conv.identifier(r["machine_code"])
            entities.append({
                "machine_code": code,
                "commissioning_date": conv.date(r["commissioning_date"], "machine.commissioning_date"),
                "max_daily_capacity": conv.integer(r["max_daily_capacity"], "machine.max_daily_capacity"),
                "max_hourly_capacity_pieces": conv.integer(r["max_hourly_capacity_pieces"],
                                                           "machine.max_hourly_capacity_pieces"),
                "model": conv.text(r["model"], "machine.model"),
                "production_line": conv.text(r["production_line"], "machine.production_line"),
                "location": conv.text(r["location"], "machine.location"),
                "criticality": conv.text(r["criticality"], "machine.criticality"),
            })
            ids.append((code, r["source_record_index"]))
            prov.append(_prov(r, machine_code=code))
        except ConversionError as e:
            errors.append((r["source_record_index"], e.reason))
    for reason, positions in _group_errors(errors).items():
        _issue(build, "conversion", ruleset.get("SIL-TYP-01").ref(), "machine", reason, positions)
    _check_unique_ids(build, "machine", ids, ruleset)
    build.tables["machine"] = entities
    build.tables["machine_provenance"] = prov


def _group_errors(errors: list[tuple[int, str]]) -> dict[str, list[int]]:
    out: dict[str, list[int]] = defaultdict(list)
    for pos, reason in errors:
        out[reason].append(pos)
    return out


# ---------------------------------------------------------------------------
# Télémétrie : déduplication des réémissions (SIL-DEDUP-01)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class EmissionGroup:
    key: tuple
    emissions: tuple[dict, ...]      # triées par source_record_index croissant (ordre de réception)

    @property
    def retained(self) -> dict:
        return self.emissions[-1]    # dernière émission reçue

    @property
    def superseded(self) -> tuple[dict, ...]:
        return self.emissions[:-1]


def deduplicate_emissions(emissions: Iterable[dict], key: tuple[str, ...]) -> list[EmissionGroup]:
    """Regroupe les émissions par clé et retient celle de source_record_index MAXIMAL.

    Aucune valeur n'est calculée ni mélangée : la ligne retenue l'est intégralement.
    Résultat trié par clé (déterministe).
    """
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for e in emissions:
        groups[tuple(e[k] for k in key)].append(e)
    return [EmissionGroup(k, tuple(sorted(v, key=lambda e: e["source_record_index"])))
            for k, v in sorted(groups.items(), key=lambda kv: kv[0])]


def build_telemetry(build: SilverBuild, rows: list[dict], conv: Converter, ruleset: RuleSet) -> None:
    dedup_rule = ruleset.require("SIL-DEDUP-01")
    time_rule = ruleset.require("SIL-TIME-01")
    ref_rule = ruleset.require("SIL-REF-01")
    key = tuple(dedup_rule.parametres["cle_regroupement"])
    if key != ("machine_code", "observed_at_utc"):
        raise ValueError("SIL-DEDUP-01 : clé de regroupement non prise en charge par le moteur")

    # 1. Clé de chaque émission (machine renommée, instant UTC)
    keyed, errors = [], []
    for r in rows:
        try:
            keyed.append({"machine_code": conv.identifier(r["machine_id"]),
                          "observed_at_utc": conv.telemetry_ts(r["timestamp"]), "_row": r,
                          "source_record_index": r["source_record_index"]})
        except ConversionError as e:
            errors.append((r["source_record_index"], e.reason))

    # 2. Regroupement et choix de la dernière émission
    groups = deduplicate_emissions(keyed, key)
    sizes = Counter(len(g.emissions) for g in groups)
    build.dedup = DedupStats(
        bronze_rows=len(rows), observations=len(groups),
        multiple_groups=sum(n for s, n in sizes.items() if s > 1),
        group_sizes=dict(sorted(sizes.items())),
        superseded=sum(len(g.superseded) for g in groups))

    # 3. Entités (ligne retenue intégralement) ; telemetry_id = rang dans l'ordre de la clé
    entities, prov = [], []
    for telemetry_id, g in enumerate(groups, start=1):
        r = g.retained["_row"]
        try:
            entity = {"telemetry_id": telemetry_id, "machine_code": g.key[0], "observed_at_utc": g.key[1]}
            for col in MEASURES:
                entity[col] = conv.decimal(r[col], f"telemetry.{col}")
            entity["pieces_produced"] = conv.integer(r["pieces_produced"], "telemetry.pieces_produced")
        except ConversionError as e:
            errors.append((r["source_record_index"], e.reason))
            continue
        entities.append(entity)
        for rank, e in enumerate(g.emissions, start=1):
            prov.append(_prov(e["_row"], telemetry_id=telemetry_id, emission_rank=rank,
                              is_retained=e is g.retained))

    for reason, positions in _group_errors(errors).items():
        _issue(build, "conversion", ruleset.get("SIL-TYP-01").ref(), "telemetry", reason, positions)
    build.tables["telemetry"] = entities
    build.tables["telemetry_provenance"] = prov
    build.journal.record(ref_rule, "telemetry", "renommage machine_id -> machine_code", len(keyed))
    build.journal.record(time_rule, "telemetry", "horodatage UTC+0 -> observed_at_utc", len(keyed))
    build.journal.record(dedup_rule, "telemetry", "dernière émission retenue", len(groups),
                         groupes_multiples=build.dedup.multiple_groups,
                         tailles_de_groupe={str(k): v for k, v in build.dedup.group_sizes.items()})
    build.journal.record(dedup_rule, "telemetry", "réémission écartée (provenance conservée)",
                         build.dedup.superseded)


# ---------------------------------------------------------------------------
# Incidents
# ---------------------------------------------------------------------------
def build_incidents(build: SilverBuild, rows: list[dict], conv: Converter, ruleset: RuleSet) -> None:
    scale = ruleset.require("SIL-INC-01")
    ruleset.require("SIL-INC-02")          # plusieurs types actifs : aucune contrainte d'exclusivité
    time_rule = ruleset.require("SIL-TIME-01")
    lo, hi = int(scale.parametres["minimum"]), int(scale.parametres["maximum"])
    shift_rule = ruleset.require("SIL-INC-11")
    slots = shift_rule.parametres["creneaux"]

    def shift_of(hour: int) -> str:
        for slot in slots:
            d, f = int(slot["debut"]), int(slot["fin"])
            if (d <= hour < f) if d < f else (hour >= d or hour < f):
                return slot["code"]
        raise ConversionError("heure hors des créneaux de shift")
    entities, prov, errors, ids, out_of_scale = [], [], [], [], []
    discordant: Counter = Counter()
    for r in rows:
        try:
            incident_id = conv.identifier(r["incident_id"])
            entity = {
                "incident_id": incident_id,
                "machine_code": conv.identifier(r["machine_id"]),
                "occurred_at_utc": conv.incident_ts(r["date"], r["time"]),
                "severity": conv.integer(r["severity"], "incident.severity"),
                "shift": None,
                **{c: conv.boolean(r[c], f"incident.{c}") for c in INCIDENT_TYPE_COLUMNS},
            }
        except ConversionError as e:
            errors.append((r["source_record_index"], e.reason))
            continue
        source_shift = conv.text(r["shift"], "incident.shift")
        entity["shift"] = shift_of(entity["occurred_at_utc"].hour)
        if source_shift != entity["shift"]:
            discordant[(source_shift or "NULL", entity["shift"], entity["occurred_at_utc"].hour)] += 1
        if entity["severity"] is not None and not lo <= entity["severity"] <= hi:
            out_of_scale.append(incident_id)
        entities.append(entity)
        ids.append((incident_id, r["source_record_index"]))
        prov.append(_prov(r, incident_id=incident_id))
    for reason, positions in _group_errors(errors).items():
        _issue(build, "conversion", ruleset.get("SIL-TYP-01").ref(), "incident", reason, positions)
    if out_of_scale:
        _issue(build, "gravite_hors_echelle", scale.ref(), "incident",
               f"gravité hors de l'échelle {lo}..{hi}", sorted(out_of_scale))
    _check_unique_ids(build, "incident", ids, ruleset)
    build.tables["incident"] = entities
    build.tables["incident_provenance"] = prov
    build.journal.record(time_rule, "incident", "date + heure UTC+0 -> occurred_at_utc", len(entities))
    build.journal.record(shift_rule, "incident", "shift calculé depuis l'heure UTC", len(entities))
    build.journal.record(shift_rule, "incident", "code shift source discordant (remplacé, provenance conservée)",
                         sum(discordant.values()),
                         detail={f"{s}->{c} ({h}h)": n for (s, c, h), n in sorted(discordant.items())})


# ---------------------------------------------------------------------------
# Maintenances et correction de machine (SIL-MNT-01)
# ---------------------------------------------------------------------------
def build_maintenances(build: SilverBuild, rows: list[dict], conv: Converter, ruleset: RuleSet) -> None:
    mnt_rule = ruleset.require("SIL-MNT-01")
    ruleset.require("SIL-MNT-02")          # lien incident facultatif
    time_rule = ruleset.require("SIL-TIME-02")
    justification = " ".join(mnt_rule.parametres["justification_journal"].split())

    # Index des incidents Silver construits + leur ligne Bronze (références de la correction)
    incidents = {e["incident_id"]: e for e in build.rows("incident")}
    incident_source = {p["incident_id"]: p for p in build.rows("incident_provenance")}

    entities, prov, corrections, errors, ids, unknown_incidents = [], [], [], [], [], []
    for r in rows:
        try:
            maintenance_id = conv.identifier(r["maintenance_id"])
            original_machine = conv.identifier(r["machine_code"])
            at, offset = conv.maintenance_ts(r["maintenance_at"])
            related = conv.text(r["related_incident_id"], "maintenance.related_incident_id")
            entity = {
                "maintenance_id": maintenance_id,
                "machine_code": original_machine,
                "maintenance_at": at,
                "maintenance_at_utc_offset_minutes": offset,
                "maintenance_type": conv.text(r["maintenance_type"], "maintenance.maintenance_type"),
                "action_type": conv.text(r["action_type"], "maintenance.action_type"),
                "component": conv.text(r["component"], "maintenance.component"),
                "description": conv.text(r["description"], "maintenance.description"),
                "related_incident_id": related,
                "duration_hours": conv.decimal(r["duration_hours"], "maintenance.duration_hours"),
            }
        except ConversionError as e:
            errors.append((r["source_record_index"], e.reason))
            continue
        if related is not None:
            incident = incidents.get(related)
            if incident is None:
                unknown_incidents.append(maintenance_id)
            elif incident["machine_code"] != original_machine:
                # La machine de l'incident fait foi ; Bronze n'est pas modifié
                entity["machine_code"] = incident["machine_code"]
                src = incident_source[related]
                corrections.append({
                    "maintenance_id": maintenance_id,
                    "related_incident_id": related,
                    "original_machine_code": original_machine,
                    "corrected_machine_code": incident["machine_code"],
                    "maintenance_batch_id": uuid.UUID(str(r["batch_id"])),
                    "maintenance_source_record_index": r["source_record_index"],
                    "incident_batch_id": src["batch_id"],
                    "incident_source_record_index": src["source_record_index"],
                    "rule_ref": mnt_rule.ref(),
                    "justification": justification,
                })
        entities.append(entity)
        ids.append((maintenance_id, r["source_record_index"]))
        prov.append(_prov(r, maintenance_id=maintenance_id))

    for reason, positions in _group_errors(errors).items():
        _issue(build, "conversion", ruleset.get("SIL-TYP-01").ref(), "maintenance", reason, positions)
    types_rule = ruleset.require("SIL-MNT-12")
    unknown_types = sorted(e["maintenance_id"] for e in entities
                           if e["maintenance_type"] not in types_rule.parametres["types"])
    if unknown_types:
        _issue(build, "type_maintenance_inconnu", types_rule.ref(), "maintenance",
               "maintenance_type hors proactive / reactive", unknown_types)
    if unknown_incidents:
        _issue(build, "incident_introuvable", mnt_rule.ref(), "maintenance",
               "related_incident_id absent des incidents Silver", sorted(unknown_incidents))
    _check_unique_ids(build, "maintenance", ids, ruleset)
    build.tables["maintenance"] = entities
    build.tables["maintenance_provenance"] = prov
    build.tables["maintenance_machine_correction"] = corrections
    build.journal.record(time_rule, "maintenance", "instant + décalage explicite conservé", len(entities))
    build.journal.record(mnt_rule, "maintenance", "machine corrigée par l'incident associé", len(corrections),
                         maintenances_liees=sum(e["related_incident_id"] is not None for e in entities))


# ---------------------------------------------------------------------------
# Exclusion des incidents sans type sans maintenance (SIL-INC-10)
# ---------------------------------------------------------------------------
def exclude_untyped_incidents(build: SilverBuild, ruleset: RuleSet) -> None:
    """Retire du Silver analytique les incidents sans type actif ET sans maintenance associée.

    Chaque exclusion est tracée avec sa provenance Bronze (build.exclusions)."""
    rule = ruleset.require("SIL-INC-10")
    linked = {m["related_incident_id"] for m in build.rows("maintenance") if m["related_incident_id"]}
    excluded = {i["incident_id"] for i in build.rows("incident")
                if not any(i[c] for c in INCIDENT_TYPE_COLUMNS) and i["incident_id"] not in linked}
    prov = {p["incident_id"]: p for p in build.rows("incident_provenance")}
    build.exclusions["incident"] = [
        {"incident_id": i, "batch_id": str(prov[i]["batch_id"]),
         "source_record_index": prov[i]["source_record_index"], "row_checksum": prov[i]["row_checksum"],
         "motif": "aucun type actif et aucune maintenance associée", "rule_ref": rule.ref()}
        for i in sorted(excluded)]
    build.tables["incident"] = [i for i in build.rows("incident") if i["incident_id"] not in excluded]
    build.tables["incident_provenance"] = [p for p in build.rows("incident_provenance")
                                           if p["incident_id"] not in excluded]
    build.journal.record(rule, "incident", "exclu du Silver analytique (tracé)", len(excluded),
                         incidents_sans_type=sum(1 for i in build.rows("incident")
                                                 if not any(i[c] for c in INCIDENT_TYPE_COLUMNS)) + len(excluded))


# ---------------------------------------------------------------------------
# Contrôle des références machine (SIL-REF-02)
# ---------------------------------------------------------------------------
def check_references(build: SilverBuild, ruleset: RuleSet) -> dict[str, list[str]]:
    """Codes machine absents du référentiel, par table. Une orpheline BLOQUE la construction :
    aucune ligne n'est supprimée et aucun attribut de référentiel n'est inventé."""
    rule = ruleset.require("SIL-REF-02")
    known = {m["machine_code"] for m in build.rows("machine")}
    orphans = {}
    for table in ("telemetry", "incident", "maintenance"):
        missing = sorted({e["machine_code"] for e in build.rows(table)} - known)
        orphans[table] = missing
        if missing:
            _issue(build, "reference_orpheline", rule.ref(), table,
                   "code(s) machine absent(s) du référentiel (SIL-REF-10 en attente)", missing)
    return orphans


# ---------------------------------------------------------------------------
# Règles EN ATTENTE : préparées, jamais exécutées automatiquement
# ---------------------------------------------------------------------------
def replace_invalid_measures_with_null(rows: list[dict], ruleset: RuleSet) -> list[dict]:
    """SIL-ATY-10 (EN ATTENTE) : remplacer 9999 et les négatives par NULL.

    ``ruleset.require`` lève RuleNotActive tant que la règle n'est pas validée et activée
    dans rules.yml. Le pipeline n'appelle PAS cette fonction.
    """
    ruleset.require("SIL-ATY-10")
    sentinel = ruleset.params("SIL-ATY-01")
    sentinels = {Decimal(v) for v in sentinel["valeurs_sentinelles"]}
    out = []
    for row in rows:
        new = dict(row)
        for col in ruleset.params("SIL-ATY-02")["variables"]:
            v = new.get(col)
            if v is not None and (v < 0 or (col == sentinel["variable"] and v in sentinels)):
                new[col] = None
        out.append(new)
    return out


# ---------------------------------------------------------------------------
# Bilan de rapprochement et invariants
# ---------------------------------------------------------------------------
PROVENANCE_OF = {"machine": "machine_provenance", "telemetry": "telemetry_provenance",
                 "incident": "incident_provenance", "maintenance": "maintenance_provenance"}
BRONZE_OF = {"machine": "machine", "telemetry": "telemetry",
             "incident": "releves_incidents", "maintenance": "maintenance"}
ENTITY_KEY = {"machine": "machine_code", "telemetry": "telemetry_id",
              "incident": "incident_id", "maintenance": "maintenance_id"}


def _inv(build: SilverBuild, name: str, expected: Any, actual: Any) -> None:
    build.invariants.append({"controle": name, "attendu": expected, "obtenu": actual,
                             "ok": expected == actual})


def reconcile(build: SilverBuild, bronze_counts: dict[str, int], ruleset: RuleSet,
              expected_volumes: dict[str, int] | None = None) -> None:
    """Bilan Bronze <-> Silver par table et contrôles d'invariants (aucune écriture)."""
    batch = uuid.UUID(build.batch_id)
    build.reconciliation = []
    for entity, prov_table in PROVENANCE_OF.items():
        prov = build.rows(prov_table)
        entities = build.rows(entity)
        superseded = sum(not p.get("is_retained", True) for p in prov)
        excluded = len(build.exclusions.get(entity, []))
        build.reconciliation.append({
            "table_silver": entity, "table_bronze": BRONZE_OF[entity],
            "lignes_bronze": bronze_counts[BRONZE_OF[entity]], "entites_silver": len(entities),
            "provenances": len(prov), "reemissions_ecartees": superseded, "exclusions_tracees": excluded,
            "rejets": sum(i.count for i in build.issues if i.table == entity),
        })
        key = ENTITY_KEY[entity]
        _inv(build, f"{entity} : provenances + exclusions tracées = lignes Bronze",
             bronze_counts[BRONZE_OF[entity]], len(prov) + excluded)
        _inv(build, f"{entity} : entités + réémissions écartées + exclusions = lignes Bronze",
             bronze_counts[BRONZE_OF[entity]], len(entities) + superseded + excluded)
        _inv(build, f"{entity} : chaque entité a une provenance",
             set(e[key] for e in entities), set(p[key] for p in prov))
        _inv(build, f"{entity} : provenances issues du lot source", True,
             all(p["batch_id"] == batch for p in prov))
        _inv(build, f"{entity} : clé primaire unique", len(entities), len({e[key] for e in entities}))

    tel_prov = build.rows("telemetry_provenance")
    retained = Counter(p["telemetry_id"] for p in tel_prov if p["is_retained"])
    _inv(build, "telemetry : une émission retenue par observation",
         len(build.rows("telemetry")), sum(1 for n in retained.values() if n == 1))
    _inv(build, "telemetry : émission retenue = source_record_index maximal", True,
         _retained_is_last(tel_prov))
    _inv(build, "telemetry : unicité (machine_code, observed_at_utc)", len(build.rows("telemetry")),
         len({(e["machine_code"], e["observed_at_utc"]) for e in build.rows("telemetry")}))
    _inv(build, "aucune colonne personnelle dans les tables Silver", set(),
         {c for rows in build.tables.values() for r in rows[:1] for c in r} & EXCLUDED_PERSONAL_COLUMNS)

    if expected_volumes:
        actual = volumes(build)
        for name, expected in expected_volumes.items():
            _inv(build, f"volume attendu (rules.yml) : {name}", expected, actual.get(name))


def _retained_is_last(prov: list[dict]) -> bool:
    by_id: dict[int, list[dict]] = defaultdict(list)
    for p in prov:
        by_id[p["telemetry_id"]].append(p)
    return all(max(ps, key=lambda p: p["source_record_index"])["is_retained"] for ps in by_id.values())


def volumes(build: SilverBuild) -> dict[str, int]:
    """Volumes Silver prévisionnels (même nomenclature que rules.yml)."""
    sizes = build.dedup.group_sizes
    return {
        "telemetry_lignes_bronze": build.dedup.bronze_rows,
        "telemetry_observations_silver": len(build.rows("telemetry")),
        "telemetry_groupes_multiples": build.dedup.multiple_groups,
        "telemetry_groupes_doubles": sizes.get(2, 0),
        "telemetry_groupes_triples": sizes.get(3, 0),
        "telemetry_reemissions_ecartees": build.dedup.superseded,
        "telemetry_provenances": len(build.rows("telemetry_provenance")),
        "machines": len(build.rows("machine")),
        "incidents": len(build.rows("incident")),
        "maintenances": len(build.rows("maintenance")),
        "maintenances_corrigees": len(build.rows("maintenance_machine_correction")),
    }


# ---------------------------------------------------------------------------
# Orchestration en mémoire
# ---------------------------------------------------------------------------
def transform(bronze_rows: dict[str, list[dict]], batch_id: str, ruleset: RuleSet,
              expected_volumes: dict[str, int] | None = None) -> SilverBuild:
    """Construit Silver EN MÉMOIRE à partir des lignes Bronze d'un lot (aucune écriture)."""
    build = SilverBuild(batch_id=batch_id, rules_version=ruleset.version, rules_sha256=ruleset.sha256)
    rgpd = ruleset.require("SIL-RGPD-01")
    leaked = {c for rows in bronze_rows.values() for r in rows[:1] for c in r} & set(
        rgpd.parametres["colonnes_exclues"])
    if leaked:
        raise ValueError("colonnes personnelles transmises au moteur : refus")
    conv = Converter(ruleset)
    build_machines(build, bronze_rows["machine"], conv, ruleset)
    build_telemetry(build, bronze_rows["telemetry"], conv, ruleset)
    build_incidents(build, bronze_rows["releves_incidents"], conv, ruleset)
    build_maintenances(build, bronze_rows["maintenance"], conv, ruleset)
    exclude_untyped_incidents(build, ruleset)
    check_references(build, ruleset)
    # SIL-MISS-01 / SIL-MISS-02 : absences reconnues -> NULL (comptées), zéros conservés
    miss = ruleset.require("SIL-MISS-01")
    ruleset.require("SIL-MISS-02")
    for (column, token), n in sorted(conv.missing_counter.items()):
        table, col = column.split(".", 1)
        build.journal.record(miss, table, f"absence reconnue -> NULL ({col}, jeton {token})", n)
    reconcile(build, {t: len(r) for t, r in bronze_rows.items()}, ruleset, expected_volumes)
    return build


def build_summary(build: SilverBuild) -> dict:
    """Résumé sérialisable (JSON) d'une construction en mémoire."""
    return {
        "lot_bronze": build.batch_id,
        "regles": {"version": build.rules_version, "sha256": build.rules_sha256},
        "construction_valide": build.ok,
        "volumes": volumes(build),
        "rapprochement": build.reconciliation,
        "invariants": [{**i, "attendu": _jsonable(i["attendu"]), "obtenu": _jsonable(i["obtenu"])}
                       for i in build.invariants],
        "anomalies_bloquantes": [asdict(i) for i in build.issues],
        "exclusions": build.exclusions,
        "journal": build.journal.to_list(),
    }


def _jsonable(v: Any) -> Any:
    if isinstance(v, set):
        return len(v) if len(v) > 20 else sorted(map(str, v))
    return v
