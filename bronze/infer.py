"""Inférence des types, checksum et complétude pour la couche bronze.

Fonctions pures : aucune valeur source n'est modifiée ni convertie. Les valeurs
sont seulement *testées* (expressions régulières, fromisoformat) pour mesurer
leur compatibilité avec le type proposé.

Démarche, pour chaque colonne :
1. Écarter les valeurs vides (None et "").
2. Tirer un échantillon déterministe (graine fixe) des valeurs non vides.
3. Proposer une paire (orthogonal, sémantique) :
   - d'abord par une règle sur le NOM de la colonne (connaissance métier) ;
   - sinon, ou pour préciser int/float, à partir des VALEURS de l'échantillon.
4. Vérifier la compatibilité sur TOUTES les valeurs non vides.
5. Si des valeurs sont incompatibles : contradiction non résolue
   -> text / UNKNOWN + validation humaine requise.
"""
import hashlib
import json
import random
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import ROUND_HALF_EVEN, Decimal

RULES_VERSION = "infer-rules-v2"   # v2 : operator_name -> IDENTIFIER
CHECKSUM_VERSION = "json-values-v1"

SAMPLE_SIZE = 1000      # taille maximale de l'échantillon
SAMPLE_SEED = 42        # graine fixe : même échantillon à chaque exécution
MAX_CATEGORIES = 20     # au-delà, une colonne n'est plus considérée comme catégorielle

ORTHOGONAL_TYPES = ("int", "float", "bool", "text")
SEMANTIC_TYPES = ("IDENTIFIER", "NUMBER", "DATETIME", "CATEGORIAL", "FREE_TEXT", "UNKNOWN")

# ---------------------------------------------------------------------------
# Règles sur les noms de colonnes (connaissance métier explicite)
# ---------------------------------------------------------------------------
IDENTIFIER_COLUMNS = {
    "machine_id", "machine_code", "incident_id",
    "maintenance_id", "related_incident_id", "operator_badge",
    # operator_name (v2) : le nom désigne une personne précise, comme operator_badge.
    # C'est un identifiant direct de personne (donnée personnelle), pas une catégorie
    # métier : il ne se prête ni à l'agrégation ni à l'analyse, et reste masqué à l'affichage.
    "operator_name",
}
DATETIME_COLUMNS = {"timestamp", "date", "time", "commissioning_date", "maintenance_at"}
NUMBER_COLUMNS = {   # mesures et capacités
    "temperature_c", "pressure_bar", "voltage_mean_v", "rotation_mean_rpm",
    "pieces_produced", "max_daily_capacity", "max_hourly_capacity_pieces", "duration_hours",
}
FREE_TEXT_COLUMNS = {"comment", "description"}
# Catégories métier, avec leur justification
CATEGORY_COLUMNS = {
    "severity": "échelle ordinale de gravité (niveaux codés)",
    "shift": "équipe de travail (liste fermée de postes)",
    "model": "modèle de machine (référentiel produit)",
    "production_line": "ligne de production (référentiel usine)",
    "location": "atelier (référentiel usine)",
    "criticality": "niveau de criticité (liste fermée)",
    "maintenance_type": "nature de la maintenance (proactive / réactive)",
    "action_type": "type d'action de maintenance (liste fermée)",
    "component": "composant intervenu (nomenclature)",
}
INDICATOR_PREFIX = "type_"   # indicateurs binaires 0/1 des incidents

