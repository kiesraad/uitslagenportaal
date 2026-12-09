## Deploy configuration

This file gives an overview on how to deploy the application to a Kubernetes (k8s) cluster, either locally or a managed one.

The directory ./k8s-config/ contains all the configuration necessary: the `application` Helm chart, the
`service-accounts` chart, the `monitoring` chart, the optional `mlops` chart, and values files for the one-time infra setup.

Commands in this file have to be run from ./k8s-config/.

> [!WARNING]
> Always check on which kubectl context you're running commands!
> Use `kubectl config get-contexts` and check which one is marked as current.
> Switch using `kubectl config use-context [context-name]`

### Helm chart

The application chart is divided into several yaml files, see ./k8s-config/application/templates.

- `00-config.yaml`: The `ConfigMap` with generic configuration values.
- `01-gateway.yaml`: The Gateway config incl. which ports to use and the cert-manager `Issuer` configuration.
- `02-httproute.yaml`: The route definition for `/api` and `/`, including a redirect from http -> https and the traefik middleware config.
- `03-frontend.yaml`: Frontend deployment and service.
- `04-backend.yaml`: Backend deployment and service, incl. an init job which runs the migrations.
- `05-celery.yaml`: Celery and Celery beat deployments.
- `06-monitoring.yaml`: The `ServiceMonitor`s for the backend and the exporters, and the `PrometheusRule` with the
  application's alerts (only with `monitoring.enabled`).
- `07-exporters.yaml`: Prometheus exporters for PostgreSQL, Redis and Celery (only with `monitoring.enabled`).
- `08-scraper-worker.yaml`: The Celery worker for the PV scraper's `scraper` queue, in the Playwright worker image (only with
  `scraper.enabled`).
- `09-ocr-worker.yaml`: The Celery worker for the `ocr` queue (PV classification with Tesseract), in the backend image.
- `99-services.yaml`: Several `StatefulSet`s for PostgreSQL/Redis/Object storage services (local deployments only).

There is one main `values.yaml` file, and a file per environment. Each environment file overrides certain values for the
environment's deployments. Helm reads `values.yaml` itself as the chart's defaults, so only the environment file is
passed on the command line.

Every command below writes the namespace as `uitslagenportaal-[env]`; substitute the environment you are deploying to,
`uitslagenportaal-dev` for the one CD deploys. The manifests take their namespace from the release, so the `-n` flag is
the only thing that decides where they land.

### One-time infra setup

To set up the infrastructure for the cluster, it needs to be done only once.
That's why the values-files are not part of the chart.

1. Install the Gateway API (for provider-independent routing):
   ```bash
   kubectl apply -f https://github.com/kubernetes-sigs/gateway-api/releases/download/v1.6.1/standard-install.yaml
   ```

2. Add the chart repos:
   ```bash
   helm repo add traefik  https://traefik.github.io/charts
   helm repo add jetstack https://charts.jetstack.io
   helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
   helm repo add grafana https://grafana.github.io/helm-charts
   helm repo update
   ```

3. Install the monitoring stack. Traefik and cert-manager depend on the `monitoring.coreos.com` CRDs.
   Create the namespace, the Loki secret and the Bugsink secret first (see the Secrets section below), then:
   ```bash
   helm dependency build monitoring
   kubectl create namespace monitoring
   helm upgrade --install monitoring monitoring -n monitoring --wait --timeout 15m
   ```
   On the cluster of the non-production environments, add `-f monitoring/values-staging.yaml`: it lets
   `KubeMemoryOvercommit` tolerate requests that won't fit while a node is down.
   For local deploys, skip the Loki secret, create the minimal Bugsink secret instead of the full one, and add
   `-f monitoring/values-local.yaml`. The chart refuses that file
   on a Scaleway cluster, where it would move Loki's logs off object storage.

