# Security overview

How TodoLite protects users, secrets and its supply chain. This is the one page to read
before changing auth, secrets, CI or dependencies, and the script for the security
part of the Dec 15 demo.

## Who talks to whom

```mermaid
flowchart LR
  subgraph internet["Internet (untrusted)"]
    U["User browser<br/>session cookie: random id only"]
    G["Google<br/>OpenID Connect"]
  end
  subgraph app["App runtime (trusted)"]
    F["Flask app<br/>auth.py · authz.py · todos.py"]
    S[("Server-side sessions<br/>instance/sessions")]
    D[("SQLite todo.db<br/>users, roles, todos")]
    FL["flags.json<br/>no secrets, fail closed"]
  end
  subgraph gh["GitHub (CI/CD)"]
    R["Repo main<br/>ruleset: PR + 1 approval + green CI"]
    A["Actions runner<br/>actions pinned to SHAs"]
    E["Environment: production<br/>SECRET_KEY, GOOGLE_CLIENT_*"]
    DB["Dependabot<br/>pip + github-actions"]
  end
  U -- "B1 HTTPS, CSRF token on every POST" --> F
  F -- "code flow + PKCE" --> G
  F --> S
  F --> D
  F --> FL
  DB -- "update PRs" --> R
  R -- "push / PR" --> A
  E -. "B2 secrets as masked env vars, main only" .-> A
```

**Trust boundaries**

| | Boundary | What protects it |
|---|---|---|
| B1 | Browser → app | Google login (OIDC, PKCE, state + nonce checked), server-side sessions (HttpOnly, SameSite=Lax, Secure), CSRF tokens (Flask-WTF), role checks on the server for every route (`require_permission`), 404 for other users' todos |
| B2 | Secret store → CI runner | Secrets only in the GitHub Environment `production`, injected as masked env vars, only for pushes to `main`; PRs from forks never get them |
| B3 | Laptop → repo | `.env` is git-ignored, `.env.example` has no values, `main` only changes through a reviewed PR with green CI |

## Where secrets live

| Secret | Local development | CI / production | In the code? |
|---|---|---|---|
| `SECRET_KEY` | `.env` (generate with `python -c "import secrets; print(secrets.token_hex(32))"`) | Environment `production` | Never. The app refuses to start without it |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | `.env` | Environment `production` | Never |
| Test values | `tests/conftest.py` (throwaway, not secret) | same | Yes, on purpose |

Rule: if a secret ever lands in a commit, **rotate it first**, then clean the history.
Deleting it in a new commit does not remove it from history.

## Supply chain

- **Pinned versions** in `requirements.txt`; Dependabot opens weekly update PRs in two
  groups: `runtime-minor-and-patch` and `dev-tools` (pytest, ruff), so a tool upgrade
  can't block a runtime fix.
- **GitHub Actions pinned to full commit SHAs** and watched by Dependabot.
- **Lint rules pinned** in `ruff.toml`, so a newer ruff can't silently change CI.
- **CI checks the production secrets first** and names any missing one
  (`Missing production secrets` annotation) instead of a traceback.

## Status (1 Dec 2026)

| Control | Status | Who |
|---|---|---|
| Dependabot version updates (pip + actions) | ✅ on (`.github/dependabot.yml`) | team |
| Dependabot **alerts** + security updates | ❌ off, needs the repo owner | Teresa: Settings → Advanced Security |
| Secret scanning + push protection | ⚠️ owner to confirm | Teresa: Settings → Advanced Security |
| `SECRET_KEY` in environment `production` | ❌ missing, `secrets-smoke-test` red on `main` | Teresa: Settings → Environments |
| Security policy (`SECURITY.md`) | ✅ added | Laia |
| Ruleset on `main` (PR, 1 approval, green CI) | ✅ on | Teresa |

## Demo script (Dec 15, about 3 minutes)

1. **Login**: sign in with Google, show that the cookie holds only a random id
   (DevTools → Application → Cookies).
2. **Access control**: as a normal user, open another user's todo id → 404.
3. **Secrets**: show `.env.example` (no values) and the `production` environment
   (names only, never values). Show the CI step "Check the production secrets are configured".
4. **Supply chain**: Dependabot PRs and their CI results; `ruff.toml` and why it exists
   (three failed grouped updates before it).
5. **Process**: a PR blocked by the ruleset until it has 1 approval and green CI.