# ---------------------------------------------------------------------------
# Tests de compatibilité (aucune conversion conservée)
# ---------------------------------------------------------------------------
INT_RE = re.compile(r"[+-]?\d+")
FLOAT_RE = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?")
BOOL_VALUES = {"0", "1"}          # codage binaire attendu pour les indicateurs
BOOL_WORDS = {"true", "false"}    # booléens écrits en toutes lettres
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
TIME_RE = re.compile(r"\d{2}:\d{2}(:\d{2})?")
DATETIME_RE = re.compile(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?([+-]\d{2}(:?\d{2})?|Z)?")


def is_int(v: str) -> bool:
    return INT_RE.fullmatch(v) is not None


def is_float(v: str) -> bool:
    return FLOAT_RE.fullmatch(v) is not None


def is_bool(v: str) -> bool:
    return v in BOOL_VALUES or v.lower() in BOOL_WORDS


def is_datetime(v: str) -> bool:
    """Date, heure ou horodatage ISO valide (format ET calendrier)."""
    try:
        if DATE_RE.fullmatch(v):
            date.fromisoformat(v)
        elif TIME_RE.fullmatch(v):
            time.fromisoformat(v)
        elif DATETIME_RE.fullmatch(v):
            datetime.fromisoformat(v)
        else:
            return False
        return True
    except ValueError:
        return False


def is_identifier(v: str) -> bool:
    """Identifiant : pas d'espace en début/fin ni de saut de ligne.

    Les espaces internes sont admis (ex. un nom d'opérateur « Prénom Nom »).
    """
    return v.strip() == v and "\n" not in v and "\r" not in v


ORTHOGONAL_CHECKS = {
    "int": is_int,
    "float": is_float,
    "bool": is_bool,
    "text": lambda v: True,
}


def is_compatible(value: str, orthogonal: str, semantic: str) -> bool:
    """Une valeur non vide est compatible si elle respecte les deux types."""
    if not ORTHOGONAL_CHECKS[orthogonal](value):
        return False
    if semantic == "DATETIME":
        return is_datetime(value)
    if semantic == "IDENTIFIER":
        return is_identifier(value)
    return True


# ---------------------------------------------------------------------------
# Inférence
# ---------------------------------------------------------------------------
@dataclass
class ColumnType:
    """Résultat documenté de l'inférence pour une colonne source."""

    source: str
    column: str
    orthogonal: str
    semantic: str
    rule: str                          # règle appliquée (explicable)
    total: int                         # nombre de valeurs (vides comprises)
    non_empty: int                     # valeurs ni None ni ""
    sample_size: int
    compatible: int                    # valeurs non vides compatibles
    distinct: int
    notes: list[str] = field(default_factory=list)
    contradictions: list[str] = field(default_factory=list)
    needs_review: bool = False
    rules_version: str = RULES_VERSION

    @property
    def ratio(self) -> float:
        """Proportion compatible parmi les valeurs non vides (1.0 si aucune)."""
        return self.compatible / self.non_empty if self.non_empty else 1.0


def is_empty(value: str | None) -> bool:
    return value is None or value == ""


def take_sample(values: list[str], size: int = SAMPLE_SIZE, seed: int = SAMPLE_SEED) -> list[str]:
    """Échantillon aléatoire déterministe (toutes les valeurs si peu nombreuses)."""
    if len(values) <= size:
        return list(values)
    return random.Random(seed).sample(values, size)


def guess_orthogonal(sample: list[str]) -> str:
    """Type orthogonal le plus strict compatible avec tout l'échantillon.

    0/1 n'est PAS considéré comme bool ici (ce serait aussi un int) :
    le bool 0/1 n'est retenu que par la règle des indicateurs type_*.
    """
    if not sample:
        return "text"
    if all(is_int(v) for v in sample):
        return "int"
    if all(is_float(v) for v in sample):
        return "float"
    if all(v.lower() in BOOL_WORDS for v in sample):
        return "bool"
    return "text"


def propose(column: str, sample: list[str], distinct: int, non_empty: int) -> tuple[str, str, str]:
    """Propose (orthogonal, sémantique, règle) à partir du nom puis de l'échantillon."""
    guessed = guess_orthogonal(sample)

    if column in IDENTIFIER_COLUMNS:
        return "text", "IDENTIFIER", "nom: identifiant (toujours text, même si numérique)"
    if column in DATETIME_COLUMNS:
        return "text", "DATETIME", "nom: donnée temporelle (format ISO vérifié)"
    if column.startswith(INDICATOR_PREFIX):
        return "bool", "CATEGORIAL", "nom: indicateur binaire type_* (valeurs 0/1 vérifiées)"
    if column in FREE_TEXT_COLUMNS:
        return "text", "FREE_TEXT", "nom: texte libre"
    if column in NUMBER_COLUMNS:
        orthogonal = guessed if guessed in ("int", "float") else "float"
        return orthogonal, "NUMBER", f"nom: mesure/capacité ; échantillon -> {guessed}"
    if column in CATEGORY_COLUMNS:
        return guessed, "CATEGORIAL", f"nom: catégorie métier — {CATEGORY_COLUMNS[column]}"

    # Aucune règle de nom : inférence sur les valeurs uniquement
    if guessed in ("int", "float"):
        return guessed, "NUMBER", f"valeurs: échantillon -> {guessed}"
    if guessed == "bool":
        return "bool", "CATEGORIAL", "valeurs: booléens true/false"
    if sample and all(is_datetime(v) for v in sample):
        return "text", "DATETIME", "valeurs: format ISO date/heure"
    if distinct <= MAX_CATEGORIES and distinct <= non_empty / 2:
        return "text", "CATEGORIAL", f"valeurs: faible cardinalité ({distinct} modalités)"
    return "text", "FREE_TEXT", "valeurs: texte sans structure reconnue"


def infer_column(source: str, column: str, values: list[str | None],
                 masked: bool = False) -> ColumnType:
    """Infère une seule paire de types pour une colonne, puis la vérifie entièrement."""
    filled = [v for v in values if not is_empty(v)]
    counts = Counter(filled)
    sample = take_sample(filled)
    orthogonal, semantic, rule = propose(column, sample, len(counts), len(filled))

    # Vérification sur toutes les valeurs non vides (par valeur distincte : plus rapide)
    bad = {v: n for v, n in counts.items() if not is_compatible(v, orthogonal, semantic)}
    compatible = len(filled) - sum(bad.values())

    result = ColumnType(source, column, orthogonal, semantic, rule,
                        total=len(values), non_empty=len(filled), sample_size=len(sample),
                        compatible=compatible, distinct=len(counts))

    # Observations utiles (pas des contradictions)
    guessed = guess_orthogonal(sample)
    if rule.startswith("valeurs:"):
        result.notes.append("ambiguïté : aucune règle de nom, typage déduit des valeurs seules")
    if semantic == "IDENTIFIER" and guessed in ("int", "float"):
        result.notes.append(f"valeurs {guessed} conservées en text (identifiant)")
    if semantic == "CATEGORIAL" and not masked:
        result.notes.append(f"{len(counts)} modalités : " + ", ".join(sorted(counts)[:10]))
    if len(filled) < len(values):
        result.notes.append(f"{len(values) - len(filled)} valeur(s) vide(s)")

    # Contradictions
    if bad:
        examples = ["***" if masked else repr(v) for v in list(bad)[:3]]
        result.contradictions.append(
            f"{sum(bad.values())} valeur(s) incompatible(s) avec {orthogonal}/{semantic}, ex. {examples}")
    if semantic == "CATEGORIAL" and len(counts) > MAX_CATEGORIES:
        result.contradictions.append(f"{len(counts)} modalités > {MAX_CATEGORIES} : catégorie douteuse")
    if column.startswith(INDICATOR_PREFIX) and not set(counts) <= BOOL_VALUES:
        result.contradictions.append("indicateur type_* contenant d'autres valeurs que 0/1")

    # Incohérence non résolue -> repli prudent + validation humaine
    if result.contradictions:
        result.notes.append(f"proposition initiale : {orthogonal}/{semantic}")
        result.orthogonal, result.semantic = "text", "UNKNOWN"
        result.needs_review = True
    return result


def infer_source(source: str, columns: list[str], rows: list[dict],
                 masked_columns: set[str] = frozenset()) -> list[ColumnType]:
    """Infère les types de toutes les colonnes d'une structure, dans l'ordre d'origine."""
    return [infer_column(source, c, [r.get(c) for r in rows], masked=c in masked_columns)
            for c in columns]


# ---------------------------------------------------------------------------
# Checksum et complétude
# ---------------------------------------------------------------------------
def checksum_row(values: list[str | None]) -> str:
    """SHA-256 (hex, 64 caractères) du JSON ordonné des seules valeurs source.

    Version json-values-v1. JSON distingue None (null), "", "0", "001", "1" et "NULL".
    """
    payload = json.dumps(values, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def completeness(values: list[str | None]) -> Decimal:
    """Part des valeurs ni None ni "" sur le nombre total de champs source.

    Arrondi à 5 décimales (ROUND_HALF_EVEN) pour correspondre à NUMERIC(6,5).
    """
    if not values:
        raise ValueError("aucun champ source")
    filled = sum(not is_empty(v) for v in values)
    return (Decimal(filled) / Decimal(len(values))).quantize(Decimal("0.00001"), ROUND_HALF_EVEN)
