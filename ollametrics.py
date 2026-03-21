#!/usr/bin/env python3
"""ollametrics — Prometheus metrics exporter for Ollama.

Polls one or more Ollama instances and exposes metrics at /metrics
in OpenMetrics/Prometheus format.

Usage:
    ollametrics                          # single local instance
    ollametrics --hosts host1:11434,host2:11434
    ollametrics --port 9401 --interval 15
"""

import argparse
import logging
import signal
import sys
import time
from urllib.parse import urlparse

import httpx
from prometheus_client import (
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
    CONTENT_TYPE_LATEST,
)
from http.server import HTTPServer, BaseHTTPRequestHandler

log = logging.getLogger("ollametrics")

# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------

registry = CollectorRegistry()

# Host-level
ollama_up = Gauge(
    "ollama_up",
    "Whether the Ollama instance is reachable (1=up, 0=down)",
    ["host"],
    registry=registry,
)

ollama_models_available = Gauge(
    "ollama_models_available",
    "Total number of models available on the instance",
    ["host"],
    registry=registry,
)

ollama_models_running = Gauge(
    "ollama_models_running",
    "Number of models currently loaded in memory",
    ["host"],
    registry=registry,
)

ollama_version = Gauge(
    "ollama_version_info",
    "Ollama version as a label (value is always 1)",
    ["host", "version"],
    registry=registry,
)

# Model-level
ollama_model_size_bytes = Gauge(
    "ollama_model_size_bytes",
    "Size of the model on disk in bytes",
    ["host", "model", "family", "quantization", "parameters"],
    registry=registry,
)

ollama_model_loaded = Gauge(
    "ollama_model_loaded",
    "Whether the model is currently loaded (1=loaded, 0=not)",
    ["host", "model"],
    registry=registry,
)

ollama_model_vram_bytes = Gauge(
    "ollama_model_vram_bytes",
    "VRAM used by the loaded model in bytes",
    ["host", "model"],
    registry=registry,
)

ollama_model_expires_seconds = Gauge(
    "ollama_model_expires_at_seconds",
    "Unix timestamp when the loaded model will be unloaded",
    ["host", "model"],
    registry=registry,
)

# Scrape stats
ollama_scrape_duration_seconds = Histogram(
    "ollama_scrape_duration_seconds",
    "Time spent scraping an Ollama instance",
    ["host"],
    buckets=[0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0],
    registry=registry,
)

ollama_scrape_errors_total = Counter(
    "ollama_scrape_errors_total",
    "Number of failed scrapes",
    ["host"],
    registry=registry,
)


# ---------------------------------------------------------------------------
# Scraper
# ---------------------------------------------------------------------------

def normalize_host(host: str) -> str:
    if not host.startswith("http"):
        host = f"http://{host}"
    parsed = urlparse(host)
    hostname = parsed.hostname or "localhost"
    port = parsed.port or 11434
    return f"http://{hostname}:{port}"