4. Install Traefik as an ingress controller and Gateway API implementation:
   ```bash
   helm upgrade --install traefik traefik/traefik --version 41.4.0 -n traefik --create-namespace -f infra/traefik-values.yaml --wait --timeout 10m
   ```

5. Install cert-manager to issue the TLS certificates:
   ```bash
   helm upgrade --install cert-manager jetstack/cert-manager --version v1.21.1 -n cert-manager --create-namespace -f infra/cert-manager-values.yaml --wait --timeout 10m
   ```

### Monitoring

Installed in step 3 above: metrics, logs and alert rules for the whole cluster.

> [!NOTE]
> Alertmanager mails alerts of severity `warning` and `critical`, once the `alertmanager-config` secret
> exists (see the Secrets section below). Without it alerts are grouped and visible in its UI and
> **sent to nobody**. The chart's `Watchdog` alert is switched off until there is a dead man's switch
> to send it to.

#### Reaching the monitoring UIs

Port-forwarding only: nothing in the `monitoring` namespace has a hostname, a certificate or a route through the
Gateway. One forward covers all of it.

```bash
kubectl -n monitoring port-forward svc/monitoring-proxy 9090:80
```

<http://localhost:9090> lists the services and links to each: `/grafana`, `/prometheus`,
`/alertmanager` and `/bugsink`. Port 9090 rather than 8080 because `docker compose` publishes the application stack on 8080, and
wanting monitoring while that is running is exactly when the two would collide.

Grafana's login is `admin`, with a password the chart generates on first install:

```bash
kubectl -n monitoring get secret grafana-admin -o jsonpath='{.data.admin-password}' | base64 -d
```

Bugsink's login is the `CREATE_SUPERUSER` pair from the `bugsink-creds` secret:

```bash
kubectl -n monitoring get secret bugsink-creds -o jsonpath='{.data.CREATE_SUPERUSER}' | base64 -d
```

#### Error tracking

Bugsink builds each project's DSN from its `BASE_URL`, the port-forwarded address, which pods cannot reach. Give an
application in the cluster the DSN with the Service in place of `localhost:9090/bugsink`:

```
http://<key>@bugsink.monitoring.svc.cluster.local:8000/<project-id>
```

Bugsink authenticates events on the key and project ID; the Service's name is in the `ALLOWED_HOSTS` the chart sets.

To receive error emails at your own address, invite yourself to the Single Team in the Bugsink UI. 

#### Logs

The backend and Celery pods log one JSON object per line (`LOG_FORMAT=json`, set in `backend/prod.dockerfile`), and
so does the frontend's access log (`frontend/server.js`), with the same keys. Alloy turns each into
a line holding just the message (and traceback), with the other fields (`level`, `logger`, `process`, and for requests
`method`, `path`, `status`, `duration_ms`) as structured metadata. Successful probes are not logged: requests to
`/healthz/` and `/metrics` on the backend, and the kubelet's on the frontend.

Filter on those fields directly, without `| json`:

```logql
{app="uitslagenportaal-backend"} | status >= 500
```

For columns, switch Explore's result from Logs to Table and pick the fields to show, or open the **Requests**
dashboard: backend and frontend requests by status, duration percentiles, one request table for both and the errors,
filterable by namespace, container, status and path. The **Celery** dashboard shows task runs by outcome, their runtime,
what beat sent (a gap means beat is down), a table of task runs and the worker and beat logs. Celery's task lines add
`task`, `task_id` and `runtime` (seconds) to the fields above.

The **Postgres** dashboard reads the postgres-exporter: connections, transactions, rows, locks, temporary files and a
table of sizes, dead rows and autovacuum runs. Connections count the whole managed instance, which the environments
share; everything else is the selected database. The exporter's `database` and `wal` collectors are off, because the
application's role cannot read them on the managed instance, so database sizes come from the per-table metrics.

Dashboards live in `monitoring/dashboards/` and are loaded by Grafana's sidecar; changes made in the Grafana UI are lost
on the next upgrade, so export them back to that directory.

