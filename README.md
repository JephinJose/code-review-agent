# Code Review Agent

![Swagger UI](screenshots/swagger.png)

An automated code review tool that analyzes git diffs using a local LLM. It can review diffs you paste directly, fetch and review GitHub pull requests, or run as a GitHub webhook listener that fires on every new PR.

Everything runs locally — your code never leaves the machine.

## What it does

Feed it a diff and it comes back with:
- An overall summary of the changes
- A list of issues categorized by severity (critical / warning / suggestion)
- Things the author did well
- A verdict: approve, request changes, or comment

Optionally it can post the review directly as a comment on the GitHub PR.

## Prerequisites

- Python 3.10+
- [Ollama](https://ollama.com) running locally with `llama3.2` pulled
- A GitHub personal access token (only needed for GitHub integration)

```bash
ollama pull llama3.2
ollama serve
```

## Setup

```bash
pip install -r requirements.txt
uvicorn main:app --reload
```

API docs available at `http://localhost:8000/docs`.

## Usage

### Review a diff manually

```bash
curl -X POST http://localhost:8000/review \
  -H "Content-Type: application/json" \
  -d '{
    "diff": "--- a/foo.py\n+++ b/foo.py\n@@ -1 +1 @@\n-x = 1\n+x = 2"
  }'
```

### Review a GitHub PR

```bash
export GITHUB_TOKEN=ghp_...

curl -X POST "http://localhost:8000/review/pr?owner=myorg&repo=myrepo&pr_number=42&post_comment=true"
```

### Webhook mode

Point your GitHub repository webhook at `POST /webhook/github` (requires a public URL — use ngrok or similar for local dev). Set `GITHUB_WEBHOOK_SECRET` to match whatever you configured in GitHub.

```bash
export GITHUB_TOKEN=ghp_...
export GITHUB_WEBHOOK_SECRET=mysecret
uvicorn main:app --host 0.0.0.0 --port 8000
```

## Endpoints

| Method | Path | Description |
|--------|------|-------------|
| `POST` | `/review` | Review a raw diff |
| `POST` | `/review/pr` | Fetch and review a GitHub PR |
| `POST` | `/webhook/github` | GitHub webhook receiver |
| `GET` | `/health` | Server and Ollama status |

## Environment variables

| Variable | Description |
|----------|-------------|
| `GITHUB_TOKEN` | Personal access token for GitHub API calls |
| `GITHUB_WEBHOOK_SECRET` | Webhook secret for verifying GitHub payloads |
