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
        f"service.name={service},deployment.environment={env},service.version={version}",
    )
    _logger.info(f"[OTEL] Endpoint={endpoint}, Service={service}, Env={env}")

_init_datadog_otel()

try:
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor, ConsoleSpanExporter
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource

    # Enable OTEL SDK debug logging
    logging.getLogger("opentelemetry").setLevel(logging.DEBUG)

    resource = Resource.create({
        "service.name": os.getenv("DD_SERVICE", "shopping-concierge-shopping-mcp"),
        "deployment.environment": os.getenv("DD_ENV", "production"),
        "service.version": os.getenv("DD_VERSION", "1.0.0"),
    })
    provider = TracerProvider(resource=resource)
    otlp_exporter = OTLPSpanExporter()
    logging.getLogger(__name__).info(f"[OTEL] OTLPSpanExporter endpoint={otlp_exporter._endpoint}")
    provider.add_span_processor(BatchSpanProcessor(otlp_exporter))
    provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))
    trace.set_tracer_provider(provider)

    from opentelemetry.instrumentation.botocore import BotocoreInstrumentor
    BotocoreInstrumentor().instrument()
    from opentelemetry.instrumentation.requests import RequestsInstrumentor
    RequestsInstrumentor().instrument()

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
    mcp.run(transport="streamable-http")
