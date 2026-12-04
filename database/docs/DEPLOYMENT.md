# Deploying the API on Kubernetes

This guide covers running the owners' association API (`database/app`) as a Docker image on a
Kubernetes cluster:

- what you need before you start;
- building the image;
- preparing PostgreSQL, object storage and secrets;
- deploying;
- checking the deployment;
- day-to-day operation.

The files it uses:

| File | What it is |
| --- | --- |
| [`database/Dockerfile`](../Dockerfile) | The image. It is built from the repository root because it includes `pyabf` for PDF rendering. |
| [`.dockerignore`](../../.dockerignore) | Keeps everything but the API, its SQL and `pyabf` out of the build. |
| [`database/db/migrate.py`](../db/migrate.py) | Brings a database up to date: schema, migrations, grants and role passwords. It is safe to run at every deploy. |
| [`database/deploy/kubernetes/`](../deploy/kubernetes/) | Kustomize manifests: `base/` (the API), `migrate/` (the migration Job) and `overlays/production/` (your settings). |

> **Read [Authentication](#2-authentication-must-be-solved-first) before you expose the API.**
> Only the document endpoints check who is calling. Every other endpoint answers anyone who can
> reach it, including associations, parties, sales, finance and meetings. Until login is built
> into the API, it must sit behind a gateway that authenticates every request, and it must hold
> only test data ([docs/GDPR.md](GDPR.md), "Before production").

## Contents

1. [Architecture](#1-architecture)
2. [Authentication must be solved first](#2-authentication-must-be-solved-first)
3. [Requirements](#3-requirements)
4. [Step by step](#4-step-by-step)
5. [Checking the deployment](#5-checking-the-deployment)
6. [Upgrades and rollback](#6-upgrades-and-rollback)
7. [Operations](#7-operations)
8. [Security checklist](#8-security-checklist)
9. [Troubleshooting](#9-troubleshooting)
10. [Configuration reference](#10-configuration-reference)
11. [What has been tested](#11-what-has-been-tested)

## 1. Architecture

```
            internet / VPN
                  │ HTTPS
          ┌───────▼────────┐   authenticates every request (section 2)
          │ Gateway / Ingress│  namespace gateway-system
          └───────┬────────┘
                  │ HTTP :80 → :8000          namespace oa
          ┌───────▼────────┐
          │ Service oa-api │
          └───────┬────────┘
       ┌──────────┴──────────┐
 ┌─────▼─────┐         ┌─────▼─────┐      Deployment oa-api: 2–4 pods (HPA), non-root,
 │ oa-api pod│   ...   │ oa-api pod│      read-only root filesystem, /tmp as emptyDir
 └──┬─────┬──┘         └──┬─────┬──┘
    │     └───────────────┼─────┼─────────────┐
    │ 5432                │     │ 443         │
┌───▼──────────────┐   ┌──▼─────▼───────────┐ │   CronJob oa-retention (daily 03:17)
│ PostgreSQL 16+   │   │ S3-compatible store │ │   Job oa-migrate (each deploy, as DB owner)
│ schemas oa, pii  │   │ bucket oa-documents │◄┘
└──────────────────┘   └─────────────────────┘
```

- **The API is stateless.** Documents are encrypted by the API with AES-256-GCM, using one key
  per file, before they go to object storage. The keys are wrapped with the master key
  (`DOCUMENT_MASTER_KEY`). Everything else is in PostgreSQL. Any pod can serve any request, so
  the Deployment scales horizontally.
- **The API uses two database roles.**
  - `oa_app` has full access to the `oa` schema and no access to the `pii` schema.
  - `oa_pii` is used only by the identity endpoints (`/parties/{id}/identity`). Leave
    `PII_DATABASE_URL` unset to turn those endpoints off (they answer 503).
- **`oa-migrate` runs as the database owner, separately from the API.** The API pods never hold
  the owner's credentials.
- **`oa-retention`** deletes documents past their retention date and prunes the access log
  (`app/retention.py`).

## 2. Authentication must be solved first

| Endpoints | Who may call them today |
| --- | --- |
| `/documents/...`, `/parties/{id}/documents...`, `/owner-invoices/{id}/archive`, the document-generation endpoints that read identities | The caller is read from the `X-Actor-Id`, `X-Actor-Role` and `X-Actor-Party` headers, and only when `ACTOR_HEADERS_TRUSTED=1`. Otherwise they answer 501. The role rules are in `app/access.py`. |
| Everything else (`/associations`, `/units`, `/parties`, `/sales`, `/invoices`, `/charges`, `/payments`, `/reports`, `/meetings`, `/valuation-reports`, ...) | **Anyone who can reach the API.** There is no check at all. |

The API cannot be put on the internet as it is. Choose one of these:

**A. Build login into the API (the real fix).**
- Replace `get_actor` in `app/access.py` with OpenID Connect token validation.
- Require it on every router.
- Take owners' party ids from the token, never from a header.
- Then keep `ACTOR_HEADERS_TRUSTED=0`.

This is open item 1 in [GDPR.md](GDPR.md).

**B. Until then: an authenticating gateway, for test data only.** The gateway or Ingress in front
of the API must do all of the following:

1. Authenticate every request to every path with your identity provider (OIDC), for example
   with your gateway's built-in OIDC or external-auth feature, or with oauth2-proxy.
2. Admit only the people who may use every endpoint (the board and the administrator). There is
   no per-user authorization outside the document endpoints.
3. Remove any `X-Actor-*` headers that the client sends.
4. Set `X-Actor-Id` (a pseudonymous id, never a name or e-mail address) and `X-Actor-Role` from
   the user's claims, and `X-Actor-Party` for owners.

Then set `ACTOR_HEADERS_TRUSTED=1` in the overlay. The NetworkPolicy in `base/networkpolicy.yaml`
only lets the gateway's namespace reach the pods, so the headers cannot be sent around the
gateway. Header handling differs between gateway implementations, so **test it**
([section 5](#5-checking-the-deployment), checks 6 and 7) before you rely on it.

**Without A or B:** expose the API only on an internal network (VPN or an internal gateway), to
the people who administer it, with test data.

## 3. Requirements

### 3.1 Kubernetes cluster

| Requirement | Why |
| --- | --- |
| A currently supported Kubernetes version, **1.30 or newer** | Uses `batch/v1` CronJob with `timeZone`, `autoscaling/v2`, `policy/v1` and Pod Security Admission. The manifests are validated against the 1.30 and 1.34 schemas. |
| A CNI that **enforces NetworkPolicy** (Calico, Cilium, ...) | The policies keep everything but the gateway away from the API. Without enforcement they are silently ignored. |
| **Gateway API** CRDs v1.2+ and a Gateway controller, *or* an Ingress controller | `overlays/production/httproute.yaml` (`HTTPRoute` with `timeouts`), or `ingress.example.yaml`. |
| TLS certificates for the public host name | For example cert-manager, or certificates managed by the gateway. |
| **metrics-server** | The HorizontalPodAutoscaler scales on CPU. Without it, the deployment stays at 2 replicas. |
| A container registry the cluster can pull from | Use a private registry and an `imagePullSecret` if it needs credentials (add it to `base/serviceaccount.yaml`). |
| `kubectl` 1.27+ on your workstation | Its built-in Kustomize supports everything used here (`kubectl apply -k`). |
| Docker with Buildx | Builds the image. Use `--platform linux/amd64,linux/arm64` for mixed clusters. |
| Nodes in an EU/EEA region | The data includes personal data (GDPR). The same applies to the database and object storage. |

### 3.2 Capacity

These values were measured with the image under load ([section 11](#11-what-has-been-tested)).
At idle after the first PDF the API used about 170 MiB. With 10 PDF renders at once it peaked at
about 250 MiB and 1.8 CPU cores. Ordinary requests ran at about 160 per second per pod.

| Workload | Replicas | CPU request | Memory request / limit | Ephemeral `/tmp` |
| --- | --- | --- | --- | --- |
| `oa-api` Deployment | 2 (HPA up to 4 at 70 % CPU) | 250m | 384 Mi / 768 Mi | ≤ 512 Mi |
| `oa-retention` CronJob | 1, daily | 50m | 128 Mi / 256 Mi | ≤ 64 Mi |
| `oa-migrate` Job | 1, per deploy | 50m | 128 Mi / 256 Mi | ≤ 64 Mi |

- **Minimum free capacity:** about 0.6 CPU and 1 GiB of memory across at least two nodes, so
  the two API pods can sit on different nodes.
- **No CPU limit is set.** PDF rendering is bursty, and a CPU limit would throttle it. Add one if
  your cluster policy requires it (1 CPU or more).
- **Uploads are read into memory.** Up to `MAX_UPLOAD_MB` (25 MB) per request, plus the
  encrypted copy. If you raise `MAX_UPLOAD_MB`, raise the memory limit too.

### 3.3 PostgreSQL

| Requirement | Detail |
| --- | --- |
| PostgreSQL **16 or newer** | The schema uses `btree_gist` exclusion constraints and Danish full-text search (built in). |
| Managed or in-cluster | Managed services such as Azure Database for PostgreSQL, Amazon RDS or Google Cloud SQL all offer EU regions. In-cluster, use an operator such as CloudNativePG. Don't run it as a plain StatefulSet without backups. |
| An **owner account** for migrations | It must own the database (or be a superuser), and be allowed to create the `btree_gist` extension and roles (`CREATEROLE`). On managed services, the admin user created with the server has these rights. |
| Extension `btree_gist` | Allowed on all major managed services. `migrate.py` creates it. |
| Roles `oa_app` and `oa_pii` | Created by `db/roles.sql`, which `migrate.py` runs. Their passwords come from the migration secret. |
| `max_connections` | Each API pod opens up to 2 × (`DB_POOL_SIZE` + `DB_MAX_OVERFLOW`) = **20** connections: two engines (`oa_app` and `oa_pii`), each at 5 + 5. Plan for `maxReplicas` × 20 + 10 (jobs and admin) = **90** at the defaults with 4 replicas. Many small managed tiers allow only 50–100 connections, so lower the pool or `maxReplicas`, or put PgBouncer (session mode) in front. |
| TLS | Use `sslmode=verify-full` in the connection URLs, with the server's CA trusted (see 3.5). |
| Backups | Point-in-time recovery, encrypted, kept for a limited time (for example 35 days). See [section 7.4](#74-backups-and-restore). |
| Network | Reachable from the cluster's pod network on 5432, and from nowhere else. |

### 3.4 Object storage

| Requirement | Detail |
| --- | --- |
| An S3-compatible store | AWS S3, or a store such as SeaweedFS, Garage or Ceph RGW. For a managed service, choose an EU region. |
| A bucket, created in advance | Default name `oa-documents`. The API calls `CreateBucket` at start-up if the bucket is missing; give it that right only if you want it to create the bucket. |
| An access key for that bucket only | Needs `s3:GetObject`, `s3:PutObject`, `s3:DeleteObject` and `s3:ListBucket` (for `HeadBucket`) on this bucket. Nothing else. |
| Server-side encryption | Optional. The objects are already encrypted by the API. |
| Versioning | If you turn it on (to protect against accidental deletion), add a lifecycle rule that expires noncurrent versions after your backup period (for example 35 days). Otherwise, erased and expired documents stay in old versions. |
| TLS | Use an `https://` endpoint. The in-cluster SeaweedFS from `docker-compose.yml` is for development only. |

### 3.5 Secrets

These values never go into git or into the ConfigMap. Create them with `kubectl` (step 4.4), or
better, sync them from a secret manager with External Secrets Operator or Sealed Secrets.

| Secret | Key | Value |
| --- | --- | --- |
| `oa-api-secrets` | `DATABASE_URL` | `postgresql+psycopg://oa_app:<pw>@<host>:5432/oa?sslmode=verify-full&connect_timeout=5` |
| | `PII_DATABASE_URL` | The same with `oa_pii`. Leave it out to turn off the identity endpoints. |
| | `S3_ACCESS_KEY`, `S3_SECRET_KEY` | The bucket-scoped key from 3.4. |
| | `DOCUMENT_MASTER_KEY` | 32 random bytes, base64-encoded. **Losing it makes every stored document unreadable.** |
| `oa-migrate-secrets` | `MIGRATION_DATABASE_URL` | `postgresql://<owner>:<pw>@<host>:5432/oa?sslmode=verify-full` |
| | `OA_APP_PASSWORD`, `OA_PII_PASSWORD` | The passwords `migrate.py` sets on the two roles. They must match the URLs above. |

**The master key:**

- Generate it once:

  ```bash
  python3 -c "import os, base64; print(base64.b64encode(os.urandom(32)).decode())"
  ```

- Store it in your secret manager and in a separate offline backup, for example a sealed
  envelope with the chairman or a password manager owned by the association.
- The database and object-storage backups are useless without it.
- There is no key rotation tool yet ([section 7.5](#75-master-key)).

**Database TLS with your own CA:** `sslmode=verify-full` needs the server's CA. Mount it from a
Secret into each container at, for example, `/etc/oa/db-ca.crt`, and add
`&sslrootcert=/etc/oa/db-ca.crt` to the URLs. Managed services document where to get their CA.

### 3.6 Identity provider

You need one if you use option B in [section 2](#2-authentication-must-be-solved-first), and you
will need it for option A. It is any OpenID Connect provider, such as Microsoft Entra ID,
Keycloak or Google Workspace. Its group or role claims must map to `administrator`, `board`,
`auditor` and `owner`.

## 4. Step by step

The commands use these variables. Set them once:

```bash
export REGISTRY=registry.example.dk/oa          # your registry
export TAG=$(git rev-parse --short HEAD)         # one tag per commit
export NS=oa
cd "$(git rev-parse --show-toplevel)"            # the repository root
```

### 4.1 Build, scan and push the image

```bash
docker buildx build -f database/Dockerfile \
  --platform linux/amd64 \
  -t "$REGISTRY/oa-api:$TAG" --push .
```

- The build has two stages. Python dependencies and `pyabf[docs]` are installed into a virtualenv
  in a build stage. The final stage is `python:3.13-slim-trixie` with only Pango, HarfBuzz, fonts
  and the virtualenv.
- It runs as uid 10001.
- Its default command starts uvicorn on port 8000. The same image runs the jobs:
  `python db/migrate.py` and `python -m app.retention`.

**Recommended:**

- **Scan the image**, for example `trivy image "$REGISTRY/oa-api:$TAG"`. Rebuild regularly to
  pick up Debian and Python security fixes; the base tag moves with them.
- **Pin by digest in production.** Take the digest from the push output or
  `docker buildx imagetools inspect`, and use `digest:` in the overlay instead of `newTag:`.
- **Generate an SBOM** (`docker buildx build --sbom=true ...`) if your organisation tracks them.

### 4.2 Prepare PostgreSQL

On a new server, create the database and an owner account. For example, as the admin user:

```sql
CREATE ROLE oa_owner LOGIN PASSWORD '<strong password>' CREATEROLE;
CREATE DATABASE oa OWNER oa_owner;
```

On managed services, either use the admin user as the owner, or grant the new owner what the
service allows. Creating `btree_gist` may need the admin user once:

```sql
\c oa
CREATE EXTENSION IF NOT EXISTS btree_gist;
```

The rest (schemas, tables, roles and grants) is done by the migration Job in step 4.6.

**Moving an existing database** that was set up by hand with `psql` (as in the README):
`migrate.py` sees that the schema exists and records it as applied without changing it. It then
runs the migrations, which are all safe to run twice, and records them.

### 4.3 Prepare object storage

Create the bucket and a key limited to it (3.4). For example, with the AWS CLI against any
S3-compatible endpoint:

```bash
aws --endpoint-url https://s3.example.dk s3api create-bucket --bucket oa-documents
```

### 4.4 Create the namespace and the secrets

```bash
kubectl create namespace "$NS" --dry-run=client -o yaml | kubectl apply -f -
kubectl label namespace "$NS" pod-security.kubernetes.io/enforce=restricted --overwrite
```

Write the values to two files outside the repository, with `chmod 600`:

```bash
# ~/oa-secrets/api.env
DATABASE_URL=postgresql+psycopg://oa_app:...@db.example.dk:5432/oa?sslmode=verify-full&connect_timeout=5
PII_DATABASE_URL=postgresql+psycopg://oa_pii:...@db.example.dk:5432/oa?sslmode=verify-full&connect_timeout=5
S3_ACCESS_KEY=...
S3_SECRET_KEY=...
DOCUMENT_MASTER_KEY=...

# ~/oa-secrets/migrate.env
MIGRATION_DATABASE_URL=postgresql://oa_owner:...@db.example.dk:5432/oa?sslmode=verify-full
OA_APP_PASSWORD=...
OA_PII_PASSWORD=...
```

Then create the secrets:

```bash
kubectl -n "$NS" create secret generic oa-api-secrets --from-env-file="$HOME/oa-secrets/api.env" \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n "$NS" create secret generic oa-migrate-secrets --from-env-file="$HOME/oa-secrets/migrate.env" \
  --dry-run=client -o yaml | kubectl apply -f -
```

Notes:

- **Prefer a secret manager.** With External Secrets Operator, two `ExternalSecret` resources
  with these names and keys replace the commands above.
- **Rotating keys or passwords:** change the secret, then `kubectl -n oa rollout restart
  deployment/oa-api`. Pods read secrets only at start-up. Role passwords are changed by the next
  migration run.

### 4.5 Configure the overlay

Copy `database/deploy/kubernetes/overlays/production` to one folder per environment (for
example `overlays/test`). In each copy, change the values marked `CHANGE`:

| File | Setting |
| --- | --- |
| `kustomization.yaml` | `images[].newName` / `newTag` (or `digest`); `S3_ENDPOINT_URL`, `S3_BUCKET` and `S3_REGION` in the ConfigMap. |
| `migrate/kustomization.yaml` | The same image as above. The test `tests/test_manifests.py` checks that the two match. |
| `httproute.yaml` | The Gateway (`parentRefs`) and the host name. Or use `ingress.example.yaml` instead, and list it in `kustomization.yaml`. |
| `../../base/networkpolicy.yaml` | The namespace of your gateway or Ingress controller (`gateway-system`); the port of an in-cluster object store. Narrow the PostgreSQL rule to your database's address with an `ipBlock` or `namespaceSelector`. |
| ConfigMap `ACTOR_HEADERS_TRUSTED` | `0` (default). Set it to `1` only with option B in [section 2](#2-authentication-must-be-solved-first), by adding `- ACTOR_HEADERS_TRUSTED=1` to the overlay's `configMapGenerator`. |

To review the result:

```bash
kubectl kustomize database/deploy/kubernetes/overlays/production | less
```

### 4.6 Run the migration

Run it at every deploy, before the API. Then check its log:

```bash
K=database/deploy/kubernetes/overlays/production
kubectl -n "$NS" delete job oa-migrate --ignore-not-found     # Jobs cannot be updated in place
kubectl apply -k "$K/migrate"
kubectl -n "$NS" wait --for=condition=complete job/oa-migrate --timeout=10m
kubectl -n "$NS" logs job/oa-migrate
```

On a new database, the log shows:

```
apply schema.sql
apply migrations/0002_documents.sql
apply migrations/0003_vat_and_valuation.sql
apply migrations/0004_document_storage.sql
apply roles.sql
password set for oa_app
password set for oa_pii
done: 4 file(s) applied
```

What the script does:

- It takes a PostgreSQL advisory lock, so two runs never overlap.
- It records each file and its SHA-256 in `oa_meta.applied_migration`, and runs each migration in
  one transaction.
- It stops if a migration that was already applied has changed since. Never edit an applied
  migration; add a new file.

If the Job fails, read `kubectl -n oa logs job/oa-migrate`, fix the cause, and run this step
again. Don't deploy the API until it has succeeded.

### 4.7 Deploy the API

```bash
kubectl apply -k "$K"
kubectl -n "$NS" rollout status deployment/oa-api --timeout=5m
```

The Deployment uses `maxUnavailable: 0`: a new pod must pass `/health/ready` (database
reachable) before an old pod stops. Each pod sleeps 5 seconds in `preStop` so the gateway stops
sending it traffic first. Then uvicorn finishes open requests, waiting at most 20 seconds.

## 5. Checking the deployment

| # | Check | Expected |
| --- | --- | --- |
| 1 | `kubectl -n oa get pods,svc,hpa,pdb,cronjob` | 2 `oa-api` pods `Running` and `1/1 READY`; the HPA shows CPU usage. If it shows `<unknown>`, metrics-server is missing. |
| 2 | `kubectl -n oa port-forward svc/oa-api 8080:80`, then `curl localhost:8080/health/ready` | `{"status":"ok"}`. A 503 means the database is unreachable: check `DATABASE_URL`, TLS and the egress policy. |
| 3 | `curl https://api.oa.example.dk/health` | `{"status":"ok"}` through the gateway, with a valid certificate. |
| 4 | Upload, download and generate (below), as a board user through the gateway | 201, the same bytes back, and a PDF. |
| 5 | `kubectl -n oa create job --from=cronjob/oa-retention oa-retention-check`, then `kubectl -n oa logs job/oa-retention-check` | `{"deleted": [], "access_log_entries_pruned": 0}` or similar; exit 0. Delete the job afterwards. |
| 6 | **Forged headers** from outside: `curl -H 'X-Actor-Id: x' -H 'X-Actor-Role: administrator' https://api.oa.example.dk/documents?association_id=1` without logging in | Rejected by the gateway (401, 403 or a redirect to login). **Never 200.** |
| 7 | **Direct access** from another namespace: `kubectl run -n default tmp --rm -it --image=curlimages/curl -- curl -m 5 http://oa-api.oa/health` | A timeout: the NetworkPolicy blocks it. If you get an answer, your CNI does not enforce NetworkPolicy. |
| 8 | `kubectl -n oa get events --field-selector type=Warning` | Nothing about probes, OOM kills or Pod Security. |

For check 4, run this from a machine whose requests pass through the gateway as a logged-in board
user. Add your gateway's session cookie or token to each `curl`.

```bash
curl -F association_id=1 -F kind=invoice -F title="Test" -F issued_date=2026-01-15 \
     -F file=@test.pdf https://api.oa.example.dk/documents
curl -o copy.pdf https://api.oa.example.dk/documents/1/content && cmp test.pdf copy.pdf
curl -o notice.pdf -X POST 'https://api.oa.example.dk/generate/render?format=pdf' \
     -H 'content-type: application/json' -d '{"kind": "notice", "data": {"title": "Test", "body": "ok"}}'
```

## 6. Upgrades and rollback

**Upgrade:** build and push a new tag (4.1), set it in both overlay files (4.5), run the
migration (4.6), then deploy (4.7).

**Migrations only move forward.** They add tables, columns and constraints. The previous image
keeps working against the upgraded schema as long as a migration only adds things, which is true
of every migration so far.

- **Roll back the API:** `kubectl -n oa rollout undo deployment/oa-api`, or set the previous tag
  and `kubectl apply -k`.
- **A migration that removes or renames something:** deploy it in two releases. First release:
  code that works with both the old and the new schema. Second release: the migration.
- **Rolling back the database itself:** restore from a backup (7.4). Plan for it to take time.

**Changing configuration:** edit the overlay and `kubectl apply -k`. The ConfigMap's name
changes with its content, so the pods restart by themselves. After changing a Secret, run
`kubectl rollout restart deployment/oa-api`.

## 7. Operations

### 7.1 Scaling and database connections

- **The HPA** scales between 2 and 4 replicas at 70 % CPU. PDF rendering is the CPU-heavy part.
- **Connections:** each replica can hold 20 database connections. Before raising `maxReplicas`,
  check `max_connections` (3.3), or lower `DB_POOL_SIZE` and `DB_MAX_OVERFLOW` in the ConfigMap.
  If pods log `QueuePool limit ... reached`, a pod's pool is too small for its concurrency.
- **Uvicorn runs one process per pod.** Synchronous endpoints run in its thread pool. Scale with
  replicas, not with more workers per pod.

### 7.2 Logs

- **Where they go:** uvicorn writes one access-log line per request to stdout, with the method,
  path and status. Collect them with your cluster's log pipeline.
- **No names or contents:** paths contain ids, never names. The API never logs document text or
  search words.
- **Keep them briefly:** access logs and the `oa.document_access_log` table are personal data
  under GDPR. Keep logs for a limited time (for example 90 days), in the EU.
- **Who opened what** is in `GET /documents/{id}/access-log`, not in the container logs.

### 7.3 Monitoring and alerts

The API has no metrics endpoint. Alert on these cluster signals (from kube-state-metrics or your
provider's monitoring):

- `oa-api` replicas available < 2 for more than 5 minutes;
- pods restarting (liveness failures, `OOMKilled`);
- readiness failing (database unreachable);
- the `oa-retention` CronJob failing, or not succeeding for more than 48 hours;
- the `oa-migrate` Job failing;
- 5xx rate at the gateway;
- database connections near `max_connections`, and database disk use.

### 7.4 Backups and restore

A full restore needs all three of the following.

| What | How | Keep |
| --- | --- | --- |
| PostgreSQL | Point-in-time recovery (managed service or CloudNativePG with object-storage backups), encrypted | For example 35 days |
| Object storage | Versioning with expiry of noncurrent versions, or replication to a second bucket in the EU | The same period |
| `DOCUMENT_MASTER_KEY` | Secret manager **and** an offline copy kept elsewhere | As long as any document exists |

**After a restore:**

- Run the retention job again (`kubectl create job --from=cronjob/oa-retention ...`).
- Repeat any erasures made since the backup was taken ([GDPR.md](GDPR.md), item 4).

**Test a restore** into a separate namespace and database at least once a year.

### 7.5 Master key

- **Each document records which key wrapped it** (`key_id`, from `DOCUMENT_MASTER_KEY_ID`).
- **No re-wrap tool exists yet** ([GDPR.md](GDPR.md), item 3). Until one does, you cannot rotate
  the master key without losing access to the existing documents. Keep the key secret and backed
  up.
- **If the key leaks:** the documents stay protected as long as the object store and the
  database don't also leak. Write the re-wrap job before rotating.

### 7.6 Retention job

- **Schedule:** daily at 03:17 Europe/Copenhagen (`base/cronjob-retention.yaml`).
- **What it does:** deletes documents whose `retention_until` has passed, unless they are on legal
  hold, from both the object store and the database. It also prunes the access log after
  `ACCESS_LOG_RETENTION_DAYS`.
- **Missed runs:** `concurrencyPolicy: Forbid` and `startingDeadlineSeconds: 3600` mean a missed
  run is skipped, not doubled.

## 8. Security checklist

Before real data goes in:

- [ ] Authentication solved ([section 2](#2-authentication-must-be-solved-first)); checks 6 and 7
      pass.
- [ ] `ACTOR_HEADERS_TRUSTED=0`, or `1` only behind the authenticating gateway.
- [ ] TLS at the gateway; `sslmode=verify-full` to PostgreSQL; `https://` to object storage.
- [ ] The namespace enforces the Pod Security `restricted` profile. The pods already comply:
      non-root uid 10001, read-only root filesystem, no capabilities, `RuntimeDefault` seccomp,
      no service-account token.
- [ ] NetworkPolicies are enforced, and egress is narrowed to your database and object store.
- [ ] Secrets come from a secret manager. Encryption of Secrets at rest is enabled in the
      cluster (etcd).
- [ ] The master key is backed up offline, separately from the database backups.
- [ ] The image is pinned by digest, scanned, and rebuilt regularly.
- [ ] Kubernetes RBAC: only the people who run the system can read Secrets in the `oa` namespace
      or `exec` into its pods.
- [ ] Database, object storage, backups and logs are all in the EU/EEA, with data processing
      agreements ([GDPR.md](GDPR.md), item 7).
- [ ] Upload malware scanning and OCR ([GDPR.md](GDPR.md), items 5 and 6): decided and
      documented.

## 9. Troubleshooting

| Symptom | Likely cause | What to do |
| --- | --- | --- |
| `oa-migrate` fails with `permission denied to create extension "btree_gist"` | The owner may not create extensions | Run `CREATE EXTENSION btree_gist` once as the admin user (4.2). |
| `oa-migrate` fails with `permission denied to create role` | The owner lacks `CREATEROLE` | Grant it, or create `oa_app` and `oa_pii` once as the admin user. |
| `oa-migrate`: `... changed after it was applied` | An applied migration file was edited | Restore the file from git and put the change in a new migration. |
| `oa-migrate`: `oa.document has N rows stored the old way` | `0004` meets documents from before encryption | Re-upload them through the API, then run it again ([README](../README.md#run-it)). |
| Pods `0/1 READY`, `/health/ready` returns 503 | The API cannot reach the database | Check `DATABASE_URL`, the password (set by the last migration), TLS, the egress NetworkPolicy and `max_connections`. |
| Pods `CrashLoopBackOff` at start-up | Configuration error | `kubectl -n oa logs deploy/oa-api --previous`. |
| Document endpoints return 503 "encryption is not configured" | `DOCUMENT_MASTER_KEY` is missing | Add it to `oa-api-secrets`, then restart the deployment. |
| Document endpoints return 500, with a `botocore` error such as `AccessDenied` or `NoSuchBucket` in `kubectl logs` | The S3 key, bucket or endpoint is wrong. The store is first contacted at the first document request, not at start-up. | Check the `S3_*` settings and the key's permissions (3.4). |
| Document endpoints return 501 | `ACTOR_HEADERS_TRUSTED=0` and no login in the API | Expected until section 2 is solved. |
| Identity endpoints return 503 | `PII_DATABASE_URL` is not set | Expected, if you have chosen to turn them off. |
| `/generate/...?format=pdf` returns 501 "No PDF backend available" | A broken image (Pango missing) | Rebuild from `database/Dockerfile`. CI renders a PDF from the image on every push. |
| Pods `OOMKilled` | Large uploads or many PDFs at once | Raise the memory limit, or lower `MAX_UPLOAD_MB`. |
| Uploads fail at the gateway with 413 | The gateway's body-size limit is under 25 MB | Raise it in your gateway or Ingress controller. |
| HPA `<unknown>` | metrics-server is missing | Install it, or accept a fixed 2 replicas. |
| Pod creation is rejected by Pod Security | A changed manifest broke the `restricted` profile | Compare it with `base/`; `tests/test_manifests.py` checks this. |

## 10. Configuration reference

All settings are environment variables (`app/config.py`, `app/db.py`).

| Variable | Where | Default | Meaning |
| --- | --- | --- | --- |
| `DATABASE_URL` | Secret | — | `oa_app` connection (`postgresql+psycopg://...`). |
| `PII_DATABASE_URL` | Secret | unset | `oa_pii` connection. Unset turns off the identity endpoints. |
| `DB_POOL_SIZE` | ConfigMap | `5` | Connections kept open per engine and pod. |
| `DB_MAX_OVERFLOW` | ConfigMap | `5` | Extra connections per engine and pod under load. |
| `STORAGE_BACKEND` | ConfigMap | `s3` | `s3`, or `local` (development only; not shared between pods). |
| `S3_ENDPOINT_URL` | ConfigMap | unset (AWS) | Endpoint of an S3-compatible store. |
| `S3_BUCKET` | ConfigMap | `oa-documents` | Bucket name. |
| `S3_REGION` | ConfigMap | `eu-central-1` | Region. |
| `S3_ACCESS_KEY`, `S3_SECRET_KEY` | Secret | — | Bucket-scoped key. |
| `DOCUMENT_MASTER_KEY` | Secret | — | Base64 of 32 bytes; wraps each document's key. |
| `DOCUMENT_MASTER_KEY_ID` | ConfigMap | `k1` | Recorded with each document; change it only with a re-wrap job. |
| `MAX_UPLOAD_MB` | ConfigMap | `25` | Largest upload. |
| `ACCESS_LOG_RETENTION_DAYS` | ConfigMap | `730` | Access-log entries older than this are pruned by the retention job. |
| `ACTOR_HEADERS_TRUSTED` | ConfigMap | `0` | `1` trusts the `X-Actor-*` headers (section 2). |
| `MIGRATION_DATABASE_URL` | Migrate secret | — | Owner connection for `db/migrate.py`. |
| `OA_APP_PASSWORD`, `OA_PII_PASSWORD` | Migrate secret | unset | Role passwords set by `db/migrate.py`. Unset leaves them unchanged. |

## 11. What has been tested

What was tested, and how:

- **The image**, built from `database/Dockerfile` and run with Docker against PostgreSQL 16 and
  SeaweedFS (S3), with the same restrictions as the manifests: uid 10001, read-only root
  filesystem, writable `/tmp` only, all capabilities dropped, `no-new-privileges`. These worked:
  - migration of a new database, and a second run that changed nothing;
  - the API as `oa_app` and `oa_pii`;
  - PDF upload, then download through S3 with encryption (bytes identical);
  - PDF rendering;
  - the identity store;
  - the retention job;
  - readiness 503 while the database was stopped and 200 after it restarted;
  - a clean shutdown on SIGTERM.
- **Load**, with 10 PDF renders at once: about 5 PDFs per second, 250 MiB peak. 20 parallel list
  requests: about 160 per second, p95 195 ms.
- **CI** (`.github/workflows/ci.yml`, job `image`) builds the image, migrates twice, starts the
  API with a read-only root filesystem and renders a PDF, on every push.
- **The migration runner and health endpoints** are covered by `database/tests/test_deploy.py`.
  It tests: a new database, adopting a database set up by hand, a changed migration, rollback of
  a failed migration, and grants.
- **The manifests** pass schema validation for Kubernetes 1.30 and 1.34
  (`kubernetes-validate --strict`). `database/tests/test_manifests.py` checks that references
  resolve, that both overlays use the same image, and that every pod meets the `restricted`
  profile.

What has not been tested:

- **A live cluster:** the Gateway, NetworkPolicy enforcement, HPA scaling and Pod Security
  admission depend on your cluster. Run the checks in [section 5](#5-checking-the-deployment).
- **The final image on its real base:** the test build used an Ubuntu 24.04 base with
  Python 3.12 in place of `python:3.13-slim-trixie`, because the Debian mirrors were not
  reachable from the test environment. It used the same package names, the same Dockerfile and
  the same commands. The CI job `image` builds on the real Debian base on every push, so the
  first CI run on GitHub is also the first build of the final image.
