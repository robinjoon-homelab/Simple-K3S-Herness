{{- define "homelab.tracing.env" -}}
- name: OTEL_SERVICE_NAME
  value: {{ .Values.metadata.name | quote }}
- name: OTEL_POD_NAME
  valueFrom:
    fieldRef:
      fieldPath: metadata.name
- name: OTEL_RESOURCE_ATTRIBUTES
  value: "k8s.pod.name=$(OTEL_POD_NAME)"
- name: OTEL_PROPAGATORS
  value: tracecontext
- name: OTEL_TRACES_SAMPLER
  value: always_on
- name: OTEL_TRACES_EXPORTER
  value: otlp
- name: OTEL_EXPORTER_OTLP_TRACES_PROTOCOL
  value: http/protobuf
- name: OTEL_EXPORTER_OTLP_TRACES_ENDPOINT
  value: http://app-traces.monitoring.svc.cluster.local:4318/v1/traces
- name: OTEL_BSP_MAX_EXPORT_BATCH_SIZE
  value: "64"
- name: OTEL_METRICS_EXPORTER
  value: none
- name: OTEL_LOGS_EXPORTER
  value: none
{{- end -}}
