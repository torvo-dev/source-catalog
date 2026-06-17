"""Source Catalog — surface a repo's workflow_dispatch workflows and trigger them.

Single-file Flask app. See PROJECT.md for the design and its deliberate ceilings.
"""

from __future__ import annotations

import hmac
import os
import secrets
import threading
import time
from pathlib import Path

import httpx
import jwt
import yaml
from flask import (
    Flask,
    abort,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

GITHUB_API = "https://api.github.com"
CACHE_TTL = 30  # seconds; state lives in GitHub, this just smooths bursts
RUNS_PER_WORKFLOW = 10
MAX_INPUTS = 10  # GitHub's hard limit on workflow_dispatch inputs


# --- config (fail loudly at startup) ---------------------------------------

def _require(name: str) -> str:
    val = os.environ.get(name)
    if not val:
        raise RuntimeError(
            f"Missing required environment variable: {name}. "
            "See README.md for the full list."
        )
    return val


class Config:
    def __init__(self) -> None:
        self.repo = _require("GITHUB_REPO")  # "owner/name"
        if "/" not in self.repo:
            raise RuntimeError('GITHUB_REPO must be "owner/name".')
        self.app_id = _require("GITHUB_APP_ID")
        self.installation_id = _require("GITHUB_INSTALLATION_ID")
        self.secret_key = _require("SECRET_KEY")
        # Private key is the App's PEM, read from a file path (it's multi-line).
        key_path = _require("GITHUB_PRIVATE_KEY_FILE")
        try:
            self.private_key = Path(key_path).read_text()
        except OSError as exc:
            raise RuntimeError(
                f"GITHUB_PRIVATE_KEY_FILE: cannot read {key_path!r} ({exc})."
            ) from exc


# --- GitHub App auth: token minted, cached, refreshed under one lock --------
# ponytail: global lock + per-process token cache. Fine for a single internal
# instance; move to a shared store only if we run many workers and minting cost
# matters (it won't — well under GitHub's 5000/hr installation floor).

class TokenCache:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self._lock = threading.Lock()
        self._token: str | None = None
        self._expires_at = 0.0

    def _mint(self) -> tuple[str, float]:
        now = int(time.time())
        app_jwt = jwt.encode(
            {"iat": now - 60, "exp": now + 540, "iss": self.cfg.app_id},
            self.cfg.private_key,
            algorithm="RS256",
        )
        resp = httpx.post(
            f"{GITHUB_API}/app/installations/"
            f"{self.cfg.installation_id}/access_tokens",
            headers={
                "Authorization": f"Bearer {app_jwt}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            timeout=10,
        )
        resp.raise_for_status()
        data = resp.json()
        # Tokens last ~1h; refresh 5 min early.
        return data["token"], time.time() + 3300

    def get(self) -> str:
        with self._lock:
            if self._token is None or time.time() >= self._expires_at:
                self._token, self._expires_at = self._mint()
            return self._token


# --- short-TTL response cache (lock-guarded, per-process) -------------------

class TTLCache:
    def __init__(self, ttl: float) -> None:
        self.ttl = ttl
        self._lock = threading.Lock()
        self._store: dict[str, tuple[float, object]] = {}

    def get(self, key: str):
        with self._lock:
            hit = self._store.get(key)
            if hit and time.time() - hit[0] < self.ttl:
                return hit[1]
            return None

    def set(self, key: str, value) -> None:
        with self._lock:
            self._store[key] = (time.time(), value)

    def bust(self, key: str) -> None:
        with self._lock:
            self._store.pop(key, None)


# --- GitHub error -> readable message ---------------------------------------

class GitHubError(Exception):
    def __init__(self, message: str, status: int = 502) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


def _explain(resp: httpx.Response) -> GitHubError:
    code = resp.status_code
    if code == 404:
        return GitHubError("Not found — check the repo or workflow exists.", 404)
    if code in (401, 403):
        if resp.headers.get("X-RateLimit-Remaining") == "0":
            return GitHubError("GitHub API rate limit hit. Try again shortly.", 429)
        return GitHubError(
            "GitHub denied the request — the App may be missing a permission "
            "(needs Actions read & write).",
            403,
        )
    return GitHubError(f"GitHub returned an unexpected error ({code}).", 502)


# --- input mapper: the one tested piece (pure function) ---------------------

_TYPE_TO_CONTROL = {
    "string": "text",
    "number": "number",
    "boolean": "checkbox",
    "choice": "select",
    "environment": "text",  # ponytail: text for MVP; real env picker is a next step
}


def map_inputs(yaml_text: str) -> list[dict]:
    """Parse on.workflow_dispatch.inputs from a workflow file into form fields.

    Pure: no I/O. Returns a list of {name, control, type, required, default,
    description, options} dicts in declaration order. A missing/unknown type
    falls back to a plain text field.
    """
    doc = yaml.safe_load(yaml_text) or {}
    # `on` is truthy-keyed; YAML may parse the bare word `on` as True.
    trigger = doc.get("on") or doc.get(True) or {}
    if not isinstance(trigger, dict):
        return []
    dispatch = trigger.get("workflow_dispatch") or {}
    if not isinstance(dispatch, dict):
        return []
    raw_inputs = dispatch.get("inputs") or {}

    fields: list[dict] = []
    for name, spec in raw_inputs.items():
        spec = spec or {}
        gh_type = spec.get("type", "string")
        control = _TYPE_TO_CONTROL.get(gh_type, "text")
        fields.append(
            {
                "name": name,
                "type": gh_type,
                "control": control,
                "required": bool(spec.get("required", False)),
                "default": spec.get("default"),
                "description": spec.get("description", ""),
                "options": list(spec.get("options", []))
                if gh_type == "choice"
                else [],
            }
        )
    return fields


# --- app --------------------------------------------------------------------

def create_app() -> Flask:
    cfg = Config()
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=cfg.secret_key,
        SESSION_COOKIE_SAMESITE="Lax",
        # Secure by default; set INSECURE_COOKIES=1 only for local HTTP dev.
        SESSION_COOKIE_SECURE=os.environ.get("INSECURE_COOKIES") != "1",
        SESSION_COOKIE_HTTPONLY=True,
    )

    tokens = TokenCache(cfg)
    cache = TTLCache(CACHE_TTL)
    owner, repo = cfg.repo.split("/", 1)
    default_branch_box: dict[str, str] = {}
    branch_lock = threading.Lock()

    def gh(method: str, path: str, **kwargs) -> httpx.Response:
        headers = kwargs.pop("headers", {})
        headers.update(
            {
                "Authorization": f"token {tokens.get()}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            }
        )
        try:
            resp = httpx.request(
                method, f"{GITHUB_API}{path}", headers=headers, timeout=15, **kwargs
            )
        except httpx.RequestError as exc:
            raise GitHubError(f"Could not reach GitHub: {exc}", 502) from exc
        if resp.status_code >= 400:
            raise _explain(resp)
        return resp

    def default_branch() -> str:
        with branch_lock:
            if "v" not in default_branch_box:
                resp = gh("GET", f"/repos/{owner}/{repo}")
                default_branch_box["v"] = resp.json()["default_branch"]
            return default_branch_box["v"]

    def list_workflows() -> list[dict]:
        cached = cache.get("workflows")
        if cached is not None:
            return cached
        items: list[dict] = []
        page = 1
        while True:
            resp = gh(
                "GET",
                f"/repos/{owner}/{repo}/actions/workflows",
                params={"per_page": 100, "page": page},
            )
            data = resp.json()
            items.extend(data.get("workflows", []))
            if len(items) >= data.get("total_count", 0) or not data.get("workflows"):
                break
            page += 1
        cache.set("workflows", items)
        return items

    def get_workflow(workflow_id: str) -> dict:
        for wf in list_workflows():
            if str(wf["id"]) == str(workflow_id):
                return wf
        raise GitHubError("Workflow not found in this repo.", 404)

    def workflow_inputs(wf: dict) -> list[dict]:
        # Fetched only on the detail/trigger page, never on the list.
        key = f"inputs:{wf['id']}"
        cached = cache.get(key)
        if cached is not None:
            return cached
        resp = gh(
            "GET",
            f"/repos/{owner}/{repo}/contents/{wf['path']}",
            params={"ref": default_branch()},
            headers={"Accept": "application/vnd.github.raw+json"},
        )
        fields = map_inputs(resp.text)
        cache.set(key, fields)
        return fields

    def runs_cache_key(workflow_id) -> str:
        return f"runs:{workflow_id}"

    def workflow_runs(workflow_id) -> list[dict]:
        key = runs_cache_key(workflow_id)
        cached = cache.get(key)
        if cached is not None:
            return cached
        resp = gh(
            "GET",
            f"/repos/{owner}/{repo}/actions/workflows/{workflow_id}/runs",
            params={"event": "workflow_dispatch", "per_page": RUNS_PER_WORKFLOW},
        )
        runs = resp.json().get("workflow_runs", [])
        cache.set(key, runs)
        return runs

    # --- CSRF (per-session token, constant-time compare) ---

    def csrf_token() -> str:
        if "_csrf" not in session:
            session["_csrf"] = secrets.token_urlsafe(32)
        return session["_csrf"]

    def check_csrf() -> None:
        sent = request.form.get("_csrf", "")
        good = session.get("_csrf", "")
        if not good or not hmac.compare_digest(sent, good):
            abort(400, "CSRF token missing or invalid.")

    app.jinja_env.globals["csrf_token"] = csrf_token

    # --- error handling ---

    @app.errorhandler(GitHubError)
    def _handle_github_error(err: GitHubError):
        return render_template("error.html", message=err.message), err.status

    @app.errorhandler(400)
    def _handle_400(err):
        msg = getattr(err, "description", "Bad request.")
        return render_template("error.html", message=msg), 400

    # --- routes ---

    @app.get("/")
    def index():
        workflows = []
        for wf in list_workflows():
            workflows.append(
                {
                    "id": wf["id"],
                    "name": wf["name"],
                    "state": wf["state"],
                    "disabled": wf["state"] != "active",
                    "runs": workflow_runs(wf["id"]),
                }
            )
        return render_template("list.html", repo=cfg.repo, workflows=workflows)

    @app.get("/workflows/<workflow_id>")
    def detail(workflow_id):
        wf = get_workflow(workflow_id)
        disabled = wf["state"] != "active"
        fields = [] if disabled else workflow_inputs(wf)
        return render_template(
            "detail.html",
            wf=wf,
            disabled=disabled,
            fields=fields,
            branch=default_branch(),
        )

    @app.post("/workflows/<workflow_id>/confirm")
    def confirm(workflow_id):
        check_csrf()
        wf = get_workflow(workflow_id)
        if wf["state"] != "active":
            raise GitHubError("This workflow is disabled and cannot be run.", 409)
        fields = workflow_inputs(wf)
        resolved = _collect_inputs(fields, request.form)
        return render_template("confirm.html", wf=wf, fields=fields, resolved=resolved)

    @app.post("/workflows/<workflow_id>/dispatch")
    def dispatch(workflow_id):
        check_csrf()
        wf = get_workflow(workflow_id)
        if wf["state"] != "active":
            raise GitHubError("This workflow is disabled and cannot be run.", 409)
        fields = workflow_inputs(wf)
        resolved = _collect_inputs(fields, request.form)
        gh(
            "POST",
            f"/repos/{owner}/{repo}/actions/workflows/{workflow_id}/dispatches",
            json={"ref": default_branch(), "inputs": resolved},
        )
        cache.bust(runs_cache_key(workflow_id))  # so the new run shows immediately
        return redirect(url_for("runs", workflow_id=workflow_id))

    @app.get("/workflows/<workflow_id>/runs")
    def runs(workflow_id):
        wf = get_workflow(workflow_id)
        return render_template(
            "runs.html", wf=wf, runs=workflow_runs(workflow_id)
        )

    return app


def _collect_inputs(fields: list[dict], form) -> dict[str, str]:
    """Read submitted values, validate, and serialize to JSON strings.

    GitHub accepts at most MAX_INPUTS inputs and wants every value as a string.
    """
    if len(fields) > MAX_INPUTS:
        raise GitHubError(
            f"Workflow declares more than {MAX_INPUTS} inputs, "
            "which GitHub cannot dispatch.",
            422,
        )
    resolved: dict[str, str] = {}
    for f in fields:
        name = f["name"]
        if f["control"] == "checkbox":
            value = "true" if form.get(name) else "false"
        else:
            raw = form.get(name)
            if raw is None or raw == "":
                if f["required"]:
                    raise GitHubError(f"Input '{name}' is required.", 422)
                if f["default"] is None:
                    continue
                raw = str(f["default"])
            value = str(raw)
            if f["type"] == "choice" and value not in [str(o) for o in f["options"]]:
                raise GitHubError(
                    f"Input '{name}' must be one of: {', '.join(map(str, f['options']))}.",
                    422,
                )
        resolved[name] = value
    return resolved


if __name__ == "__main__":
    create_app().run(debug=False)