For plain-text lines while reading `kubectl logs` by hand, set `LOG_FORMAT=simple` on the deployment.

### Secrets

Several secrets are needed to configure the services in the Chart.
Some secrets are automatically configured when deploying locally because they are based on the locally deployed services.
In production, however, it's required to set these to the values to the managed services credentials.

If the namespace does not exist yet, create it: `kubectl create namespace uitslagenportaal-[env]`.

> [!NOTE]
> Replace `\` with `` ` `` when running commands in Powershell

**DB**

```bash
kubectl -n uitslagenportaal-[env] create secret generic db-creds \
  --from-literal=DB_HOST=0.0.0.0 \
  --from-literal=DB_PORT=5432 \
  --from-literal=DB_USER=uitslagenportaal \
  --from-literal=DB_NAME='rdb' \
  --from-literal=DB_PASSWORD='<db-password>' \
  --from-file=DB_CA_CERT=rdb-rdb-uitslagenportaal.pem
```

**Redis**

```bash
kubectl -n uitslagenportaal-[env] create secret generic redis-creds \
  --from-literal=REDIS_HOST=''  \
  --from-literal=REDIS_PORT=6379  \
  --from-literal=REDIS_USER=''  \
  --from-literal=REDIS_PASSWORD='' \
  --from-file=REDIS_CA_CERT=redis-redis-uitslagenportaal.pem
```

Environments that share a Redis each need their own `redis.db` in their values file. Don't put `REDIS_DB` in this
secret: it overrides the ConfigMap for the application but not for celery-exporter, which then watches another
environment's broker.


**Object storage**

```bash
kubectl -n uitslagenportaal-[env] create secret generic s3-creds \
  --from-literal=S3_BUCKET_NAME='uitslagenportaal-[env]'  \
  --from-literal=S3_ACCESS_KEY=''  \
  --from-literal=S3_SECRET_KEY=''  \
  --from-literal=S3_ADDRESSING_STYLE='virtual'  \
  --from-literal=S3_ENDPOINT_URL='https://s3.nl-ams.scw.cloud'  \
  --from-literal=S3_PUBLIC_DOMAIN='uitslagenportaal-[env].s3.nl-ams.scw.cloud'  \
  --from-literal=S3_URL_PROTOCOL='https:'  \
  --from-literal=PV_IMPORT_BUCKET='uitslagenportaal-pvs-[env]'
```

`PV_IMPORT_BUCKET` is the bucket the PV import reads and the PV scraper writes to. S3_ACCESS_KEY/S3_SECRET_KEY should 
have access to this bucket as well, make sure the configured policy allows this. 

**Application secrets**

> [!NOTE]
> Note: Changing the SECRET_KEY will invalidate all hashed data! Don't recreate it in production.

```bash
kubectl -n uitslagenportaal-[env] create secret generic uitslagenportaal-secrets \
  --from-literal=SECRET_KEY="$(openssl rand -base64 48)" \
  --from-literal=BUGSINK_DSN="" \
  --from-literal=TECHNICAL_ISSUE_EMAIL=""
```

**Importer secrets**

```bash
kubectl -n uitslagenportaal-[env] create secret generic importer-creds \
  --from-literal=GITHUB_TOKEN="" \
  --from-literal=GITHUB_INGRESS_REPO=""
```

**Monitoring**

In the `monitoring` namespace rather than an environment's, because the stack is installed once for the cluster. Create
the namespace first: `kubectl create namespace monitoring`. Grafana's admin secret is generated by the chart; Loki's
object storage credentials, Alertmanager's configuration and Bugsink's credentials are created by hand. A local deploy
needs only a minimal Bugsink secret.

```bash
kubectl -n monitoring create secret generic loki-s3-creds \
  --from-literal=LOKI_S3_BUCKET='' \
  --from-literal=AWS_ACCESS_KEY_ID='' \
  --from-literal=AWS_SECRET_ACCESS_KEY=''
```

