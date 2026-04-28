# Inventory Machines App

Application web pour remplacer un `overview.html` statique par une interface robuste avec PostgreSQL.

## Fonctionnalites

- liste des machines avec filtres multi-criteres
- ajout manuel d'une machine
- suppression d'une machine
- import initial depuis `overview.html.txt`
- API JSON simple en plus de l'interface web

## Stack

- FastAPI
- SQLAlchemy
- PostgreSQL
- Jinja2
- Docker Compose

## Demarrage rapide

1. Copier la configuration:

```bash
cp .env.example .env
```

2. Lancer PostgreSQL et l'application:

```bash
docker compose up --build
```

3. Ouvrir l'interface:

[http://localhost:8000](http://localhost:8000)

## Importer le fichier overview

Une fois les conteneurs lances:

```bash
docker compose exec web python scripts/import_overview.py /Users/souhayebskhiri/Downloads/overview.html.txt
```

Le script fait un `upsert` sur le nom de machine: une machine existante est mise a jour, une nouvelle est creee.

## Lancer en local sans Docker

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export DATABASE_URL=postgresql+psycopg://inventory:inventory@localhost:5432/inventory
uvicorn app.main:app --reload
```

## Endpoints utiles

- `GET /` interface web
- `POST /machines` ajout machine
- `POST /machines/{machine_id}/delete` suppression machine
- `GET /api/machines` liste JSON avec filtres
