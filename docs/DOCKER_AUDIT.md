# Docker Audit — PFA-Dialyse

Date: 2026-12-04
Docker client: 29.8.2 (API 1.56), context `desktop-linux`.
Server: **unavailable** on 2026-12-04 — `npipe:////./pipe/dockerDesktopLinuxEngine` not found.

---

## 1. Verdict

| Check | Result |
|---|---|
| `docker compose config --quiet` (base) | **exit 0** |
| `docker compose -f docker-compose.yml -f docker-compose.prod.yml config --quiet` (with dummy required env) | **exit 0** |
| `docker-compose.prod.yml` standalone | exit 1 by design — it is an override, not a complete project |
| Docker daemon reachable | **no** |
| `docker compose up` / build / health / restart | **not executed** |
| Container E2E | **not executed today** |
| Historical stack E2E | **11/11 controls passed** on 2026-12-02 (saved log) |

The Compose topology is syntactically valid. Runtime validation is blocked only by the Docker
daemon, not by the Compose files.

---

## 2. Services

| Service | Image / build | Command | Ports | Healthcheck | Restart |
|---|---|---|---|---|---|
| `web` | `node:24-alpine` | `npm ci && npm run dev -- --hostname 0.0.0.0` | `3000:3000` | none (waits for `api` healthy) | default |
| `api` | build `app/api/Dockerfile` (`dialyse-backend`) | `python manage.py runserver 0.0.0.0:8000` | `8000:8000` | `curl -fsS http://127.0.0.1:8000/` every 10 s | default |
| `ai` | same image | `python -m uvicorn qwen_api:app --host 0.0.0.0 --port 8001` | `8001:8001` | `curl -fsS http://127.0.0.1:8001/health` | default |
| `css` | `node:24-alpine` | `npm install && npm run css:watch` | — | none | default |
| `mqtt` | `eclipse-mosquitto:2` | `mosquitto -c /mosquitto/config/mosquitto.conf` | `1883:1883`, `9001:9001` | none | default |
| `listener` | `dialyse-backend` | `python mqtt_listener.py` | — | none | default |
| `notification-worker` | `dialyse-backend` | `python manage.py run_notification_worker --interval 10 --limit 50` | — | none | `unless-stopped` |
| `n8n` | `n8nio/n8n:3.4.4` (digest pinned) | default entrypoint | `127.0.0.1:5678:5678` | readiness probe every 10 s | `unless-stopped` |

Volumes: `mosquitto-data`, `web-node-modules`, `legacy-css-node-modules`, `n8n-data`.
Networks: `default`; `n8n_internal` for `api`, `listener`, `notification-worker`, `n8n`.

---

## 3. Configuration findings

### Correct and intentional

- `api` and `ai` share one built image (`dialyse-backend`) to keep dependencies consistent.
- `api` applies migrations at start (`RUN_MIGRATIONS`, default 1); workers set `RUN_MIGRATIONS=0` to
  avoid concurrent migrations.
- `listener` waits for a healthy `api` and a started `mqtt`.
- `n8n` image is pinned by digest, reducing supply-chain drift.
- `n8n` is bound to `127.0.0.1` only, not exposed externally.
- `ai` receives `.env` and `.env.ai`; the Gemini key is not injected into `listener`, `web` or
  `mobile`.
- `ai` and `listener` use `host.docker.internal:host-gateway` to reach host Ollama.
- Health checks exist for `api`, `ai`, `n8n`.
- Production overlay requires non-default `DJANGO_SECRET_KEY` and `EDGE_API_KEY`
  (`${VAR:?message}`), preventing accidental development secrets in production.

### Observations / risks

- The repository is bind-mounted into containers (`.:/workspace`). This is a development setup; in
  production, bake code into the image instead.
- `web` runs `npm ci` at container start (slow, network-dependent). `css` runs `npm install`.
- No CPU/memory limits or reservations are declared.
- `mqtt` has no health check and no authentication in the development config (`allow_anonymous`).
  This is acceptable only for local development.
- `web` has no health check; it depends on `api` being healthy.
- `listener` and `notification-worker` have no health checks.
- `.env`, `.env.ai`, `.env.n8n` are git-ignored; their presence is required for the full stack.

---

## 4. Daemon blocker (exact evidence)

```text
$ docker info
failed to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine;
check if the path is correct and if the daemon is running:
open //./pipe/dockerDesktopLinuxEngine: The system cannot find the file specified.
```

Client exists and responds to `docker version`; only the Linux engine is down. Consequently:

- images cannot be built or started;
- container health, dependency ordering and restart persistence cannot be observed;
- `test_mqtt_integration.py` Docker mode cannot create its isolated broker/container;
- `scripts/qa_e2e_stack.py` cannot be executed inside the stack.

---

## 5. Historical stack evidence

A prior full-stack run is saved in `qa_e2e_stack.log` (2026-12-02):

```text
[OK] E2E-1  valid message persisted with provenance
[OK] E2E-2  duplicate: only one measurement
[OK] E2E-3  out-of-range field rejected, others kept
[OK] E2E-4  malformed payload: no measurement
[OK] E2E-5  image path: no fabricated value
[OK] E2E-6  critical threshold: alert with values
[OK] E2E-7  cooldown: no duplicate
[OK] E2E-8  worsening: new alert despite cooldown
[OK] E2E-8b opposite condition not masked
[OK] E2E-9  observability events journaled
[OK] E2E-10 anonymous API -> 401

E2E PILE DOCKER : 11/11 controles reussis
```

This is historical evidence. It is **not** a 2026-12-04 result and must not be presented as such.

---

## 6. Validation performed today

```powershell
docker compose config --quiet
# exit 0

$env:DJANGO_SECRET_KEY='validation-only-secret'
$env:EDGE_API_KEY='validation-only-key'
docker compose -f docker-compose.yml -f docker-compose.prod.yml config --quiet
# exit 0

docker compose -f docker-compose.prod.yml config --quiet
# exit 1: service "notification-worker" has neither an image nor a build context
# expected: prod file is an override and requires the base file
```

No container was started, stopped or modified.

---

## 7. Runbook once Docker Desktop is started

```powershell
# 1. start Docker Desktop (Linux engine), then:
docker version
docker compose config --quiet
docker compose up -d --build
docker compose ps

# 2. health
curl http://127.0.0.1:8000/
curl http://127.0.0.1:8001/health
docker compose logs --tail=100 listener

# 3. container E2E
docker compose exec -T api python /workspace/scripts/qa_e2e_stack.py

# 4. isolated MQTT integration (Docker mode)
python test_mqtt_integration.py

# 5. restart persistence
docker compose restart api listener notification-worker
docker compose ps
```

Expected: 8 services running, `api`/`ai`/`n8n` healthy, 11/11 stack E2E controls.

---

## 8. Recommendations

1. Add health checks for `mqtt`, `listener`, `notification-worker` and `web`.
2. Add resource limits for `ai` and `listener` (model inference can be memory-hungry).
3. In production, remove the bind mount and use an immutable image; disable `runserver` in favour of
   a WSGI/ASGI server.
4. Enable MQTT authentication/TLS outside development.
5. Add a CI job that runs `docker compose config` on every change and a nightly stack E2E.

---

## 9. Limitations

- No runtime Docker evidence on 2026-12-04; only static validation.
- Container build reproducibility, image size and startup time were not measured.
- No restart-persistence or volume-durability test was executed today.
- Production overlay was validated syntactically with dummy secrets, not deployed.
