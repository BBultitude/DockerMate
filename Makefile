.PHONY: help build run stop clean test dev

help:
	@echo "DockerMate Development Commands"
	@echo "================================"
	@echo "make build    - Build Docker image"
	@echo "make run      - Run DockerMate"
	@echo "make stop     - Stop DockerMate"
	@echo "make clean    - Remove containers and images"
	@echo "make test     - Run tests"
	@echo "make dev      - Run in development mode"

build:
	docker compose build

run:
	docker compose up -d
	@echo "DockerMate running at https://localhost:5000"

stop:
	docker compose down

clean:
	docker compose down -v
	docker rmi dockermate/dockermate:latest || true

test:
	python -m pytest tests/ -v --cov=backend

dev:
	python app.py

install-dev:
	pip install -r requirements-dev.txt

setup-dirs:
	mkdir -p data/ssl data/backups stacks exports