# Free deployment: ai-agent-orchestrator

A standard-library Python HTTP API + dashboard (`orchestrator/api.py`) with
`GET /health`, `GET /metrics`, `GET /traces` and `POST /run`. No third-party
dependencies, so the container is small and the build is fast.

## Recommended free route: Render (Docker) or any container host

`render.yaml` at the root is a ready Blueprint (free plan, Docker runtime,
health check on `/health`). The `Dockerfile` runs as a non-root user, binds
`0.0.0.0:$PORT` (Render injects `PORT`), and health-checks itself.

```bash
docker build -t ai-agent-orchestrator .
docker run --rm -p 8000:8000 ai-agent-orchestrator
python scripts/health_check.py --url http://127.0.0.1:8000/health
# Without Docker:
python -m orchestrator.api --host 127.0.0.1 --port 8000
```

## Host suitability

| Host | Fit | Why |
| --- | --- | --- |
| Render free (Docker) | Yes, demo-grade | Long-running process, `PORT` + health path supported |
| Vercel / Netlify / Cloudflare Pages | Static only | They host static sites/functions, not this stdlib server as-is; examples in `deploy/examples/` are for a future docs site |
| Cloudflare Workers | No (as-is) | Different runtime; would need a rewrite |
| Own VPS / home server | Yes | `docker run` as above, put a reverse proxy + TLS in front |

## Security before any public deploy (important)

- There is **no authentication** and `POST /run` executes agent goals.
  A public URL means anyone can run goals and read traces/metrics.
  Keep it local, or put authentication/rate-limiting in front, and never
  connect real tools, accounts or API keys to a public demo instance.
- State (memory, traces, metrics) is in-process: it resets on every
  restart/spin-down and is not shared between instances. That is expected
  on free tiers; do not present the demo as durable.
- Environment variables: only `PORT` (injected by the host) and
  `PYTHONUNBUFFERED` are used. No secrets are required or committed.

## GitHub Actions

- Existing CI (`.github/workflows/ci.yml`) already runs the test suite on push
  and pull request with read-only permissions. Deployment is deliberately
  **not** automatic: a green test run should not silently publish anything.
- `deploy/examples/github-actions-deploy.yml.example` is a manual
  (`workflow_dispatch`) skeleton: it runs tests, then probes the deployed URL
  with `scripts/health_check.py`. Copy it to `.github/workflows/deploy.yml`
  only after the hosting account exists.
- Provider tokens, if ever needed, go in GitHub **Actions secrets**
  (Settings -> Secrets and variables -> Actions) and are referenced as
  `${{ secrets.NAME }}`. Never commit a token, and never echo one in a step.
- Prefer the host's own Git integration (Vercel/Netlify/Cloudflare Pages/
  Render auto-deploy from the repo) over storing deploy tokens in Actions.

## Truthful free-tier limits (checked December 2026; providers change these)

Free tiers are for demos and personal projects, not production SLAs. Always
re-check the provider's current pricing/limits page before relying on a number.

- **Render (free web service):** spins down after ~15 minutes without inbound
  traffic and takes about a minute to wake; the filesystem is ephemeral (local
  files and in-memory state are lost on spin-down/restart/redeploy); free
  instance hours are capped per workspace per month. Render's own FAQ:
  https://render.com/docs/faq
- **Vercel (Hobby):** free for personal, non-commercial use only; monthly
  transfer/request/function allowances apply and exceeding them pauses the
  feature rather than billing you.
- **Netlify (free):** usage is metered in credits (deploys, bandwidth and
  requests all draw from the same pool); when credits run out, sites pause
  until the next cycle.
- **Cloudflare Pages (free):** static asset requests are free and unmetered;
  limits sit on builds per month, files per site, max file size, and any
  server-side Functions usage.
- **GitHub Actions (free for public repos):** standard runners are free for
  public repositories; private repos have a monthly minutes allowance. Keep
  jobs short, cache where useful, and never print secrets in logs.

No free tier here gives backups, uptime guarantees, or support. Anything that
must survive a restart belongs in a real database/object store, and anything
private needs authentication in front of it first.
