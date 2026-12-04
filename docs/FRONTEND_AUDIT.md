# Frontend Audit — PFA-Dialyse

Date: 2026-12-04
Stack: Next.js 16.5.0 (Turbopack), React 19.2, Tailwind CSS 4.1.3, Node 24.19.0.

---

## 1. Verdict

| Check | Result |
|---|---|
| `npm run build` | **success** |
| Static generation | **12/12 pages** |
| Compile time (Turbopack) | 368 ms |
| TypeScript phase | finished in 4 ms |
| Runtime route errors | none during build |
| Unit/E2E test suite | **none configured** — build is the current gate |
| Dev proxy to Django | configured in `next.config.js` |

The frontend compiles and produces a static production build. No functional regression was found
in this audit.

---

## 2. Routes

App Router under `app/web/app`:

| Route | File | Purpose |
|---|---|---|
| `/` | `app/page.jsx` | landing |
| `/connexion` | `app/connexion/page.jsx` | login |
| `/patients` | `app/(workspace)/patients/page.jsx` | patient management |
| `/machines` | `app/(workspace)/machines/page.jsx` | machine management |
| `/docteurs` | `app/(workspace)/docteurs/page.jsx` | doctors |
| `/nurses` | `app/(workspace)/nurses/page.jsx` | nurses |
| `/monitoring/dashboard` | `app/(workspace)/monitoring/dashboard/page.jsx` | aggregate monitoring |
| `/monitoring/surveillance` | `app/(workspace)/monitoring/surveillance/page.jsx` | live surveillance |
| `/demo` | `app/demo/page.jsx` | guided demo |
| `/_not-found` | generated | 404 |

Build output (excerpt):

```text
▲ Next.js 16.5.0 (Turbopack)
✓ Compiled successfully in 368ms
✓ Generating static pages using 13 workers (12/12) in 544ms

Route (app)
┌ ○ /
├ ○ /_not-found
├ ○ /connexion
├ ○ /demo
├ ○ /docteurs
├ ○ /icon.svg
├ ○ /machines
├ ○ /monitoring/dashboard
├ ○ /monitoring/surveillance
├ ○ /nurses
└ ○ /patients
```

All routes are marked static (`○`).

---

## 3. Components and structure

`app/web/components/`:

| File | Role |
|---|---|
| `api.js` | fetch wrapper / API helpers |
| `dashboard-overview.jsx` | dashboard KPIs and overview |
| `live-surveillance.jsx` | live measurement and alert view |
| `resource-list.jsx` | generic list/table resource UI |
| `workspace-shell.jsx` | authenticated workspace layout |
| `login-form.jsx` | login form |
| `navigation.js` | navigation model |
| `theme-toggle.jsx` | light/dark theme |
| `icons.jsx` | icon set |
| `ui.jsx` | shared UI primitives |
| `demo-experience.jsx` | guided demo flow |

Layouts: `app/layout.jsx` (root) and `app/(workspace)/layout.jsx` (authenticated area).
Styling: Tailwind 4 via `app/globals.css` and `@tailwindcss/postcss`.

---

## 4. Backend integration

`next.config.js`:

```js
const djangoOrigin = process.env.DJANGO_API_ORIGIN || 'http://127.0.0.1:8000';
```

Rewrites:

- `/api/:path*/` and `/api/:path*` → Django `/api/...`
- `/media/:path*` → Django media
- fallback `/:path*` → Django, so legacy server-rendered pages continue to work during migration.

`trailingSlash: true` is intentional: Django's `APPEND_SLASH` redirect would otherwise create a
redirect loop with Next's catch-all routes. This is documented in the config comments.

In Docker Compose, `DJANGO_API_ORIGIN=http://api:8000`. Locally it defaults to
`http://127.0.0.1:8000`.

---

## 5. Build warning (non-blocking)

The build reports:

```text
Warning: Next.js inferred your workspace root, but it may not be correct.
We detected multiple lockfiles and selected C:\...\Dialyse-git\package-lock.json
Detected additional lockfiles:
  * C:\...\Dialyse-git\app\web\package-lock.json
```

Impact: workspace-root inference only; the build succeeds. Optional fix: set `turbopack.root` in
`next.config.js` or keep a single lockfile. No change was made during this audit to avoid touching
the dependency layout.

---

## 6. What was verified

- production build completes with Next 16.5.0;
- all 12 static routes generate;
- imports and JSX resolve (no missing module errors);
- Tailwind/PostCSS pipeline compiles;
- proxy configuration is syntactically accepted by Next.

## 7. What was not verified

- Browser-level E2E against a live Django API (no Playwright/Cypress suite is configured).
- Visual regression, accessibility audit, Lighthouse performance.
- Authentication flow in a real browser with a seeded database.
- Mobile responsive behaviour on devices.
- Deployment behind a real reverse proxy/TLS.

These are gaps in test coverage, not observed failures.

---

## 8. Recommendations

1. Add a minimal Playwright smoke suite: login → patients → machines → monitoring, asserting the
   Django API responses are rendered.
2. Resolve the multiple-lockfile warning to make the Turbopack root deterministic.
3. Add `npm run lint` (ESLint) and run it in CI; the current `package.json` has no lint script.
4. Add a runtime health check page or probe that verifies `DJANGO_API_ORIGIN` reachability.
5. Keep the `trailingSlash`/rewrite contract covered by a smoke test to prevent redirect-loop
   regressions.

---

## 9. Reproduce

```powershell
cd app/web
npm run build
npm run dev -- --hostname 127.0.0.1
```

Evidence: `artifacts/web_build_20261204.log`.

---

## 10. Limitations

- No frontend automated tests exist in the repository, so "build succeeds" is not a functional
  guarantee.
- The UI was not exercised against a running backend during this audit; API compatibility is
  inferred from the proxy config and existing code.
- Docker-served frontend (`npm ci` + `next dev` in the `web` service) could not be started because
  the Docker daemon was unavailable.
