<div align="center">

<picture>
  <img src="docs/assets/hero-banner.svg" alt="PRsGraph — Self-Hosted AI Code Review, Live Code Graphs & One-Click Autofix" width="100%" />
</picture>

<br />
<br />

[![CI](https://github.com/ZulaDDSH/PRsGraph/actions/workflows/test.yml/badge.svg)](https://github.com/ZulaDDSH/PRsGraph/actions/workflows/test.yml)
![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Self--Hosted-2496ED?style=flat-square&logo=docker&logoColor=white)
![Zero Build Frontend](https://img.shields.io/badge/Frontend-Zero--Build%20JS-F7DF1E?style=flat-square&logo=javascript&logoColor=black)
![MCP Server](https://img.shields.io/badge/MCP-OAuth%202.1%20%2B%20Stdio-6366F1?style=flat-square)
![UID Isolation](https://img.shields.io/badge/Sandbox-UID%2020000--20255-10B981?style=flat-square)

**Self-hosted AI pull-request reviews, interactive dependency & call graphs, whole-repo architecture audits, one-click batched autofix, and an MCP server — running inside a single hardened Docker container.**

[How It Works](#-how-it-works) ·
[Features](#-key-features) ·
[Dashboard](#-dashboard-preview) ·
[Quick Start](#-quick-start) ·
[Architecture](#-architecture) ·
[Security](#-security--reviewer-isolation) ·
[MCP Server](#-mcp-server)

</div>

---

## Why PRsGraph?

Most AI PR reviewers read a raw diff in isolation, spam noisy comments, and leave developers fixing everything by hand. **PRsGraph** pairs multi-model AI reviewers with **live repository code graphs**, **deterministic architecture guards**, **second-check verification**, and a **one-click Apply Fixes workflow** — all self-hosted behind your own GitHub OAuth login with OS-level process isolation.

---

## How It Works

<div align="center">
  <img src="docs/assets/workflow-pipeline.svg" alt="PRsGraph 5-stage review and autofix pipeline" width="100%" />
</div>

1. **Ingest & Sync** — Tracks open and merged pull requests via GitHub webhooks or quota-aware polling, plus automatic **CodeRabbit** inline review import.
2. **OS-Isolated Checkout** — Checks out PR code into a dedicated volume and runs every reviewer CLI under its own throwaway Linux UID (`20000–20255`) with zero access to secrets or other checkouts.
3. **Graph-Aware Multi-Model Review + Guards** — Feeds structural call/dependency context into Claude, OpenCode, or a local LLM alongside deterministic guards (spaghetti/coupling, API boundaries, doorways, repo hygiene).
4. **Second-Check & Disproval** — Re-opens cited files to drop false positives before anything reaches GitHub, and turns team disprovals into scoped lessons so the same false positive never repeats.
5. **Apply Fixes & Merge Gate** — Lets humans or AI agents inspect, edit, and batch-push suggested fixes in a single commit, then publishes `pr-review/ready-to-merge` commit statuses.

---

## Key Features

| Capability | What You Get |
| :--- | :--- |
| **Multi-Model Reviews** | Run **Claude** (Sonnet / Opus / Haiku), **OpenCode** models, or a **local OpenAI-compatible LLM** (Ollama / vLLM) side by side with automatic diff splitting and retry pacing. |
| **Interactive Code Graphs** | Build interactive repository dependency & symbol graphs directly in the browser, inspect caller counts, blast radius, and god-file coupling without external SaaS tools. |
| **Apply Fixes & Auto-Commit** | Review every anchored code suggestion in the **Apply Fixes** subtab, edit inline if needed, and push selected fixes in **one clean commit** (preserving EOL & file modes) — or enable automatic commits on review completion. |
| **CodeRabbit Comment Sync** | Automatically imports CodeRabbit inline review comments into PRsGraph's tracked findings, honors `Addressed in commit`, and surfaces them in the drawer and readiness gate. |
| **Whole-Repo Audits & Guards** | Dedicated **Audits** page with Markdown report export plus opt-in blocking PR guards: Spaghetti & Coupling, API Boundaries, Doorways, Data Integrity, and Repo Hygiene (with automatic move PRs). |
| **Second-Check & Self-Learning** | Re-verifies findings against live source lines before posting, tracks finding outcomes after merge (`fixed`, `ignored`, `dismissed`), and promotes recurring team feedback into scoped lessons. |
| **Hardened UID Isolation** | Read-only container, dropped Linux capabilities, and per-review `setpriv` UID isolation (`20000–20255`) with a deterministic `isolation.py` verification suite. |
| **Built-In MCP Server** | Expose PR status, findings, disprovals, `review_apply_suggestions`, CodeGraph queries, Linear issues, and team hub tools to AI agents over **HTTPS (OAuth 2.1 / GitHub token / Agent tokens)** or **stdio**. |

---

## Dashboard Preview

<div align="center">
  <img src="docs/assets/dashboard-preview.svg" alt="PRsGraph Dashboard Preview — Pull Requests, Audits, Code Graphs, and Apply Fixes" width="100%" />
</div>

> **Try the UI locally with zero setup:** PRsGraph has no npm install or frontend build step. Generate a standalone interactive demo right from Python:
> ```bash
> python app/dashboard.py > dashboard-demo.html
> # Open dashboard-demo.html?demo=1 in your browser
> ```

---

## Quick Start

### Prerequisites
- Docker & Docker Compose
- A reverse proxy (Caddy example included in [`deploy/Caddyfile.example`](deploy/Caddyfile.example)) + `oauth2-proxy` for GitHub login
- A GitHub Fine-Grained PAT or GitHub App installation token (`Pull requests`, `Issues`, `Commit statuses`, `Contents`, `Actions`, `Metadata`)

### 1. Clone and configure

```bash
git clone https://github.com/ZulaDDSH/PRsGraph.git
cd PRsGraph

cp .env.example .env
cp oauth2-proxy.env.example oauth2-proxy.env
```

Edit `.env` to set `REPOS` (comma-separated `owner/repo` list) and `SETTINGS_OWNERS` (GitHub logins allowed to manage settings and agent tokens).

### 2. Add secrets (never committed)

```bash
# GitHub API token (or configure a GitHub App — see below)
printf '%s' "$GITHUB_TOKEN" > secrets/github-token

# Shared secret between Caddy and pr-review
openssl rand -hex 32 > secrets/proxy-secret

# Optional: Claude setup-token and/or OpenCode API key
# printf '%s' "$CLAUDE_OAUTH_TOKEN" > secrets/claude-oauth-token
# printf '%s' "$OPENCODE_API_KEY"  > secrets/opencode-api-key

# Lock down ownership and permissions for service UID 10001
sudo chown 10001:10001 secrets/*
sudo chmod 600 secrets/*
```

### 3. Start the container

```bash
docker compose up -d --build
```

Add the reverse proxy block from [`deploy/Caddyfile.example`](deploy/Caddyfile.example) to Caddy on the shared Docker network (`PROXY_NETWORK`), then open:

```text
https://review.example.com/review/
```

---

## Architecture

```mermaid
flowchart LR
    Browser["Browser / Dev"] --> Caddy["Caddy TLS Proxy"]
    Caddy -- "forward_auth" --> OAuth["oauth2-proxy (GitHub Team)"]
    Caddy -- "X-Review-Proxy + Login" --> App["PRsGraph (Python 3.12 · :8091)"]
    Agents["AI Agents (MCP Client)"] -- "HTTPS / OAuth 2.1 / Bearer" --> Caddy

    App --> GH["GitHub REST & GraphQL API"]
    App --> Sandbox["UID-Isolated Sandbox (20000–20255)"]
    Sandbox --> CLI["Claude / OpenCode / Local LLM"]
    App --> Graph["CodeGraph & Audit Engine"]
    App --> Volume["/work Persistent State"]
```

- **Backend (`app/`)**: Pure Python 3.12 standard library HTTP server, review pipeline (`reviewer.py`, `diffplan.py`), autofix engine (`autofix.py`, `suggestions.py`), CodeRabbit sync (`coderabbit.py`), CodeGraph engine (`codegraph_*.py`), deterministic guards (`spaghetti_guard.py`, `api_boundary_guard.py`, `doorway_guard.py`, `hygiene_guard.py`), and MCP server (`mcp_http.py`, `mcp_server.py`, `mcp_*.py`).
- **Frontend (`app/frontend/`)**: Modular zero-build vanilla JS, CSS, and HTML views assembled once at startup by `app/dashboard.py` with strict Content Security Policy (CSP) and ETag caching.
- **Zero-secret Docker builds**: Both `.gitignore` and `.dockerignore` enforce strict allow-lists so `secrets/*` and `.env` never enter git or Docker build contexts (verified automatically in CI).

---

## Security & Reviewer Isolation

PRsGraph treats every PR title, diff, comment, and repository file as **untrusted input**:

- **Proxy-enforced authentication**: Refuses any request missing the shared `X-Review-Proxy` secret; strips browser-supplied identity headers before `oauth2-proxy` sets the verified GitHub login.
- **Role-based access control**: `SETTINGS_OWNERS` gates Settings, agent tokens, and automation toggles; dismissing findings or applying suggestions checks live GitHub repository write access.
- **Secret redaction**: Outgoing comments and logs are scanned and scrubbed before posting.
- **OS-level reviewer isolation (`REVIEW_ISOLATION=required`)**: Each review CLI runs under its own throwaway UID (`20000–20255`) via `setpriv` with zero capabilities and `no_new_privs`, able to read only its own read-only PR checkout (`mode 550`) and never `/work`, `/run/secrets`, or concurrent checkouts.

<details>
<summary><strong>Enable full OS-level reviewer isolation (Docker Compose + deterministic verification)</strong></summary>

1. In `docker-compose.yml` under service `pr-review`, keep `cap_drop: [ALL]`, `no-new-privileges`, and `read_only: true`, and configure:

   ```yaml
       user: "0:0"
       entrypoint: ["setpriv", "--reuid=10001", "--regid=10001", "--clear-groups", "--inh-caps=+chown,+kill,+setuid,+setgid", "--ambient-caps=+chown,+kill,+setuid,+setgid"]
       cap_add: [CHOWN, KILL, SETUID, SETGID]
       environment:
         REVIEW_ISOLATION: ${REVIEW_ISOLATION:-auto}
   ```

2. Apply with `docker compose up -d` and verify the startup log prints:
   `reviewer isolation: ON, every review runs as its own uid from 20000 to 20255`

3. Run the deterministic boundary proof (tests 15+ read/write/escape assertions without calling any LLM):

   ```bash
   docker compose exec pr-review setpriv \
     --reuid=10001 --regid=10001 --clear-groups \
     --inh-caps=+chown,+kill,+setuid,+setgid \
     --ambient-caps=+chown,+kill,+setuid,+setgid \
     python /app/isolation.py
   ```

4. Once it prints `PASSED`, set `REVIEW_ISOLATION=required` in `.env` so reviews never fall back to running unisolated.

> **Note:** For Claude reviews with isolation enabled, provide a portable token from `claude setup-token` in `secrets/claude-oauth-token`. See [`docs/checkout-storage.md`](docs/checkout-storage.md) for bounded checkout volume options.

</details>

---

## MCP Server

PRsGraph includes a built-in [Model Context Protocol (MCP)](https://modelcontextprotocol.io) server over **HTTPS** (`POST https://review.example.com/review/mcp`) and **stdio**, letting Claude Code, Cursor, Codex, and custom agents inspect PRs, disprove false positives, apply code suggestions, query CodeGraphs, and manage Linear issues.

```bash
# Quick connect with your GitHub CLI token (no SSH required)
claude mcp add --transport http pr-review https://review.example.com/review/mcp \
  --header "Authorization: Bearer $(gh auth token)"
```

See [`docs/mcp-setup.md`](docs/mcp-setup.md) and [`docs/mcp-caddy.md`](docs/mcp-caddy.md) for `.mcp.json` header helpers, OAuth 2.1 setup, and per-agent `prr_...` tokens.

<details>
<summary><strong>Available MCP Tools Reference</strong></summary>

| Tool | Access | Description |
| :--- | :---: | :--- |
| `review_list_prs` | Read | List tracked open PRs with draft, CI, per-model review state, finding counts, and regression badges. |
| `review_pr_status` | Read | Full status for one PR: CI, conflicts, review freshness, open/waiting findings, and readiness verdict. |
| `review_get_findings` | Read | Tracked findings per reviewer (including imported CodeRabbit findings) for a PR. |
| `review_ready_to_merge` | Read | PRs marked ready to merge and exact blocking reasons for all others. |
| `review_apply_suggestions` | Write | Apply anchored code suggestions (with optional edited replacement lines) in a single commit on the PR branch. |
| `review_disprove_finding` | Write | Dismiss a finding, disprove with a scoped lesson, or mark fixed for verification. |
| `review_run` / `review_cancel` | Write | Queue or cancel a review for a PR and model. |
| `review_list_learnings` / `review_decide_learning` | Read / Write | Inspect, approve, or disable learned review rules. |
| `github_read` | Read | Allow-listed GitHub API reads using the server's cached identity and quota. |
| `codegraph_*` | Read / Write | Build, search, inspect symbols, and run repo-wide audits (spaghetti, API boundary, doorways, one-off). |
| `linear_*` | Read / Write | Search, read, create, update Linear issues and link findings (`linear_issue_from_finding`). |
| `list_models` / `ask_model` | Read | Query configured models (rate-limited, tool-less) or draft Linear summaries. |
| `agent_token_*` | Stdio Only | Create, list, and revoke scoped `prr_...` agent tokens. |

</details>

---

## Configuration & Operations Reference

<details>
<summary><strong>Optional Guard Configuration (All Opt-In by Default)</strong></summary>

All repository-specific deterministic guards default to **inactive (`()`)** in public installs so they never interfere with unrelated repos until you opt in:

- **Spaghetti & Coupling Guard**: Configure thresholds or enable per-repo via `.pr-review/`.
- **API Boundary Guard**: Set `API_BOUNDARY_GUARD_REPOS` / `.pr-review/api-boundaries.json`.
- **Doorway Guard**: Set `DOORWAY_GUARD_REPOS` to enforce service/data-access doorways.
- **Repo Hygiene Guard**: Set `HYGIENE_GUARD_REPOS`, `HYGIENE_NOTES_REPO`, and `HYGIENE_PROBES_REPO` to block stray notes/probes and automatically open move PRs.
- **Advisory Tracker**: Set `ADVISORY_REPO` and `ADVISORY_PROJECT` to collect unfixed low/docs findings into a single rolling checklist issue.

</details>

<details>
<summary><strong>GitHub App Identity & Webhooks (Optional)</strong></summary>

- **GitHub App**: Instead of a PAT, install a GitHub App for a dedicated 5,000+ req/hr installation quota. See [`tools/ops/install_github_app.sh`](tools/ops/install_github_app.sh) and `.env.example` (`GITHUB_APP_ID`, `GITHUB_APP_INSTALLATION_ID`, `secrets/github-app-key.pem`).
- **Webhooks**: Off by default (PRsGraph works out-of-the-box with quota-aware polling). To trigger instant reviews on push/PR events, set a webhook secret in `secrets/webhook-secret` and point GitHub webhooks to `POST https://review.example.com/review/hook`.

</details>

<details>
<summary><strong>Local Models & LoRA Training (Optional)</strong></summary>

- Connect any OpenAI-compatible local inference server (Ollama, vLLM, LM Studio) in **Settings > Learning** to filter noisy findings locally. See [`docs/local-model-guide.md`](docs/local-model-guide.md).
- Export anonymized finding outcomes and fine-tune a local LoRA adapter using [`tools/train/README.md`](tools/train/README.md).

</details>

<details>
<summary><strong>Running Tests, Linting & CI Locally</strong></summary>

CI runs automatically on GitHub-hosted `ubuntu-latest` runners via [`.github/workflows/test.yml`](.github/workflows/test.yml) (`lint`, `test`, `build-context`, and `image` contract verification).

```bash
# Compile check (warnings as errors), Pyflakes, and repo checks
python3 -W error -m compileall -q app tools
python3 -m pyflakes app tools
python3 tools/ci/checks.py

# Full unit test suite (run test_pr_review first to initialize shared env)
cd app
python3 -m unittest test_pr_review $(ls test_*.py | sed 's/\.py$//' | grep -vx test_pr_review)

# CI check unit tests
cd ../tools/ci
python3 -m unittest test_checks test_cli_contract test_setup_sh test_runner_entrypoint test_live_test test_deploy_sh
```

</details>

---

<div align="center">
  <sub>Built for engineering teams who want fast, verifiable, self-hosted AI code reviews without giving up control of their code or infrastructure.</sub>
</div>
