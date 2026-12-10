# Makefile InduSense : Windows + PowerShell, uv, Docker Compose (.docker/docker-compose.yml)
# Usage : make <cible>   (ex. make bronze-check, make report BATCH=<batch_id>, make migration m="message")

SHELL := powershell.exe
.SHELLFLAGS := -NoProfile -Command

COMPOSE := docker compose -f .docker/docker-compose.yml
UV_ENV  := uv run --env-file .env

.DEFAULT_GOAL := help
.PHONY: help install db-up db-down db-status migration migrate bronze bronze-check report notebook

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
