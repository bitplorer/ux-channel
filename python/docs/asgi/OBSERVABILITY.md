<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

# Observability — JSON logs + OpenTelemetry

## Structured JSON logging (automation)

### CLI DX logs

```bash
ux_channel --json bridge new chartjs --out bridges
ux_channel --json -v bridge add-method chartjs resetZoom --out bridges

# or
export UX_CHANNEL_DX_JSON=1
uxchannel bridge methods chartjs --out bridges
```

One JSON object per line (stderr):

```json
{"ts":1710000000.12,"level":"ok","msg":"added method","event":"ok","method":"resetZoom","logger":"ux_channel.dx","service":"ux_channel"}
```

| Field | Meaning |
|-------|---------|
| `ts` | Unix time |
| `level` | debug \| info \| ok \| warn \| error |
| `msg` | Human message |
| `event` | Machine event id when set |
| `code` / `hint` | On DxError |
| `logger` | `ux_channel.dx` |

### Action hooks

```python
from ux_channel.devtools.observability import observability_after_hook
reg.after(observability_after_hook(reg, json_logs=True, log_slow_ms=100))
```

With `metrics=` it also counts every action. A call of a name that `reg` does not have counts
as `action="unregistered"`, so there are never more labels than actions.

## OpenTelemetry (distributed tracing)

**Optional.** Protocol forensics stay in `ChannelTracer`; OTel is a **subscriber**.

```bash
pip install "ux-channel[otel] @ git+https://github.com/bitplorer/ux-channel.git#subdirectory=python"
```

```python
cfg = ChannelConfig.production(
    secret=...,
    observe="otel",   # turns on trace_enabled, without payloads
    allow_memory_stores=True,  # or Redis
)
ch = Channel.boot(app, config=cfg)
```

Or manual:

```python
from ux_channel.devtools.otel import setup_otel, attach_otel, status
setup_otel(service_name="myapp")  # respects existing TracerProvider
attach_otel()
print(status())
```

### Span model

| Span name | Source |
|-----------|--------|
| `uid.intent_in` | Incoming Intent |
| `uid.handler_start` / `handler_end` | Action body |
| `uid.result_out` | Result |
| `uid.cap_fail` / `cap_ok` | Capability |
| `uid.bridge` / `uid.op` | Bridge ops |

Attributes: `uid.action`, `uid.request_id`, `uid.ok`, `uid.duration_ms`, …

**App owns exporters** (OTLP, Jaeger, cloud). Channel never pins a vendor.

### Config

| `observe` | Behavior |
|-----------|----------|
| `off` | No OTel attach |
| `dev` | Channel trace ring (DX) |
| `otel` | Trace + soft OTel attach |

## Operator routes

`GET /metrics` (Prometheus text, if `app.state.ux_channel_metrics` is set), `GET /rtc/metrics` (JSON),
`GET /version`, `GET /dx` and `/trace*` are for whoever runs the app. They ask for `trace_token`
(`UX_CHANNEL_TRACE_TOKEN`). Without one configured they answer 401. Only a config that says
development needs none, and then they refuse other sites.

Prometheus sends it as a bearer token:

```yaml
scrape_configs:
  - job_name: my-app
    scheme: https
    metrics_path: /ux-channel/metrics
    authorization:
      credentials_file: /etc/prometheus/ux-channel-token
    static_configs:
      - targets: ["app.example.com"]
```

`?token=` works too, but a URL ends up in access logs. The same token opens `/trace`, if `trace_http` is on.

`/health` and `/ready` stay open for probes. `/ready` answers `ok` and `status` with 200 or 503; with the token also
the version and which protections are on.

## Separation of concerns

```text
DxLog (--json)     → CLI / scaffolding automation
observability hook → per-action metrics + logs
ChannelTracer      → protocol frame ring
otel.py            → optional bridge TraceFrame → OTel spans
```
