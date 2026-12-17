# Web UI (React 19 + Vite + Tailwind 4)

The single-page app for every role: patients, front desk, clinicians, pharmacy, billing, administrators and SRE. It is built in stage 1 of `gateway/Dockerfile` and served by the API gateway from `/` (the same origin as `/api/v1`, so there is no CORS and the CSP stays `'self'`).

| File | Purpose |
|---|---|
| `src/App.jsx` | Routes, role-based navigation, sign-in / register, light/dark theme toggle |
| `src/auth.jsx`, `src/api.js` | JWT session in memory + refresh, API client with correlation ids and error mapping |
| `src/services.jsx` | Services Hub: patient, appointments, lab, pharmacy, billing, bed and ward, notifications |
| `src/assistant.jsx` | Floating assistant (bottom-right) connected to the orchestrator `/api/v1/chat` |
| `src/pages/patient.jsx`, `staff.jsx`, `ops.jsx` | Role dashboards and workflows; SRE observability console (same KQL as the workbooks) |
| `src/ui.jsx`, `src/index.css` | Shared components (skeletons, error states, modal, toasts) and theme tokens |

```bash
npm ci
npm run dev                                   # http://localhost:5173, proxies /api to the gateway on :8088
npm run build                                 # dist/, also produced by docker compose build gateway
BASE_URL=http://localhost:8088 npm run test:ui                         # Playwright UI suite (role journeys, a11y, responsive)
BASE_URL=http://localhost:8088 node screenshots.mjs                    # docs/screenshots
```

The test and screenshot scripts read the internal test-account password from `DEMO_USER_PASSWORD`. It is never stored in the repository.