Loki needs a bucket of its own, separate from the application's: its retention differs and log chunks should not share a
bucket with election documents. Create it before installing the chart; Loki does not create it.

> [!NOTE]
> Use `--from-literal` for the Loki secret, never `--from-file`. A file written by an editor carries a
> trailing newline, and a credential with a newline in it fails in ways that do not look like a
> credential problem.

Alertmanager's whole configuration is a secret, because it holds the SMTP host, account and recipients. Copy the
template, fill it in and create the secret from it; `monitoring/alertmanager.yaml` is ignored by git.

```bash
cp monitoring/alertmanager.example.yaml monitoring/alertmanager.yaml
kubectl -n monitoring create secret generic alertmanager-config --save-config \
  --from-file=alertmanager.yaml=monitoring/alertmanager.yaml
```

To change it later, edit the file and replace the secret; Alertmanager reloads it without a restart:

```bash
kubectl -n monitoring create secret generic alertmanager-config \
  --from-file=alertmanager.yaml=monitoring/alertmanager.yaml \
  --dry-run=client -o yaml | kubectl apply -f -
```

Bugsink needs the database URL, a secret key, email credentials and the login. Give it a database and user of its own on
the managed Postgres instance, not the application's:

```bash
kubectl -n monitoring create secret generic bugsink-creds \
  --from-literal=DATABASE_URL="postgresql://user:password@host:port/database_name" \
  --from-literal=SECRET_KEY="$(openssl rand -base64 48)" \
  --from-literal=EMAIL_HOST="smtp.tem.scaleway.com" \
  --from-literal=EMAIL_PORT="2587" \
  --from-literal=EMAIL_USE_TLS="True" \
  --from-literal=EMAIL_HOST_USER="" \
  --from-literal=EMAIL_HOST_PASSWORD="" \
  --from-literal=DEFAULT_FROM_EMAIL="" \
  --from-literal=CREATE_SUPERUSER="email:password"
```

Make sure to not update the SECRET_KEY after deploying the stack.

On a local cluster, the secret key and the login are enough. Without `DATABASE_URL`, Bugsink keeps its data in SQLite
inside the container, which is lost on every restart, like the local logs:

```bash
kubectl -n monitoring create secret generic bugsink-creds \
  --from-literal=SECRET_KEY="$(openssl rand -base64 48)" \
  --from-literal=CREATE_SUPERUSER="admin@localhost:admin"
```

**MLflow**

