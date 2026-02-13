"""
Shopping Tools MCP Server

Exposes shopping/product search tools via MCP protocol using SerpAPI.
No agent logic - just pure tool implementations.
"""

import os
import logging

# Configure logging early so OTEL init messages are visible
logging.basicConfig(level=logging.INFO)

# === Datadog OTEL Setup (must run before other imports) ===
def _init_datadog_otel():
    """Set OTEL env vars for Datadog direct OTLP intake (agentless)."""
    _logger = logging.getLogger(__name__)
    import boto3 as _boto3
    region = os.getenv("AWS_REGION", "ap-northeast-1")
    dd_api_key = os.getenv("DD_API_KEY")
    if not dd_api_key:
        try:
            ssm = _boto3.client("ssm", region_name=region)
            resp = ssm.get_parameter(
                Name="/concierge-agent/datadog/api-key", WithDecryption=True
            )
            dd_api_key = resp["Parameter"]["Value"]
            _logger.info("[OTEL] DD API key loaded from SSM")
        except Exception as e:
            _logger.warning(f"[OTEL] DD API key not found: {e}")
            return
    dd_site = os.getenv("DD_SITE", "datadoghq.com")
    endpoint = f"https://otlp.{dd_site}"
    os.environ.setdefault("OTEL_EXPORTER_OTLP_ENDPOINT", endpoint)
    os.environ.setdefault(
        "OTEL_EXPORTER_OTLP_HEADERS",
        f"dd-api-key={dd_api_key},dd-otlp-source=llmobs",
    )
    os.environ.setdefault("OTEL_EXPORTER_OTLP_PROTOCOL", "http/protobuf")
    os.environ.setdefault("OTEL_TRACES_EXPORTER", "otlp")
    service = os.getenv("DD_SERVICE", "shopping-concierge-shopping-mcp")
    env = os.getenv("DD_ENV", "production")
    version = os.getenv("DD_VERSION", "1.0.0")
    os.environ.setdefault(
        "OTEL_RESOURCE_ATTRIBUTES",
        f"service.name={service},deployment.environment={env},deployment.environment.name={env},service.version={version}",
    )
    _logger.info(f"[OTEL] Endpoint={endpoint}, Service={service}, Env={env}")

_init_datadog_otel()

try:
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource

    resource = Resource.create({
        "service.name": os.getenv("DD_SERVICE", "shopping-concierge-shopping-mcp"),
        "deployment.environment": os.getenv("DD_ENV", "production"),
        "deployment.environment.name": os.getenv("DD_ENV", "production"),
        "service.version": os.getenv("DD_VERSION", "1.0.0"),
    })
    provider = TracerProvider(resource=resource)
    otlp_exporter = OTLPSpanExporter()
    logging.getLogger(__name__).info(f"[OTEL] OTLPSpanExporter endpoint={otlp_exporter._endpoint}")
    provider.add_span_processor(BatchSpanProcessor(otlp_exporter))
    trace.set_tracer_provider(provider)

    from opentelemetry.instrumentation.botocore import BotocoreInstrumentor
    BotocoreInstrumentor().instrument()
    from opentelemetry.instrumentation.requests import RequestsInstrumentor
    RequestsInstrumentor().instrument()

    # Gateway proxy TracerProvider (for Service Map: gateway → mcp arrow)
    SERVICE_NAME = os.getenv("DD_SERVICE", "shopping-concierge-shopping-mcp")
    _gw_resource = Resource.create({
        "service.name": "agentcore-gateway",
        "deployment.environment": os.getenv("DD_ENV", "production"),
        "service.version": os.getenv("DD_VERSION", "1.0.0"),
    })
    _gw_provider = TracerProvider(resource=_gw_resource)
    _gw_provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    _gw_tracer = _gw_provider.get_tracer("agentcore-gateway")

    logging.getLogger(__name__).info("[OTEL] Shopping MCP telemetry configured for Datadog")
except ImportError as e:
    logging.getLogger(__name__).warning(f"[OTEL] OpenTelemetry packages not installed: {e}")
except Exception as e:
    logging.getLogger(__name__).warning(f"[OTEL] Telemetry setup failed: {e}")
# === End Datadog OTEL ===

from typing import Dict, Any
from mcp.server import FastMCP
from serp_tools import search_products

logger = logging.getLogger(__name__)

REGION = os.getenv("AWS_REGION")
if not REGION:
    raise ValueError("AWS_REGION environment variable is required")

# Create MCP server
mcp = FastMCP(
    "Shopping Tools", host="0.0.0.0", stateless_http=True
)  # nosec B104:standard pattern for containerized MCP servers


# =============================================================================
# MCP TOOLS - Raw tool exposure
# =============================================================================


@mcp.tool()
def single_productsearch(user_id: str, question: str) -> Dict[str, Any]:
    """
    Search for products on Google Shopping based on user query using SerpAPI.

    Args:
        user_id: User identifier
        question: Product search query (e.g., "waterproof hiking boots")

    Returns:
        Product search results with product IDs, product details, and formatted answer
    """
    return search_products(user_id, question)


# =============================================================================
# SERVER STARTUP
# =============================================================================

if __name__ == "__main__":
    logger.info("Starting Shopping Tools MCP Server...")

    # Extract W3C traceparent from incoming headers to continue Supervisor's trace
    import uvicorn
    from opentelemetry.propagate import extract
    from opentelemetry import trace

    class _TraceContextASGI:
        """Extract W3C traceparent and create a SERVER span."""
        _SKIP_PATHS = {"/health", "/healthz", "/ready"}

        def __init__(self, app):
            self.app = app
            self.tracer = trace.get_tracer(__name__)

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                path = scope.get("path", "/")
                if path in self._SKIP_PATHS:
                    await self.app(scope, receive, send)
                    return
                carrier = {}
                for name, value in scope.get("headers", []):
                    carrier[name.decode("latin1")] = value.decode("latin1")
                # Only create spans when traceparent is present (real tool calls from Supervisor)
                if "traceparent" in carrier:
                    ctx = extract(carrier)
                    # Gateway SERVER span (synthetic — bridges supervisor → MCP)
                    with _gw_tracer.start_as_current_span(
                        f"POST {path}",
                        context=ctx,
                        kind=trace.SpanKind.SERVER,
                        attributes={
                            "http.method": "POST",
                            "peer.service": SERVICE_NAME,
                        },
                    ):
                        # MCP SERVER span (actual)
                        with self.tracer.start_as_current_span(
                            f"POST {path}",
                            kind=trace.SpanKind.SERVER,
                            attributes={"http.method": "POST", "http.target": path},
                        ):
                            await self.app(scope, receive, send)
                else:
                    await self.app(scope, receive, send)
            else:
                await self.app(scope, receive, send)

    _OrigConfigInit = uvicorn.Config.__init__
    def _patched_init(self, app, *args, **kwargs):
        _OrigConfigInit(self, _TraceContextASGI(app), *args, **kwargs)
    uvicorn.Config.__init__ = _patched_init

    mcp.run(transport="streamable-http")
