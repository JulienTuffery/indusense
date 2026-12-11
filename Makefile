# Makefile InduSense : Windows + PowerShell, uv, Docker Compose (.docker/docker-compose.yml)
# Usage : make <cible>   (ex. make bronze-check, make report BATCH=<batch_id>, make migration m="message")

SHELL := powershell.exe
.SHELLFLAGS := -NoProfile -Command

COMPOSE := docker compose -f .docker/docker-compose.yml
UV_ENV  := uv run --env-file .env

.DEFAULT_GOAL := help
.PHONY: help install db-up db-down db-status migration migrate bronze bronze-check report notebook \
	silver-check silver-build silver-profile silver-report test

help: ## Liste les cibles disponibles
	@Write-Host "Cibles InduSense :"
	@Write-Host "  install       Installe/synchronise l environnement (uv sync)"
	@Write-Host "  db-up         Demarre PostgreSQL (service db)"
	@Write-Host "  db-down       Arrete les conteneurs (volumes et donnees conserves)"
	@Write-Host "  db-status     Etat du service db"
	@Write-Host "  migration     Genere une migration Alembic : make migration m=\"message\""
	@Write-Host "  migrate       Applique les migrations (alembic upgrade head)"
	@Write-Host "  bronze        Ingestion Bronze REELLE (nouveau batch_id)"
	@Write-Host "  bronze-check  Verification des sources, aucune ecriture en base"
	@Write-Host "  report        Rapport du dernier lot SUCCEEDED (ou BATCH=<batch_id>)"
	@Write-Host "  notebook      Lance JupyterLab avec DATABASE_URL"
	@Write-Host "  test          Tests unitaires Bronze + Silver (sans base ; tests de lot si DATABASE_URL)"
	@Write-Host "  silver-check  Dry-run Silver : Bronze en lecture seule, AUCUNE ecriture en base"
	@Write-Host "  silver-profile Diagnostics Silver provisoires (JSON/CSV, artifacts/silver/provisoire)"
	@Write-Host "  silver-report Rapport Markdown + figures provisoires (artifacts/silver/provisoire)"
	@Write-Host "  silver-build  Construction Silver REELLE (etape 3-B) : make silver-build CONFIRM=oui"

install: ## uv sync
	uv sync

db-up: ## Demarre le service PostgreSQL
	$(COMPOSE) up -d db

db-down: ## Arrete les conteneurs SANS supprimer les volumes
	$(COMPOSE) down

db-status: ## Etat du service db
	$(COMPOSE) ps db

migration: ## Nouvelle migration (a relire avant application)
	$(UV_ENV) alembic revision --autogenerate -m "$(m)"

migrate: ## Applique les migrations
	$(UV_ENV) alembic upgrade head

bronze: ## Ingestion Bronze reelle
	$(UV_ENV) python -m bronze.ingest

bronze-check: ## Verification sans ecriture
	$(UV_ENV) python -m bronze.ingest --check

report: ## Rapport Markdown (dernier lot SUCCEEDED par defaut)
	$(UV_ENV) python -m bronze.report $(if $(BATCH),--batch-id $(BATCH),)

notebook: ## JupyterLab avec les variables de .env
	$(UV_ENV) jupyter lab

test: ## Tests unitaires (unittest)
	$(UV_ENV) python -m unittest discover -s tests -v

silver-check: ## Dry-run Silver sans ecriture en base (artefacts provisoires)
	$(UV_ENV) python -m silver.build --check

silver-profile: ## Diagnostics provisoires (absences, reemissions, atypies, capacites)
	$(UV_ENV) python -m silver.profile

silver-report: ## Rapport Markdown et figures provisoires
	$(UV_ENV) python -m silver.report

silver-build: ## Construction Silver reelle (etape 3-B, apres migration 0002) : CONFIRM=oui
ifeq ($(CONFIRM),oui)
	$(UV_ENV) python -m silver.build --apply
else
	@Write-Host "Refus : construction reelle reservee a l etape 3-B. Relancer avec CONFIRM=oui apres application de la migration 0002."
	@exit 1
endif
