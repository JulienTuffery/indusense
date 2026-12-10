import os
from logging.config import fileConfig

from sqlalchemy import create_engine, pool

from alembic import context

# Base commune et tous les modèles (l'import enregistre les tables dans Base.metadata)
from bronze.models import (  # noqa: F401
    SCHEMA,
    Base,
    IngestionBatch,
    Machine,
    Maintenance,
    RelevesIncidents,
    Telemetry,
)

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

# Tables attendues du schéma bronze : seules celles-ci sont comparées.
EXPECTED_TABLES = {table.name for table in Base.metadata.sorted_tables}


def get_database_url() -> str:
    """Lit DATABASE_URL dans l'environnement (jamais affichée)."""
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError(
            "DATABASE_URL absente de l'environnement. "
            "Lancer Alembic avec : uv run --env-file .env alembic <commande>"
        )
    return url


def include_name(name, type_, parent_names):
    """Limite la réflexion au schéma bronze et à ses tables attendues."""
    if type_ == "schema":
        return name == SCHEMA
    if type_ == "table":
        return parent_names.get("schema_name") == SCHEMA and name in EXPECTED_TABLES
    return True


def include_object(obj, name, type_, reflected, compare_to):
    """Ne compare que les tables attendues du schéma bronze (et leurs objets)."""
    if type_ == "table":
        return obj.schema == SCHEMA and name in EXPECTED_TABLES
    return True


def configure_options() -> dict:
    return {
        "target_metadata": target_metadata,
        "include_schemas": True,
        "include_name": include_name,
        "include_object": include_object,
    }


def run_migrations_offline() -> None:
    """Mode hors ligne : génère le SQL sans se connecter."""
    context.configure(
        url=get_database_url(),
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        **configure_options(),
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Mode en ligne : se connecte à PostgreSQL."""
    connectable = create_engine(get_database_url(), poolclass=pool.NullPool)
    with connectable.connect() as connection:
        context.configure(connection=connection, **configure_options())
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
