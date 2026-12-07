from collections import defaultdict
import threading
from typing import Callable

HTTP_LATENCY_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0)
LLM_LATENCY_BUCKETS = (0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 20.0, 30.0, 60.0)


def _escape_label(val: object) -> str:
    text = str(val)
    return text.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _format_labels(labels: dict[str, object]) -> str:
    if not labels:
        return ""
    inner = ",".join(f'{k}="{_escape_label(v)}"' for k, v in labels.items())
    return f"{{{inner}}}"


class _HistogramSeries:
    __slots__ = ("buckets", "bucket_counts", "count", "sum")

    def __init__(self, buckets: tuple[float, ...]):
        self.buckets = buckets
        self.bucket_counts = [0] * len(buckets)
        self.count = 0
        self.sum = 0.0

    def observe(self, value: float) -> None:
        v = max(0.0, float(value))
        self.count += 1
        self.sum += v
        for idx, bound in enumerate(self.buckets):
            if v <= bound:
                self.bucket_counts[idx] += 1


class PlatformMetricsRegistry:
    """Thread-safe Prometheus metrics registry exporting text/plain; version=0.0.4."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self._http_requests_total: dict[tuple[str, str, str], int] = defaultdict(int)
            self._http_in_progress: int = 0
            self._http_duration: dict[tuple[str, str], _HistogramSeries] = {}

            self._llm_calls_total: dict[tuple[str, str], int] = defaultdict(int)
            self._llm_tokens_total: dict[tuple[str, str], int] = defaultdict(int)
            self._llm_duration: dict[str, _HistogramSeries] = {}
            self._llm_prompt_calls_total: dict[tuple[str, str, str], int] = defaultdict(int)
            self._llm_parse_failures_total: dict[tuple[str, str], int] = defaultdict(int)
            self._llm_fallbacks_total: dict[tuple[str, str], int] = defaultdict(int)
            self._skill_draft_outcomes_total: dict[tuple[str, str], int] = defaultdict(int)

            self._arq_jobs_total: dict[tuple[str, str], int] = defaultdict(int)
            self._arq_job_duration: dict[str, _HistogramSeries] = {}

            self._db_pool_provider: Callable[[], dict[str, int]] | None = None

    def set_db_pool_provider(self, provider: Callable[[], dict[str, int]]) -> None:
        self._db_pool_provider = provider

    def track_http_in_progress(self, delta: int) -> None:
        with self._lock:
            self._http_in_progress = max(0, self._http_in_progress + delta)

    def observe_http_request(
        self,
        *,
        method: str,
        path: str,
        status_code: int,
        duration_seconds: float,
    ) -> None:
        status_str = str(status_code)
        with self._lock:
            self._http_requests_total[(method, path, status_str)] += 1
            key = (method, path)
            series = self._http_duration.get(key)
            if series is None:
                series = _HistogramSeries(HTTP_LATENCY_BUCKETS)
                self._http_duration[key] = series
            series.observe(duration_seconds)

    def observe_llm_call(
        self,
        *,
        model: str,
        status: str,
        duration_seconds: float,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int = 0,
    ) -> None:
        with self._lock:
            self._llm_calls_total[(model, status)] += 1
            series = self._llm_duration.get(model)
            if series is None:
                series = _HistogramSeries(LLM_LATENCY_BUCKETS)
                self._llm_duration[model] = series
            series.observe(duration_seconds)

            if prompt_tokens > 0:
                self._llm_tokens_total[(model, "prompt")] += int(prompt_tokens)
            if completion_tokens > 0:
                self._llm_tokens_total[(model, "completion")] += int(completion_tokens)
            resolved_total = int(total_tokens or (prompt_tokens + completion_tokens))
            if resolved_total > 0:
                self._llm_tokens_total[(model, "total")] += resolved_total

    def observe_prompt_use(
        self,
        *,
        prompt_name: str,
        prompt_version: str,
        prompt_sha256: str = "",
    ) -> None:
        with self._lock:
            self._llm_prompt_calls_total[(prompt_name, prompt_version, prompt_sha256)] += 1

    def observe_llm_parse_failure(self, *, operation: str, model: str = "unknown") -> None:
        with self._lock:
            self._llm_parse_failures_total[(operation, model)] += 1

    def observe_llm_fallback(self, *, operation: str, reason: str) -> None:
        with self._lock:
            self._llm_fallbacks_total[(operation, reason)] += 1

    def observe_skill_draft_outcome(
        self,
        *,
        outcome: str,
        grounded: bool | None = None,
    ) -> None:
        grounded_label = "unknown" if grounded is None else ("true" if grounded else "false")
        with self._lock:
            self._skill_draft_outcomes_total[(outcome, grounded_label)] += 1

    def observe_arq_job(
        self,
        *,
        job_name: str,
        status: str,
        duration_seconds: float | None = None,
    ) -> None:
        with self._lock:
            self._arq_jobs_total[(job_name, status)] += 1
            if duration_seconds is not None:
                series = self._arq_job_duration.get(job_name)
                if series is None:
                    series = _HistogramSeries(LLM_LATENCY_BUCKETS)
                    self._arq_job_duration[job_name] = series
                series.observe(duration_seconds)

    def render_prometheus(self) -> str:
        lines: list[str] = []

        with self._lock:
            # 1. HTTP metrics
            lines.append("# HELP platform_http_requests_total Total HTTP requests processed by FastAPI.")
            lines.append("# TYPE platform_http_requests_total counter")
            for (method, path, status_code), count in sorted(self._http_requests_total.items()):
                lbl = _format_labels({"method": method, "path": path, "status": status_code})
                lines.append(f"platform_http_requests_total{lbl} {count}")

            lines.append("# HELP platform_http_requests_in_progress Currently active HTTP requests.")
            lines.append("# TYPE platform_http_requests_in_progress gauge")
            lines.append(f"platform_http_requests_in_progress {self._http_in_progress}")

            lines.append("# HELP platform_http_request_duration_seconds HTTP request latency in seconds.")
            lines.append("# TYPE platform_http_request_duration_seconds histogram")
            for (method, path), series in sorted(self._http_duration.items()):
                for bound, b_count in zip(series.buckets, series.bucket_counts):
                    lbl = _format_labels({"method": method, "path": path, "le": bound})
                    lines.append(f"platform_http_request_duration_seconds_bucket{lbl} {b_count}")
                inf_lbl = _format_labels({"method": method, "path": path, "le": "+Inf"})
                base_lbl = _format_labels({"method": method, "path": path})
                lines.append(f"platform_http_request_duration_seconds_bucket{inf_lbl} {series.count}")
                lines.append(f"platform_http_request_duration_seconds_sum{base_lbl} {series.sum:.6f}")
                lines.append(f"platform_http_request_duration_seconds_count{base_lbl} {series.count}")

            # 2. LLM metrics
            lines.append("# HELP platform_llm_calls_total Total LLM API calls by model and outcome status.")
            lines.append("# TYPE platform_llm_calls_total counter")
            for (model, status), count in sorted(self._llm_calls_total.items()):
                lbl = _format_labels({"model": model, "status": status})
                lines.append(f"platform_llm_calls_total{lbl} {count}")

            lines.append("# HELP platform_llm_tokens_total Total LLM tokens consumed by model and token type.")
            lines.append("# TYPE platform_llm_tokens_total counter")
            for (model, token_type), count in sorted(self._llm_tokens_total.items()):
                lbl = _format_labels({"model": model, "type": token_type})
                lines.append(f"platform_llm_tokens_total{lbl} {count}")

            lines.append("# HELP platform_llm_call_duration_seconds LLM API call latency in seconds.")
            lines.append("# TYPE platform_llm_call_duration_seconds histogram")
            for model, series in sorted(self._llm_duration.items()):
                for bound, b_count in zip(series.buckets, series.bucket_counts):
                    lbl = _format_labels({"model": model, "le": bound})
                    lines.append(f"platform_llm_call_duration_seconds_bucket{lbl} {b_count}")
                inf_lbl = _format_labels({"model": model, "le": "+Inf"})
                base_lbl = _format_labels({"model": model})
                lines.append(f"platform_llm_call_duration_seconds_bucket{inf_lbl} {series.count}")
                lines.append(f"platform_llm_call_duration_seconds_sum{base_lbl} {series.sum:.6f}")
                lines.append(f"platform_llm_call_duration_seconds_count{base_lbl} {series.count}")

            lines.append("# HELP platform_llm_prompt_calls_total Prompt invocations by prompt name and version.")
            lines.append("# TYPE platform_llm_prompt_calls_total counter")
            for (prompt_name, prompt_version, prompt_sha256), count in sorted(
                self._llm_prompt_calls_total.items()
            ):
                lbl = _format_labels(
                    {
                        "prompt_name": prompt_name,
                        "prompt_version": prompt_version,
                        "sha256": prompt_sha256,
                    }
                )
                lines.append(f"platform_llm_prompt_calls_total{lbl} {count}")

            lines.append("# HELP platform_llm_parse_failures_total LLM response parsing/validation failures.")
            lines.append("# TYPE platform_llm_parse_failures_total counter")
            for (operation, model), count in sorted(self._llm_parse_failures_total.items()):
                lbl = _format_labels({"operation": operation, "model": model})
                lines.append(f"platform_llm_parse_failures_total{lbl} {count}")

            lines.append("# HELP platform_llm_fallbacks_total Deterministic fallbacks triggered by LLM failures/timeouts.")
            lines.append("# TYPE platform_llm_fallbacks_total counter")
            for (operation, reason), count in sorted(self._llm_fallbacks_total.items()):
                lbl = _format_labels({"operation": operation, "reason": reason})
                lines.append(f"platform_llm_fallbacks_total{lbl} {count}")

            lines.append("# HELP platform_skill_draft_outcomes_total Skill draft lifecycle outcomes (generated, accepted_clean, accepted_edited, discarded, failed).")
            lines.append("# TYPE platform_skill_draft_outcomes_total counter")
            for (outcome, grounded), count in sorted(self._skill_draft_outcomes_total.items()):
                lbl = _format_labels({"outcome": outcome, "grounded": grounded})
                lines.append(f"platform_skill_draft_outcomes_total{lbl} {count}")

            # 3. ARQ background job metrics
            lines.append("# HELP platform_arq_jobs_total Total background jobs by job_name and status.")
            lines.append("# TYPE platform_arq_jobs_total counter")
            for (job_name, status), count in sorted(self._arq_jobs_total.items()):
                lbl = _format_labels({"job_name": job_name, "status": status})
                lines.append(f"platform_arq_jobs_total{lbl} {count}")

            lines.append("# HELP platform_arq_job_duration_seconds Background job execution duration in seconds.")
            lines.append("# TYPE platform_arq_job_duration_seconds histogram")
            for job_name, series in sorted(self._arq_job_duration.items()):
                for bound, b_count in zip(series.buckets, series.bucket_counts):
                    lbl = _format_labels({"job_name": job_name, "le": bound})
                    lines.append(f"platform_arq_job_duration_seconds_bucket{lbl} {b_count}")
                inf_lbl = _format_labels({"job_name": job_name, "le": "+Inf"})
                base_lbl = _format_labels({"job_name": job_name})
                lines.append(f"platform_arq_job_duration_seconds_bucket{inf_lbl} {series.count}")
                lines.append(f"platform_arq_job_duration_seconds_sum{base_lbl} {series.sum:.6f}")
                lines.append(f"platform_arq_job_duration_seconds_count{base_lbl} {series.count}")

            provider = self._db_pool_provider

        # 4. SQLAlchemy connection pool gauges
        if provider is not None:
            try:
                pool_stats = provider() or {}
            except Exception:
                pool_stats = {}
            if pool_stats:
                lines.append("# HELP platform_db_pool_connections SQLAlchemy connection pool statistics.")
                lines.append("# TYPE platform_db_pool_connections gauge")
                for state_name, value in sorted(pool_stats.items()):
                    lbl = _format_labels({"state": state_name})
                    lines.append(f"platform_db_pool_connections{lbl} {int(value)}")

        return "\n".join(lines) + "\n"


metrics_registry = PlatformMetricsRegistry()


def start_metrics_http_server(port: int, host: str = "0.0.0.0"):
    """Starts a lightweight background HTTP server serving /metrics for non-FastAPI processes (e.g. ARQ worker)."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class _MetricsHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.split("?", 1)[0] == "/metrics":
                body = metrics_registry.render_prometheus().encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path.split("?", 1)[0] == "/health":
                body = b'{"status":"ok"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer((host, port), _MetricsHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True, name="worker-metrics-http")
    thread.start()
    return server


def stop_metrics_http_server(server) -> None:
    if server is None:
        return
    try:
        server.shutdown()
        server.server_close()
    except Exception:
        return
