import hashlib
import hmac
import json
import os
import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

app = FastAPI(title="Code Review Agent")

OLLAMA_BASE_URL = "http://localhost:11434"
OLLAMA_MODEL = "llama3.2"
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
WEBHOOK_SECRET = os.getenv("GITHUB_WEBHOOK_SECRET", "")

REVIEW_PROMPT = """\
You are an expert code reviewer. Review the following git diff and provide structured feedback.

Return a JSON object with exactly these keys:
- "summary": A 2-3 sentence overall assessment of the changes.
- "issues": A list of objects, each with:
    - "severity": "critical" | "warning" | "suggestion"
    - "file": filename (or "general" if not file-specific)
    - "line": line number as integer if identifiable, else null
    - "message": clear description of the issue
- "positives": A list of strings highlighting good practices observed.
- "verdict": "approve" | "request_changes" | "comment"

Return ONLY valid JSON. No markdown fences, no explanation.

Diff:
{diff}
"""


def verify_github_signature(body: bytes, sig_header: str) -> bool:
    if not WEBHOOK_SECRET:
        return True
    expected = "sha256=" + hmac.new(
        WEBHOOK_SECRET.encode(), body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, sig_header or "")


async def fetch_pr_diff(owner: str, repo: str, pr_number: int) -> str:
    url = f"https://api.github.com/repos/{owner}/{repo}/pulls/{pr_number}"
    headers = {
        "Accept": "application/vnd.github.v3.diff",
        "Authorization": f"Bearer {GITHUB_TOKEN}",
    }
    async with httpx.AsyncClient(timeout=30.0) as client:
        r = await client.get(url, headers=headers)
        if r.status_code == 404:
            raise HTTPException(404, f"PR #{pr_number} not found in {owner}/{repo}")
        r.raise_for_status()
    return r.text


async def post_pr_comment(owner: str, repo: str, pr_number: int, body: str) -> str:
    url = f"https://api.github.com/repos/{owner}/{repo}/issues/{pr_number}/comments"
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {GITHUB_TOKEN}",
    }
    async with httpx.AsyncClient(timeout=15.0) as client:
        r = await client.post(url, headers=headers, json={"body": body})
        r.raise_for_status()
    return r.json().get("html_url", "")


async def ollama_review(diff: str) -> dict:
    diff_trimmed = diff[:15000]
    prompt = REVIEW_PROMPT.format(diff=diff_trimmed)

    async with httpx.AsyncClient(timeout=120.0) as client:
        try:
            r = await client.post(
                f"{OLLAMA_BASE_URL}/api/generate",
                json={"model": OLLAMA_MODEL, "prompt": prompt, "stream": False},
            )
            r.raise_for_status()
        except httpx.ConnectError:
            raise HTTPException(503, "Cannot connect to Ollama")

    raw = r.json().get("response", "").strip()
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
        raw = raw.strip()

    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"raw_response": raw, "parse_error": "Model did not return valid JSON"}


def format_review_comment(review: dict) -> str:
    lines = ["## AI Code Review\n"]
    lines.append(f"**Summary:** {review.get('summary', 'N/A')}\n")
    lines.append(f"**Verdict:** `{review.get('verdict', 'comment')}`\n")

    issues = review.get("issues", [])
    if issues:
        lines.append("\n### Issues\n")
        for issue in issues:
            sev = issue.get("severity", "suggestion").upper()
            file_ = issue.get("file", "general")
            line_ = issue.get("line")
            loc = f"`{file_}`" + (f" line {line_}" if line_ else "")
            lines.append(f"- **[{sev}]** {loc} — {issue.get('message')}")

    positives = review.get("positives", [])
    if positives:
        lines.append("\n### Positives\n")
        for p in positives:
            lines.append(f"- {p}")

    lines.append("\n---")
    return "\n".join(lines)


class ManualReviewRequest(BaseModel):
    diff: str
    post_to_github: bool = False
    owner: str = ""
    repo: str = ""
    pr_number: int = 0


@app.post("/review")
async def review(req: ManualReviewRequest):
    if not req.diff.strip():
        raise HTTPException(400, "diff cannot be empty")

    result = await ollama_review(req.diff)

    comment_url = None
    if req.post_to_github and req.owner and req.repo and req.pr_number:
        if not GITHUB_TOKEN:
            raise HTTPException(400, "GITHUB_TOKEN env var not set")
        comment_body = format_review_comment(result)
        comment_url = await post_pr_comment(req.owner, req.repo, req.pr_number, comment_body)

    return {"review": result, "github_comment_url": comment_url}


@app.post("/review/pr")
async def review_pr(owner: str, repo: str, pr_number: int, post_comment: bool = False):
    if not GITHUB_TOKEN:
        raise HTTPException(400, "GITHUB_TOKEN env var not set")
    diff = await fetch_pr_diff(owner, repo, pr_number)
    result = await ollama_review(diff)

    comment_url = None
    if post_comment:
        comment_body = format_review_comment(result)
        comment_url = await post_pr_comment(owner, repo, pr_number, comment_body)

    return {"pr": f"{owner}/{repo}#{pr_number}", "review": result, "github_comment_url": comment_url}


@app.post("/webhook/github")
async def github_webhook(
    request: Request,
    x_github_event: str = Header(default=""),
    x_hub_signature_256: str = Header(default=""),
):
    body = await request.body()
    if not verify_github_signature(body, x_hub_signature_256):
        raise HTTPException(401, "Invalid webhook signature")

    if x_github_event != "pull_request":
        return {"status": "ignored", "event": x_github_event}

    payload = json.loads(body)
    action = payload.get("action", "")
    if action not in ("opened", "synchronize", "reopened"):
        return {"status": "ignored", "action": action}

    pr = payload["pull_request"]
    owner = payload["repository"]["owner"]["login"]
    repo = payload["repository"]["name"]
    pr_number = pr["number"]

    if not GITHUB_TOKEN:
        return {"status": "skipped", "reason": "GITHUB_TOKEN not configured"}

    diff = await fetch_pr_diff(owner, repo, pr_number)
    result = await ollama_review(diff)
    comment_body = format_review_comment(result)
    comment_url = await post_pr_comment(owner, repo, pr_number, comment_body)

    return {"status": "reviewed", "pr": f"{owner}/{repo}#{pr_number}", "comment_url": comment_url}


@app.get("/health")
async def health():
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            r = await client.get(f"{OLLAMA_BASE_URL}/api/tags")
            ollama_ok = r.status_code == 200
        except httpx.ConnectError:
            ollama_ok = False
    return {"status": "ok", "ollama": "reachable" if ollama_ok else "unreachable"}