def scrape_host(client: httpx.Client, host: str) -> None:
    label = host.replace("http://", "").replace("https://", "")
    start = time.monotonic()

    try:
        # Check version / health
        resp = client.get(f"{host}/api/version", timeout=5)
        resp.raise_for_status()
        version = resp.json().get("version", "unknown")
        ollama_up.labels(host=label).set(1)
        ollama_version.labels(host=label, version=version).set(1)
    except Exception:
        ollama_up.labels(host=label).set(0)
        ollama_scrape_errors_total.labels(host=label).inc()
        log.warning("Host %s is down", label)
        elapsed = time.monotonic() - start
        ollama_scrape_duration_seconds.labels(host=label).observe(elapsed)
        return

    # Available models
    try:
        resp = client.get(f"{host}/api/tags", timeout=10)
        resp.raise_for_status()
        models = resp.json().get("models", [])
        ollama_models_available.labels(host=label).set(len(models))

        for m in models:
            name = m.get("name", "unknown")
            details = m.get("details", {})
            family = details.get("family", "unknown")
            quant = details.get("quantization_level", "unknown")
            params = details.get("parameter_size", "unknown")
            size = m.get("size", 0)
            ollama_model_size_bytes.labels(
                host=label, model=name, family=family,
                quantization=quant, parameters=params,
            ).set(size)
    except Exception as e:
        log.warning("Failed to get tags from %s: %s", label, e)
        ollama_scrape_errors_total.labels(host=label).inc()

    # Running models
    try:
        resp = client.get(f"{host}/api/ps", timeout=10)
        resp.raise_for_status()
        running = resp.json().get("models", [])
        ollama_models_running.labels(host=label).set(len(running))

        running_names = set()
        for m in running:
            name = m.get("name", "unknown")
            running_names.add(name)
            ollama_model_loaded.labels(host=label, model=name).set(1)

            vram = m.get("size_vram", 0)
            ollama_model_vram_bytes.labels(host=label, model=name).set(vram)

            expires = m.get("expires_at", "")
            if expires:
                try:
                    from datetime import datetime, timezone
                    dt = datetime.fromisoformat(expires.replace("Z", "+00:00"))
                    ollama_model_expires_seconds.labels(
                        host=label, model=name
                    ).set(dt.timestamp())
                except Exception:
                    pass

        # Mark non-running models as unloaded
        for m in models:
            name = m.get("name", "unknown")
            if name not in running_names:
                ollama_model_loaded.labels(host=label, model=name).set(0)

    except Exception as e:
        log.warning("Failed to get ps from %s: %s", label, e)
        ollama_scrape_errors_total.labels(host=label).inc()

    elapsed = time.monotonic() - start
    ollama_scrape_duration_seconds.labels(host=label).observe(elapsed)
    log.debug("Scraped %s in %.2fs", label, elapsed)


# ---------------------------------------------------------------------------
# HTTP handler
# ---------------------------------------------------------------------------

class MetricsHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/metrics":
            output = generate_latest(registry)
            self.send_response(200)
            self.send_header("Content-Type", CONTENT_TYPE_LATEST)
            self.end_headers()
            self.wfile.write(output)
        elif self.path == "/health":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"ok\n")
        else:
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(
                b"<html><body>"
                b"<h1>ollametrics</h1>"
                b"<p>Prometheus exporter for Ollama</p>"
                b'<p><a href="/metrics">/metrics</a></p>'
                b"</body></html>"
            )

    def log_message(self, format, *args):
        # Suppress default access logs unless debug
        if log.isEnabledFor(logging.DEBUG):
            log.debug(format, *args)


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

def run_scrape_loop(hosts: list[str], interval: float) -> None:
    client = httpx.Client()
    while True:
        for host in hosts:
            try:
                scrape_host(client, host)
            except Exception as e:
                log.error("Unexpected error scraping %s: %s", host, e)
        time.sleep(interval)


def main():
    parser = argparse.ArgumentParser(
        description="Prometheus metrics exporter for Ollama"
    )
    parser.add_argument(
        "--hosts",
        default="localhost:11434",
        help="Comma-separated Ollama hosts (default: localhost:11434)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=9401,
        help="Port to serve /metrics on (default: 9401)",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=10,
        help="Scrape interval in seconds (default: 10)",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Log level (default: INFO)",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )

    hosts = [normalize_host(h.strip()) for h in args.hosts.split(",")]
    log.info("Monitoring %d host(s): %s", len(hosts), ", ".join(hosts))
    log.info("Serving metrics on :%d/metrics (interval=%ds)", args.port, args.interval)

    # Start scrape loop in background thread
    import threading
    scrape_thread = threading.Thread(
        target=run_scrape_loop, args=(hosts, args.interval), daemon=True
    )
    scrape_thread.start()

    # Serve metrics
    server = HTTPServer(("0.0.0.0", args.port), MetricsHandler)

    def shutdown(sig, frame):
        log.info("Shutting down...")
        server.shutdown()
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    server.serve_forever()


if __name__ == "__main__":
    main()
