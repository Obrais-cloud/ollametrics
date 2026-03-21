# ollametrics

Prometheus metrics exporter for [Ollama](https://ollama.com). Monitor one or more Ollama instances with standard observability tooling.

## Why

Ollama has no built-in `/metrics` endpoint ([#3144](https://github.com/ollama/ollama/issues/3144), open since March 2024). ollametrics fills that gap — it polls your Ollama instances and exposes OpenMetrics-compatible data for Prometheus, Grafana, or any metrics consumer.

## Metrics

| Metric | Type | Labels | Description |
|--------|------|--------|-------------|
| `ollama_up` | Gauge | host | Instance reachability (1/0) |
| `ollama_models_available` | Gauge | host | Total models on instance |
| `ollama_models_running` | Gauge | host | Models loaded in memory |
| `ollama_version_info` | Gauge | host, version | Ollama version |
| `ollama_model_size_bytes` | Gauge | host, model, family, quantization, parameters | Model size on disk |
| `ollama_model_loaded` | Gauge | host, model | Whether model is loaded (1/0) |
| `ollama_model_vram_bytes` | Gauge | host, model | VRAM used by loaded model |
| `ollama_model_expires_at_seconds` | Gauge | host, model | When model will be unloaded |
| `ollama_scrape_duration_seconds` | Histogram | host | Time to scrape instance |
| `ollama_scrape_errors_total` | Counter | host | Failed scrape count |

## Install

```bash
pip install -e .
```

Or just run directly:

```bash
python ollametrics.py
```

## Usage

```bash
# Single local instance (default)
ollametrics

# Multiple hosts (e.g. Tailscale fleet)
ollametrics --hosts corsair:11434,macstudio:11434,alienware:11434

# Custom port and scrape interval
ollametrics --port 9401 --interval 15

# Debug logging
ollametrics --log-level DEBUG
```

Metrics available at `http://localhost:9401/metrics`.

## Prometheus config

```yaml
scrape_configs:
  - job_name: ollama
    static_configs:
      - targets: ['localhost:9401']
    scrape_interval: 15s
```

## Grafana dashboard

Import `grafana-dashboard.json` into Grafana. It includes:

- Host up/down status
- Models available / running counts
- VRAM usage over time per model
- Model sizes on disk
- Scrape duration and errors
- Loaded models table

## License

MIT
