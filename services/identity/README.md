# Identity and Access Service

`identity-service` · compose service `identity` · database `identity` · source `app/main.py`

## Responsibility and bounded context
Handles sign-in, issues short-lived **RS256 JWTs**, publishes the public key set (JWKS), lists roles, manages users and audits sign-ins. All other services and the gateway validate tokens against this service's JWKS. They never call it on each request: keys are cached. Roles: `patient`, `receptionist`, `doctor`, `nurse`, `lab_technician`, `pharmacist`, `billing_officer`, `administrator`, `sre`, plus the internal `service` role used by service accounts.

## Owned data
| Table | Purpose |
|---|---|
| `users` | id, username (unique), bcrypt `password_hash`, role, display name, optional `patient_id` / `doctor_id`, `active` |
| shared platform tables | `audit_log` (login and user-admin entries), `outbox`, `processed_events`, `failed_work`, `schema_migrations` |

Seeding at start-up:
- The demo users in `shcommon.synthetic.USERS` are created only when `DEMO_USER_PASSWORD` is set.
- The service accounts `svc-<name>` (role `service`) are created only when `SERVICE_ACCOUNT_PASSWORD` is set.
- Passwords are never in code. They come from the environment, which reads the Key Vault secrets `demo-user-password` and `service-account-password`.

## REST API (via gateway `/api/v1`)
| Method | Path | Roles | Notes |
|---|---|---|---|
| POST | `/auth/login` | public (rate-limited by the gateway, 20/min per IP) | Returns `access_token`, `expires_in` and `user`. Claims: `sub`, `role`, `name`, `iss`, `aud`, `iat`, `exp`, `jti`, and `patient_id` / `doctor_id` where relevant. |
| GET | `/auth/me` | any authenticated role | Current user |
| GET | `/roles` | any authenticated role | Role list (excludes `service`) |
| POST | `/users` | administrator | Create a user (password 12+ characters; role must be known and not `service`). Returns 409 if the username is taken. Audited. |
| GET | `/.well-known/jwks.json` | internal only (not routed by the gateway) | RSA public key, `kid=sh-key-1` |

## MCP tools
None.

## Events
Publishes and consumes none.

## Business rules and concurrency
- The token lifetime is `TOKEN_TTL_SECONDS` (default 1800 s). The signing key is `JWT_PRIVATE_KEY` (PEM or base64 PEM, from Key Vault). If it is missing, the service returns `CONFIG_ERROR`.
- A failed login returns 401 `AUTH_INVALID` with a generic message. It is logged as `auth.login_failed` (audit), adds a `login_failed` row to `audit_log` and increments `sh.auth.failures{reason=bad_credentials}`.
- Service-account logins are not written to the user audit trail. Service accounts get the `service` role, which endpoints have to allow explicitly.

## Configuration (environment variable names)
Shared: `SERVICE_NAME`, `DATABASE_URL`, `JWT_ISSUER`, `JWT_AUDIENCE`, `APPLICATIONINSIGHTS_CONNECTION_STRING`, `AZURE_CLIENT_ID`, `LOG_LEVEL`, `ENVIRONMENT`, `DB_POOL_SIZE`.
Service-specific: `JWT_PRIVATE_KEY`, `TOKEN_TTL_SECONDS`, `DEMO_USER_PASSWORD`, `SERVICE_ACCOUNT_PASSWORD`.

## Metrics
`sh.auth.failures` (`reason=bad_credentials`).

## Run and test locally
```bash
./scripts/local-env.sh                 # generates .env with keys and passwords (git-ignored)
docker compose up -d --build identity gateway
curl -s localhost:8088/api/v1/auth/login -H 'content-type: application/json' \
  -d "{\"username\":\"doctor1\",\"password\":\"$DEMO_USER_PASSWORD\"}" | jq .user
pytest tests/security -q               # forged tokens, generic 401 on wrong password, login rate limit (live stack)
```

## OpenAPI
[`docs/openapi/identity.json`](../../docs/openapi/identity.json)