In the `mlops` namespace, for the optional MLOps chart (see below). Create the namespace first:
`kubectl create namespace mlops`. Most keys are the environment variables libpq and boto3 read; `ca.crt` is mounted as
a file and `MLFLOW_S3_BUCKET` is filled into the server's arguments. Use the private
endpoint, the user that owns the `mlflow` database (not the application's) and the RDB's CA certificate, as for
`db-creds`. `verify-full` would fail: the certificate names the public endpoint, not the private one.
`PGSSLROOTCERT` is where the chart mounts `ca.crt`:

```bash
kubectl -n mlops create secret generic mlflow-db-creds \
  --from-literal=PGHOST='<private endpoint>' \
  --from-literal=PGUSER='mlflow' \
  --from-literal=PGPASSWORD='<db-password>' \
  --from-literal=PGSSLMODE='verify-ca' \
  --from-literal=PGSSLROOTCERT='/etc/mlflow/db/ca.crt' \
  --from-file=ca.crt=rdb-rdb-uitslagenportaal.pem

kubectl -n mlops create secret generic mlflow-s3-creds \
  --from-literal=MLFLOW_S3_BUCKET='' \
  --from-literal=AWS_ACCESS_KEY_ID='' \
  --from-literal=AWS_SECRET_ACCESS_KEY=''
```

A missing `MLFLOW_S3_BUCKET` does not stop the server from starting; it fails at the first artefact upload. The pod
reads both secrets only when it starts, so restart it after changing one: `kubectl -n mlops rollout restart deploy/mlflow`.

**Basic authentication**

The whole site sits behind HTTP basic auth, with the credentials in a secret holding
htpasswd lines. Create it before installing the chart: `basicAuth.enabled` is true by
default, and while the secret is missing Traefik fails the route with a 5xx instead of
asking for a password.

```bash
kubectl -n uitslagenportaal-[env] create secret generic basic-auth-creds \
  --from-literal=users="$(htpasswd -nbB <user> '<password>')"
```

> [!NOTE]
> Windows has no `htpasswd`; `docker run --rm httpd:2 htpasswd -nbB <user> '<password>'` prints the same line.

Certificate issuance is unaffected: cert-manager attaches its own HTTP-01 route to the
Gateway, and that route carries no auth filter.


### PV scraper

With `scraper.enabled`, the chart runs the scraper worker and beat queues up to
`scraper.dispatchMaxTasks` due sources every 10 minutes; without it, beat queues none. The
scraped files are classified in a separate `celery-ocr` Deployment, configured under `ocr.*`. See
[pv-scraper.md](pv-scraper.md) for what it does. Before enabling it in an environment:

1. Create the PV bucket named in `PV_IMPORT_BUCKET` in the `s3-creds` secret (see Secrets above).
2. Upload the list of authorities to `pv_scraper/authorities.json` in the application's bucket, then seed the sources:
   ```bash
   kubectl -n uitslagenportaal-[env] exec deploy/uitslagenportaal-backend -- python manage.py import_scrape_sources
   ```

### MLOps chart

The `mlops` chart contains the MLflow server, which tracks experiments and stores the resulting artefacts.
It can be deployed optionally to a cluster of choice, once, in the `mlops` namespace.

The run metadata lives in an `mlflow` database on the managed Postgres instance. The artefacts live in their own S3
bucket, under `mlflow/`, uploaded through the server (`--serve-artifacts`). The database moves with a `pg_dump` and
`pg_restore`. The runs record `mlflow-artifacts:/` URIs rather than bucket paths, so the bucket can move without
touching the database.

1. Create the `mlflow` database and a user that owns it on the managed Postgres instance, and a bucket with a key of
   its own, so MLflow cannot write to the application's files.
2. Create the namespace and the `mlflow-db-creds` and `mlflow-s3-creds` secrets (see the Secrets section above).
3. Get the dependent charts and install:
   ```bash
   helm repo add community-charts https://community-charts.github.io/helm-charts
   helm dependency build mlops
   helm upgrade --install mlops mlops -n mlops --wait --timeout 10m
   ```

The chart version pins the MLflow version, and the `db-migration` init container in `mlops/values.yaml` names the same
image: bump both together. A new MLflow version migrates the database on the next start, and that migration
does not roll back: take a `pg_dump` first.

The chart also holds the `mlflow-forwarder` service account, which may read the pods in the namespace and
port-forward to them and do nothing else, for a training instance to reach MLflow without your laptop; see the step
"Reach MLflow" in [pv-ocr.md](pv-ocr.md#training-on-a-scaleway-gpu-instance).

There is no route or authentication; reach the UI and the tracking API with a port-forward, and point clients at it
with `MLFLOW_TRACKING_URI=http://localhost:5005`:

```bash
kubectl -n mlops port-forward svc/mlflow 5005:80
```

### Automatic deploy

See [the release procedure](release-procedure.md) for how to create releases.

#### Service account

For the CD pipeline we need a service account and store a token for this account in a GitHub secret.

It is a chart of its own rather than part of the application chart, because CD authenticates as this account: managing
its own `Role` would mean granting itself RBAC rights, and with those it could widen its grant to anything in the
namespace. Install it as an administrator, once per environment.

1. Make sure the service account exists or is updated:
   ```bash
   helm upgrade --install uitslagenportaal-service-accounts ./service-accounts -n uitslagenportaal-[env]
   ```
2. Create a token and store it as the `K8S_DEPLOY_TOKEN` secret of the matching GitHub Environment, either by pasting
   the output into GitHub by hand:
   ```bash
   kubectl -n uitslagenportaal-[env] create token uitslagenportaal-deploy --duration=8760h
   ```
   or, with the `gh` CLI installed, by piping it straight in:
   ```bash
   kubectl -n uitslagenportaal-[env] create token uitslagenportaal-deploy --duration=8760h \
     | gh secret set K8S_DEPLOY_TOKEN --repo kiesraad/uitslagenportaal --env [deploy-env-name]
   ```

#### The deployment pipeline

A push to `dev` or `main` trigger the CD pipeline. Once the backend, frontend, Playwright and Helm suites have
all passed and both images are published, the `deploy` job in `branch-ci-cd.yml` upgrades the
release.

The job pins the digests it just built rather than the `:dev` tag in `values-dev.yaml`, so a release records the image
sha it actually ran and `helm rollback` returns to that same image. It
runs with `--rollback-on-failure`, which rolls the manifests back if the rollout fails. Helm cannot undo migrations,
which is why migrations preferably stay backwards-compatible.

It authenticates as the `uitslagenportaal-deploy` service account above, reading these from
the `scaleway-dev` GitHub Environment:

| Kind     | Name                             | Value                                                    |
|----------|----------------------------------|----------------------------------------------------------|
| secret   | `K8S_DEPLOY_TOKEN`               | the service account token                                |
| variable | `K8S_API_SERVER`                 | `clusters[0].cluster.server` from your kubeconfig        |
| variable | `K8S_CA_DATA`                    | `clusters[0].cluster.certificate-authority-data` from it |

#### Watching the token expire

The token from `kubectl create token --duration=8760h` expires, so it needs replacing before it does.
`deploy-token-check.yml` runs on the first of each month and reads the expiry out of the token itself.

Every run writes the expiry date to its job summary. Under 90 days it opens an issue labelled
`renew-deploy-token` and `<environment>`. Adding an environment takes two things: a matrix entry in the workflow naming
it and its namespace, and a `K8S_DEPLOY_TOKEN` secret in the matching GitHub Environment.

### Deploy the Helm chart manually

The Helm chart contains the application-specific configuration.

#### Managed cluster deploy

On a managed Kubernetes cluster at a hosting provider.

1. Run the commands for the one-time infra setup, see above, if not done before.
2. Make sure the secrets are set, see the Secrets section above.
3. Install the helm chart:
   ```bash
   helm upgrade --install uitslagenportaal application -n uitslagenportaal-[env] -f application/values-[env].yaml
   ```

Note this reverts the cluster to whatever `:dev` points at, because it passes none of the
digest overrides CD uses. To keep the running images, read them off the cluster first and
pass them back in:

```bash
kubectl -n uitslagenportaal-[env] get deploy uitslagenportaal-backend \
  -o jsonpath='{.spec.template.spec.containers[0].image}'
```

#### Local deploy

E.g. on a Kubernetes cluster from Docker Desktop or kind

1. Run the commands for the one-time infra setup, see above, if not done before. Install the monitoring chart with
   `-f monitoring/values-local.yaml`: it keeps Loki's logs on its own volume instead of in object storage, and turns
   off mount propagation for node-exporter, which Docker Desktop refuses.
2. Add a hosts value in `C:\Windows\System32\drivers\etc\hosts` or `/etc/hosts`:
   `127.0.0.1  uitslagenportaal.localdev`
3. Set the importer secrets (services secrets are created by `99-services.yaml`).
4. Install the helm chart:
   ```bash
   helm upgrade --install uitslagenportaal application -n uitslagenportaal-local --create-namespace -f application/values-local.yaml
   ```
   Like the monitoring chart, the application chart refuses `values-local.yaml` on a Scaleway cluster.
