# Source Catalog

A lean web frontend that surfaces a GitHub repo's manually-triggerable (`workflow_dispatch`) GitHub Actions workflows and lets a user run them — a self-service portal for "click to deploy / rotate / migrate" style operations.

## Goal

Browse the dispatchable workflows of a configured repo, see their recent runs, and trigger one (with its inputs) from the browser.

## Scope (MVP)

- Configured to point at **one** repo.
- List every workflow that declares a `workflow_dispatch` trigger — names + recent runs only; the list page does **not** fetch per-workflow YAML.
- A workflow's inputs are fetched and parsed on its detail/trigger page, not on the list (avoids one contents call per workflow on the landing page). Disabled workflows are shown but not triggerable (no dispatch button — GitHub 403s a disabled dispatch).
- Trigger a workflow: render its inputs as a form, **confirm the resolved inputs on a second screen**, dispatch on confirm, then redirect to that workflow's runs list. (The dispatch endpoint returns `204` with no run id, so we can't show *the* run directly — the runs list, filtered to `workflow_dispatch`, is the honest landing.) The confirm step plus disabling the submit button guards against fat-finger and double-submit; dispatch busts that workflow's runs-cache entry so the new run shows immediately.
- Inputs render per type — `string`/`number`/`boolean`/`choice` map to text/number/checkbox/select; a missing `type` defaults to `string`; `environment` is a text field for MVP. `default`, `required`, and `description` are honored. `choice` values are validated server-side against `options` before dispatch; all values are sent to GitHub as JSON strings; max 10 inputs (GitHub's limit).
- All workflow YAML is read from, and dispatch targets, the repo's **default branch** (resolved once from repo metadata and cached).

## Architecture

- **Flask** + Jinja templates, server-rendered. No SPA, no build step.
- **httpx** for the GitHub REST API.
- **Workflow inputs come from the YAML, not the API.** The REST API lists workflows but does not return a workflow's `workflow_dispatch` inputs; we fetch the workflow file via the contents API and parse `on.workflow_dispatch.inputs` (hence a YAML dependency).
- **No database.** State lives in GitHub; responses cached in-memory (per-process) with a short TTL, guarded by a lock so threaded workers don't race. Multi-worker deployments cache per worker — acceptable, well under GitHub's rate floor.
- **Auth to GitHub: a GitHub App.** Repos are private/internal, so we mint an installation token from the App's id + private key. Read scope to list, write scope (actions) to trigger. The minted token (≈1h life) is cached and refreshed shortly before expiry under the same lock, not re-minted per request. The signing JWT backdates `iat` ~60s (GitHub rejects future-dated `iat`) with `exp` ≤10 min.
- **No end-user auth yet.** Assumed to run on a trusted/internal network. Because triggering is a state-changing action, dispatch is POST-only and CSRF-protected even without user auth. CSRF uses a per-session token (random token in Flask's signed-cookie session, echoed as a hidden field, constant-time compared on POST) — no CSRF library, since forms are built dynamically from each workflow's YAML. Backstopped by `SameSite=Lax` + `Secure` + `HttpOnly` session cookies. Requires a configured `SECRET_KEY`. With no end-user auth, GitHub's run history attributes every dispatch to the App, not the human — acceptable on a trusted network, revisited when end-user auth lands.
- **GitHub errors surface to the user**, not as a stack trace: repo/workflow not found, missing App permission, and rate-limit responses each render a readable message. Listings paginate where GitHub does (workflows, runs).
- Config (repo, App id, private key, installation id) comes from the environment — never committed, never in this file. The App private key is a multi-line PEM; it's passed base64-encoded in the env var and decoded at startup.
- The YAML→form-input mapper is the only non-trivial logic; it carries a single `test_inputs.py` self-check (sample `workflow_dispatch` block → asserted type/required/default mapping).

## Stack & layout

- **Python 3.13**, managed with **uv** (`uv run`, `uv.lock` for reproducible installs).
- Dependencies: `flask`, `httpx`, `pyyaml`, and a JWT library for GitHub App auth (`pyjwt`).
- **Single-file `app.py`** until it earns splitting. Jinja templates in `templates/`. No package, no blueprints, no factory.
- Configuration is read from the environment; secrets are never committed.

## Non-goals (for now)

- Multi-repo / org / enterprise discovery — designed for later; MVP stays single-repo.
- End-user login and per-user authorization.
- Persisting history, audit logs, or anything GitHub already stores.
- A general catalogue of services beyond their dispatchable workflows.

## Next steps (named, not built)

- Multi-repo, then org/enterprise scanning.
- End-user auth + authorization for who may trigger what.
- Ref picker: trigger against a branch/tag other than the default, with that ref's inputs.
- A real `environment` input picker (sourced from the repo's environments).
