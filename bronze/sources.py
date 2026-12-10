"""Lecture des sources InduSense (code partagé par le notebook et l'ingestion).

Lecture seule : aucun fichier n'est modifié, le SQL source n'est jamais exécuté,
aucune valeur n'est convertie (tout reste en texte, sauf NULL SQL -> None).
"""
import csv
import hashlib
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

import sqlglot
from sqlglot import exp

DATA_DIR = Path("datas")
CSV_FILES = {
    "telemetry": DATA_DIR / "telemetry.csv",
    "releves_incidents": DATA_DIR / "releves_incidents.csv",
}
SQL_FILE = DATA_DIR / "machine.sql"
SQL_TABLES = ("machine", "maintenance")

# Données personnelles ou texte libre potentiellement sensible : jamais affichées ni journalisées
MASKED_COLUMNS = {"operator_name", "operator_badge", "comment"}
MASK = "***"


# ---------------------------------------------------------------------------
# Fichiers
# ---------------------------------------------------------------------------
def detect_encoding(path: Path) -> str:
    """Détecte l'encodage par essais successifs de décodage strict."""
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    try:
        raw.decode("ascii")
        return "ascii"                              # sous-ensemble strict d'UTF-8
    except UnicodeDecodeError:
        pass
    try:
        raw.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        return "cp1252"                             # repli courant sous Windows


def file_sha256(path: Path) -> str:
    """Empreinte SHA-256 du fichier, lue par blocs."""
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------
def detect_delimiter(path: Path, encoding: str) -> str:
    """Identifie le délimiteur à partir de la première ligne (en-tête)."""
    with path.open(encoding=encoding, newline="") as f:
        header = f.readline()
    return csv.Sniffer().sniff(header, delimiters=",;\t|").delimiter


def read_csv_header(path: Path, encoding: str, delimiter: str) -> list[str]:
    """En-tête brut, dans l'ordre d'origine (doublons conservés pour les détecter)."""
    with path.open(encoding=encoding, newline="") as f:
        return next(csv.reader(f, delimiter=delimiter), [])


def header_problems(header: list[str], expected: list[str]) -> list[str]:
    """Problèmes d'en-tête : doublons, colonnes manquantes, colonnes inattendues.

    Seuls des noms de colonnes sont renvoyés (aucune valeur).
    """
    problems = []
    duplicates = [c for c, n in Counter(header).items() if n > 1]
    if duplicates:
        problems.append(f"en-têtes dupliqués : {duplicates}")
    missing = [c for c in expected if c not in header]
    if missing:
        problems.append(f"colonnes manquantes : {missing}")
    unexpected = [c for c in header if c not in expected]
    if unexpected:
        problems.append(f"colonnes inattendues : {unexpected}")
    return problems


def iter_csv_rows(path: Path, encoding: str, delimiter: str) -> Iterator[tuple[int, dict]]:
    """Lit le CSV en flux : (rang 1-based, ligne brute). Valeurs jamais converties.

    Ligne trop longue  -> clé None (restkey) ; ligne trop courte -> valeurs None.
    """
    with path.open(encoding=encoding, newline="") as f:
        for rank, row in enumerate(csv.DictReader(f, delimiter=delimiter), start=1):
            yield rank, row


def has_wrong_width(row: dict) -> bool:
    """Vrai si la ligne CSV n'a pas autant de champs que l'en-tête."""
    return None in row or None in row.values()


def read_csv_raw(path: Path, encoding: str, delimiter: str) -> dict:
    """Lit tout le CSV en mémoire (usage notebook) : colonnes, lignes, lignes mal formées."""
    columns = read_csv_header(path, encoding, delimiter)
    rows, malformed = [], []
    for rank, row in iter_csv_rows(path, encoding, delimiter):
        rows.append(row)
        if has_wrong_width(row):
            malformed.append(rank + 1)               # n° de ligne physique (en-tête = 1)
    return {"columns": columns, "rows": rows, "malformed_lines": malformed}


# ---------------------------------------------------------------------------
# SQL (analyse statique avec SQLGlot, jamais d'exécution)
# ---------------------------------------------------------------------------
class Unsupported:
    """Marqueur pour une expression SQL que l'on ne sait pas lire sans l'exécuter."""

    def __init__(self, sql: str):
        self.sql = sql

    def __repr__(self):
        return f"<NON PRIS EN CHARGE: {self.sql}>"


def sql_value(node: exp.Expression):
    """Littéral SQL -> valeur Python SANS conversion de type.

    'texte' -> 'texte' ; 770 -> '770' ; NULL -> None ; -5 -> '-5' ; TRUE -> 'TRUE' ;
    autre expression -> Unsupported(...).
    """
    if isinstance(node, exp.Null):
        return None
    if isinstance(node, exp.Literal):
        return node.this
    if isinstance(node, exp.Boolean):
        return "TRUE" if node.this else "FALSE"
    if isinstance(node, exp.Neg) and isinstance(node.this, exp.Literal) and not node.this.is_string:
        return "-" + node.this.this
    return Unsupported(node.sql(dialect="postgres"))


def extract_inserts(sql_text: str, tables: tuple[str, ...]) -> tuple[dict, list]:
    """Extrait les lignes des INSERT ... VALUES des tables demandées.

    Retourne ({table: {"columns", "rows"}}, [(table, rang, colonne, sql non pris en charge)]).
    Une ligne de largeur incorrecte garde toutes ses valeurs sous les clés __extra__/__missing__.
    """
    data = {t: {"columns": [], "rows": []} for t in tables}
    unsupported = []
    for stmt in sqlglot.parse(sql_text, read="postgres"):
        if not isinstance(stmt, exp.Insert):
            continue                                 # CREATE, BEGIN, COMMIT... ignorés
        table = stmt.this.find(exp.Table).name
        if table not in data:
            continue
        columns = [c.name for c in stmt.this.expressions]
        data[table]["columns"] = columns
        source = stmt.expression
        if not isinstance(source, exp.Values):       # ex. INSERT ... SELECT
            unsupported.append((table, None, None, source.sql(dialect="postgres")))
            continue
        for tup in source.expressions:
            values = [sql_value(v) for v in tup.expressions]
            rank = len(data[table]["rows"]) + 1
            for col, val in zip(columns, values):
                if isinstance(val, Unsupported):
                    unsupported.append((table, rank, col, val.sql))
            row = dict(zip(columns, values))
            if len(values) != len(columns):
                unsupported.append((table, rank, None,
                                    f"{len(values)} valeurs pour {len(columns)} colonnes"))
                if len(values) > len(columns):
                    row["__extra__"] = values[len(columns):]
                else:
                    row["__missing__"] = columns[len(values):]
            data[table]["rows"].append(row)
    return data, unsupported


def read_sql_inserts(path: Path = SQL_FILE, tables: tuple[str, ...] = SQL_TABLES) -> tuple[dict, list]:
    """Lit le fichier SQL et en extrait les INSERT (sans exécution)."""
    return extract_inserts(path.read_text(encoding=detect_encoding(path)), tables)


# ---------------------------------------------------------------------------
# Affichage
# ---------------------------------------------------------------------------
def mask(row: dict) -> dict:
    """Masque les colonnes sensibles pour l'affichage uniquement."""
    return {k: (MASK if k in MASKED_COLUMNS else v) for k, v in row.items()}
