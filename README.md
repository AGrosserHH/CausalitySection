# Causality Section

This repository contains [aitiolin](https://aitiolin.io), an open-source causal inference prototype for private use and learning, together with earlier notebook experiments.

## Project Layout

- `aitiolin/` - full-stack app (Django REST API + Vue 3 frontend)
- `CausalModels/` - Jupyter notebooks and modeling experiments

## Start Here

- Quickest way to try it, with Docker installed: `cd aitiolin`, then `docker compose up --build`, then open `http://localhost:8080`
- Full setup, runbook, and feature reference: [`aitiolin/README.md`](aitiolin/README.md)
- Notebook-focused dependencies and experiments: `CausalModels/requirements.txt`

The app includes an AI copilot for graph drafting (the OpenAI API or a model on your own machine), identification analysis, robustness dashboard, and time-series mode. All features are documented in [`aitiolin/README.md`](aitiolin/README.md).

## Root Shortcuts

From repository root, these scripts proxy to the frontend workspace:

```bash
npm run dev
npm run lint
npm run test
npm run build
```

For backend tests from root:

```bash
cd aitiolin/causalproject
..\..\.venv\Scripts\python.exe manage.py test
```

For backend runtime from root:

```bash
cd aitiolin/causalproject
..\..\.venv\Scripts\python.exe manage.py migrate
..\..\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000
```

## Environment Setup

Copy `aitiolin/causalproject/.env.example` to `aitiolin/causalproject/.env` before starting the
backend. The example turns on `DJANGO_DEBUG` for local development; without it the backend starts
with debug off and refuses to run until a real `DJANGO_SECRET_KEY` is set.

The optional AI copilot needs an LLM endpoint in that file: either the OpenAI API

```
OPENAI_API_KEY=sk-proj-...
OPENAI_MODEL=<a model your account can use>
```

or a model server on your own machine, which needs no key:

```
OPENAI_BASE_URL=http://localhost:11434/v1
OPENAI_MODEL=<a model that server has loaded>
```

The `.env` file is git-ignored.
