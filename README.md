# Geo Search
Main Geo Search service API backend.

## Endpoints
- api/health_check/ - endpoint for checking service health.
- api/health_check/cluster - liveness check without authentication; answers 200 while the process serves requests and never touches postgres or opensearch.
- api/health_check/ready - readiness check without authentication; runs `SELECT 1` on postgres and pings opensearch (2 second timeout), and answers 200 when both respond or 503 naming the one that did not.
- api/notes/ - endpoint for working with Post, Idea, Comment entities.
- api/storage/ - endpoint for working with s3 bucket presigned urls.
- api/opensearch/ - raw proxy to OpenSearch inside the project AWS VPC; admin role only, and read-only (GET) in dev, stage and prod.
- api/swagger/ - endpoint with swagger API documentation (works in all environments except PROD)

## Environment Variables
1. Create a copy of `.env.example` file:
  ```shell
  cp .env.example .env
  ```
2. Environment variables need to be created for the following and formated with spaces to be replaced with _ , ex. DB_NAME=geo_search
https://docs.docker.com/compose/environment-variables/


- CURRENT_ENVIRONMENT - set one of the supported environments:
```
"ci_unit_tests"
"local_unit_tests"
"local_do_not_validate_token"
"local_validate_token"
"local_docker"
"dev"
"stage"
"prod"
```
- AWS_LOAD_BALANCER_URL - load balancer public url; its hostname is added to Django's allowed hosts
- DJANGO_ALLOWED_HOSTS - extra comma-separated hostnames to serve (e.g. a custom domain); `*` is refused in dev, stage and prod
- CORS_ALLOWED_ORIGINS - comma-separated browser origins (e.g. `https://app.example.com`) allowed to call the API in dev, stage and prod; `*` is refused there. Local environments allow any origin
- DJANGO_SECRET_KEY - in dev, stage and prod, the aws secret arn where the secret key is stored; locally, the key itself (optional, a development-only key is used when unset)

In dev, stage and prod the service refuses to start when the secret key is missing or is a `django-insecure-` development key, or when neither AWS_LOAD_BALANCER_URL nor DJANGO_ALLOWED_HOSTS gives a host.
- DB_HOST - postgresql database host
- DB_PORT - postgresql database port
- DB_NAME - postgresql database name
- DB_USERNAME - aws secret arn where database username is stored
- DB_PASSWORD - aws secret arn where database password is stored
- AWS_OPENSEARCH_HOST - opensearch database host; an `https://` host connects over TLS, an `http://` host does not
- AWS_OPENSEARCH_VERIFY_CERTS - verify the opensearch TLS certificate and hostname (default `true`; set `false` only for a self-signed cluster)
- MAX_SEARCHING_SIZE - opensearch page size for searches and paged reads (default `10000`)
- MAX_TERMS_AGGREGATION_SIZE - opensearch terms aggregation size (default `20000`)
- MAX_TERMS_AGGREGATION_CLUSTERS - document ids returned per geo cluster (default `501`)
- MAX_BUCKETS_AGGREGATION_SIZE - maximum geohash grid buckets (clusters) per request (default `30000`)

The four size variables must be positive integers; a blank value means the default, and anything else stops the service at startup.
- CLOUDWATCH_LOG_GROUP - aws cloudwatch log group name
- CLOUDWATCH_STREAM_NAME - aws cloudwatch log stream name
- AUTH0_DOMAIN - Auth0 domain
- AUTH0_ISSUER - Auth0 issuer
- AUTH0_API_AUDIENCE - Auth0 API audience
- AUTH0_JWKS_CACHE_TTL - seconds the Auth0 signing keys (`jwks.json`) are cached per process (default `600`); a token with an unknown key id triggers an early refetch, at most once every 30 seconds
- AUTH0_JWKS_TIMEOUT - timeout in seconds for fetching the Auth0 signing keys (default `5`); if Auth0 can't be reached, cached keys keep being used, and with none cached yet the API answers 503

## Run the project

### Run locally using docker-compose
1. Install `docker` and `docker-compose`
2. Create a copy of `.env.example` file:
  ```shell
  cp .env.example .env
  ```
3. Build the docker images:
  ```shell
  make build_for_development
  ```
4. Run an application:
  ```shell
  make up_development
  ```
5. Access application via http://localhost:8000 address.

### Virtual Environment (not recommended)

1. install (virtualenv)[https://pypi.org/project/virtualenv/]
2. create a virtual environment with python3.10
3. activate the environment
4. install project dependencies
```shell
pip install -r requirements/dev.txt
```
- Start postgres docker image.
```
docker run --name myPostgresDb -p 5455:5432 -e POSTGRES_USER=postgresUser -e POSTGRES_PASSWORD=postgresPW -e POSTGRES_DB=postgresDB -d postgres
```
- Export all required environment variables.
```
export CURRENT_ENVIRONMENT=local_do_not_validate_token DB_HOST=localhost ...
```
- Run migrations:
```
./manage.py migrate
```
- Start server:
```
./manage.py runserver
```
- Access application via `http://127.0.0.1:8000` address.

## Deploy to Kubernetes (helm)

The chart in `helm/geo-search-api` runs the API deployment, its load balancer service and the daily engagement-rate cronjob. Both workloads get the same environment variables from one shared template (`templates/_helpers.tpl`), and every value is quoted, so `true` or a numeric port reaches the container as a string.

- Probes: a startup probe and a liveness probe on `api/health_check/cluster` (a failing liveness probe restarts the container), and a readiness probe on `api/health_check/ready` (a failing readiness probe only takes the pod out of the service while postgres or opensearch is unavailable). Timings are under `probes` in `values.yaml`; keep the readiness `timeoutSeconds` above the 2 second opensearch ping.
- Secrets: in dev, stage and prod `DJANGO_SECRET_KEY`, `DB_USERNAME`, `DB_PASSWORD` and `AWS_OPENSEARCH_HOST` hold AWS Secrets Manager ARNs, and the service reads the values from Secrets Manager at startup, so the secrets themselves never pass through Kubernetes. By default the ARNs are plain values (`application.djangoSecretKey`, `application.db.username`, `application.db.password`, `application.opensearch.host`). To keep them out of the release values, put them in a Kubernetes Secret and set `application.secrets.existingSecret` to its name; the four variables are then read with `secretKeyRef` from the keys named under `application.secrets.keys` (by default the variable names).
- `application.opensearch.verifyCerts` sets `AWS_OPENSEARCH_VERIFY_CERTS` (default `"true"`).

## Django

Current application using (Django 4.0.8)[https://docs.djangoproject.com/en/4.0/]
