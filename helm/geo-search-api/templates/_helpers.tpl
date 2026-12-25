{{/*
One env var whose value is an AWS Secrets Manager ARN. With
application.secrets.existingSecret set, the ARN is read from that Kubernetes
Secret under the given key; otherwise it is the plain value from values.yaml.
*/}}
{{- define "geo-search-api.secretArnEnv" -}}
- name: {{ .name }}
{{- if .root.Values.application.secrets.existingSecret }}
  valueFrom:
    secretKeyRef:
      name: {{ .root.Values.application.secrets.existingSecret }}
      key: {{ .key }}
{{- else }}
  value: {{ .value | quote }}
{{- end }}
{{- end }}

{{/*
Environment shared by the API deployment and the engagement-rate cronjob, so
the two can't drift apart.
*/}}
{{- define "geo-search-api.env" -}}
{{- $app := .Values.application -}}
- name: CURRENT_ENVIRONMENT
  value: {{ $app.currentEnvironment | quote }}
{{ include "geo-search-api.secretArnEnv" (dict "root" . "name" "DJANGO_SECRET_KEY" "key" $app.secrets.keys.djangoSecretKey "value" $app.djangoSecretKey) }}
- name: SHOW_TOPICS_MANAGEMENT_API
  value: {{ $app.showTopicsManagementApi | quote }}
- name: CLOUDWATCH_LOG_GROUP
  value: {{ $app.cloudwatch.logGroup | quote }}
- name: CLOUDWATCH_STREAM_NAME
  value: {{ $app.cloudwatch.streamName | quote }}
- name: LOG_LEVEL
  value: {{ $app.cloudwatch.logLevel | quote }}
- name: AUTH0_DOMAIN
  value: {{ $app.auth0.domain | quote }}
- name: AUTH0_ISSUER
  value: {{ $app.auth0.issuer | quote }}
- name: AUTH0_API_AUDIENCE
  value: {{ $app.auth0.apiAudience | quote }}
{{ include "geo-search-api.secretArnEnv" (dict "root" . "name" "AWS_OPENSEARCH_HOST" "key" $app.secrets.keys.opensearchHost "value" $app.opensearch.host) }}
- name: AWS_OPENSEARCH_VERIFY_CERTS
  value: {{ $app.opensearch.verifyCerts | quote }}
- name: DB_HOST
  value: {{ $app.db.host | quote }}
- name: DB_PORT
  value: {{ $app.db.port | quote }}
- name: DB_NAME
  value: {{ $app.db.name | quote }}
{{ include "geo-search-api.secretArnEnv" (dict "root" . "name" "DB_USERNAME" "key" $app.secrets.keys.dbUsername "value" $app.db.username) }}
{{ include "geo-search-api.secretArnEnv" (dict "root" . "name" "DB_PASSWORD" "key" $app.secrets.keys.dbPassword "value" $app.db.password) }}
- name: AWS_LOAD_BALANCER_URL
  value: {{ .Values.network.loadBalancer.url | quote }}
- name: DJANGO_ALLOWED_HOSTS
  value: {{ $app.allowedHosts | quote }}
- name: CORS_ALLOWED_ORIGINS
  value: {{ $app.corsAllowedOrigins | quote }}
{{- end }}
