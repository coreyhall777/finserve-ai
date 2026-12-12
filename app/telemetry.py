"""OpenTelemetry export to Langfuse Cloud with content redaction.

* LiveKit's own spans: `set_tracer_provider(..., allow_pii=False)` strips conversational
  content, tool payloads and other user data in-process before export.
* FinServe spans: only attributes on an explicit allowlist are exported.
* Export runs in a background batch processor, so a telemetry outage never blocks a turn.
"""

from __future__ import annotations

import base64
import logging
from collections.abc import Sequence

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult

from .config import Settings

log = logging.getLogger("finserve.telemetry")

FINSERVE_SCOPES = ("finserve.",)
FINSERVE_ATTRIBUTE_ALLOWLIST = frozenset(
    {
        "finserve.session_id",
        "finserve.turn_id",
        "finserve.router",
        "finserve.action",
        "finserve.operation",
        "finserve.outcome",
        "finserve.attempt",
        "finserve.duration_ms",
        "finserve.arg_keys",
        "finserve.channel",
        "finserve.prompt_revision",
        "finserve.model",
    }
)


class _AllowlistedSpan(ReadableSpan):
    """A copy of a span whose attributes are restricted to the allowlist."""

    def __init__(self, span: ReadableSpan) -> None:
        attributes = {
            k: v for k, v in (span.attributes or {}).items() if k in FINSERVE_ATTRIBUTE_ALLOWLIST
        }
        super().__init__(
            name=span.name,
            context=span.context,
            parent=span.parent,
            resource=span.resource,
            attributes=attributes,
            events=(),
            links=span.links,
            kind=span.kind,
            status=span.status,
            start_time=span.start_time,
            end_time=span.end_time,
            instrumentation_scope=span.instrumentation_scope,
        )


class AllowlistExporter(SpanExporter):
    def __init__(self, inner: SpanExporter) -> None:
        self._inner = inner

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        filtered = [
            _AllowlistedSpan(s)
            if s.instrumentation_scope and s.instrumentation_scope.name.startswith(FINSERVE_SCOPES)
            else s
            for s in spans
        ]
        return self._inner.export(filtered)

    def shutdown(self) -> None:
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._inner.force_flush(timeout_millis)


def setup_telemetry(cfg: Settings, *, session_id: str | None = None) -> TracerProvider | None:
    """Install the tracer provider for this job process. Returns None when not configured."""
    if not (cfg.langfuse_public_key and cfg.langfuse_secret_key):
        log.info("Langfuse keys not set; tracing disabled")
        return None

    from livekit.agents.telemetry import set_tracer_provider

    auth = base64.b64encode(f"{cfg.langfuse_public_key}:{cfg.langfuse_secret_key}".encode()).decode()
    exporter = OTLPSpanExporter(
        endpoint=f"{cfg.langfuse_base_url.rstrip('/')}/api/public/otel/v1/traces",
        headers={"Authorization": f"Basic {auth}"},
    )
    provider = TracerProvider(
        resource=Resource.create({"service.name": "finserve-agent"})
    )
    provider.add_span_processor(BatchSpanProcessor(AllowlistExporter(exporter)))

    metadata = {
        "finserve.prompt_revision": cfg.prompt_revision,
        "finserve.model": cfg.llm_model,
    }
    if session_id:
        metadata["langfuse.session.id"] = session_id
    set_tracer_provider(provider, metadata=metadata, allow_pii=False)
    trace.set_tracer_provider(provider)  # FinServe spans share the same provider
    return provider
