"""OpenTelemetry set-up (Azure Monitor distro) and the custom metric catalogue of section 7.3.
Metric names and dimensions are fixed here so every service and dashboard agrees on them.
Dimensions are low-cardinality only: never patient ids or names."""
import logging
import os

from opentelemetry import metrics, trace

_configured = {"done": False}


def setup_telemetry(service_name: str) -> None:
    if _configured["done"]:
        return
    os.environ.setdefault("OTEL_SERVICE_NAME", service_name)  # becomes cloud_RoleName
    os.environ.setdefault("OTEL_RESOURCE_ATTRIBUTES", f"service.name={service_name},service.namespace=smarthospital")
    cs = os.environ.get("APPLICATIONINSIGHTS_CONNECTION_STRING", "")
    azure_ok = False
    if cs:
        try:
            from azure.monitor.opentelemetry import configure_azure_monitor

            configure_azure_monitor(
                connection_string=cs,
                logger_name="sh",  # only our structured logger goes to AppTraces (no 3rd-party noise)
                enable_live_metrics=True,
                instrumentation_options={"azure_sdk": {"enabled": True}, "django": {"enabled": False},
                                         "flask": {"enabled": False}},
            )
            azure_ok = True
        except Exception as exc:  # bad connection string / Azure Monitor unavailable: keep the service running
            logging.getLogger(__name__).warning("Azure Monitor unavailable (%s); using local telemetry", type(exc).__name__)
    if not azure_ok:
        _setup_local()
    try:
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

        HTTPXClientInstrumentor().instrument()
    except Exception:  # pragma: no cover
        logging.getLogger(__name__).warning("httpx instrumentation unavailable")
    _configured["done"] = True


def _setup_local() -> None:
    """Local backup for App Insights: export traces and metrics over OTLP to the compose otel-collector
    (OTEL_EXPORTER_OTLP_ENDPOINT). Logs always go to stdout as JSON (docker compose logs)."""
    ep = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "")
    if not ep:
        return
    try:
        from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        res = Resource.create()
        tp = TracerProvider(resource=res)
        tp.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=ep, insecure=True)))
        trace.set_tracer_provider(tp)
        metrics.set_meter_provider(MeterProvider(resource=res, metric_readers=[
            PeriodicExportingMetricReader(OTLPMetricExporter(endpoint=ep, insecure=True), 30000)]))
    except Exception as exc:  # exporter not installed or collector down: telemetry stays in-process, app keeps working
        logging.getLogger(__name__).warning("local OTLP telemetry unavailable (%s)", type(exc).__name__)


tracer = trace.get_tracer("smarthospital")
meter = metrics.get_meter("smarthospital")


class _Metrics:
    """Lazily created instruments so they bind to the configured meter provider."""

    def __init__(self) -> None:
        self._i = {}

    def _get(self, kind: str, name: str, unit: str = "1"):
        if name not in self._i:
            m = metrics.get_meter("smarthospital")
            self._i[name] = getattr(m, f"create_{kind}")(name, unit=unit)
        return self._i[name]

    def counter(self, name: str):
        return self._get("counter", name)

    def histogram(self, name: str):
        return self._get("histogram", name, "ms")


M = _Metrics()


def inc(name: str, value: float = 1, **dims) -> None:
    M.counter(name).add(value, {k: str(v) for k, v in dims.items()})


def observe(name: str, value_ms: float, **dims) -> None:
    M.histogram(name).record(value_ms, {k: str(v) for k, v in dims.items()})


def gauge(name: str, callback) -> None:
    """Observable gauge; callback returns list of (value, dims)."""
    from opentelemetry.metrics import Observation

    def _cb(_options):
        try:
            return [Observation(v, d) for v, d in callback()]
        except Exception:
            return []

    metrics.get_meter("smarthospital").create_observable_gauge(name, callbacks=[_cb])


def record_exception(exc: BaseException, code: str = "") -> None:
    span = trace.get_current_span()
    if span.is_recording():
        span.record_exception(exc)
        if code:
            span.set_attribute("error.code", code)
        span.set_status(trace.Status(trace.StatusCode.ERROR, code or type(exc).__name__))


def current_traceparent() -> str:
    ctx = trace.get_current_span().get_span_context()
    if not ctx.is_valid:
        return ""
    return f"00-{format(ctx.trace_id, '032x')}-{format(ctx.span_id, '016x')}-01"
