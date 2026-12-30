"""Lightweight in-memory Observability & Metrics Collector for Voice Gateway.

Provides centralized metric counters, latency percentile histograms, and system resource
trackers ready for future Prometheus, AWS CloudWatch, or Datadog export without external dependencies.
"""

import collections
import math
import os
import platform
import sys
import threading
from typing import Any


class LatencyTracker:
    """Thread-safe bounded latency tracker computing exact percentiles."""

    def __init__(self, max_samples: int = 1000) -> None:
        self._max_samples: int = max_samples
        self._samples: collections.deque[float] = collections.deque(maxlen=max_samples)
        self._count: int = 0
        self._sum: float = 0.0
        self._min: float = float("inf")
        self._max: float = 0.0

    def record(self, duration_ms: float) -> None:
        val = max(0.0, float(duration_ms))
        self._samples.append(val)
        self._count += 1
        self._sum += val
        self._min = min(self._min, val)
        self._max = max(self._max, val)

    def get_summary(self) -> dict[str, float]:
        if not self._samples:
            return {
                "count": 0,
                "min": 0.0,
                "max": 0.0,
                "avg": 0.0,
                "p50": 0.0,
                "p95": 0.0,
                "p99": 0.0,
            }
        sorted_s = sorted(self._samples)
        n = len(sorted_s)

        def pct(p: float) -> float:
            k = (n - 1) * p
            f = math.floor(k)
            c = math.ceil(k)
            if f == c:
                return round(sorted_s[int(k)], 2)
            d0 = sorted_s[int(f)] * (c - k)
            d1 = sorted_s[int(c)] * (k - f)
            return round(d0 + d1, 2)

        return {
            "count": self._count,
            "min": round(self._min if self._min != float("inf") else 0.0, 2),
            "max": round(self._max, 2),
            "avg": round(self._sum / max(1, self._count), 2),
            "p50": pct(0.50),
            "p95": pct(0.95),
            "p99": pct(0.99),
        }

    def reset(self) -> None:
        self._samples.clear()
        self._count = 0
        self._sum = 0.0
        self._min = float("inf")
        self._max = 0.0


def collect_system_resources() -> dict[str, Any]:
    """Collect non-invasive host and process resource utilization metrics."""
    res: dict[str, Any] = {
        "platform": platform.platform(),
        "python_version": platform.python_version(),
        "cpu_count": os.cpu_count() or 1,
        "load_average": None,
        "memory_total_mb": None,
        "memory_available_mb": None,
        "memory_used_pct": None,
        "process_rss_mb": None,
        "process_vms_mb": None,
    }

    # Load average (Unix/Linux)
    if hasattr(os, "getloadavg"):
        try:
            res["load_average"] = [round(x, 2) for x in os.getloadavg()]
        except (OSError, AttributeError):
            pass

    # Linux /proc/meminfo
    if os.path.exists("/proc/meminfo"):
        try:
            mem_info: dict[str, float] = {}
            with open("/proc/meminfo", encoding="utf-8") as f:
                for line in f:
                    parts = line.split(":")
                    if len(parts) == 2:
                        key = parts[0].strip()
                        val_str = parts[1].strip().split()[0]
                        if val_str.isdigit():
                            mem_info[key] = float(val_str)
            if "MemTotal" in mem_info:
                total_mb = mem_info["MemTotal"] / 1024.0
                avail_mb = mem_info.get("MemAvailable", mem_info.get("MemFree", 0.0)) / 1024.0
                res["memory_total_mb"] = round(total_mb, 1)
                res["memory_available_mb"] = round(avail_mb, 1)
                res["memory_used_pct"] = round(
                    ((total_mb - avail_mb) / max(1.0, total_mb)) * 100.0, 1
                )
        except (OSError, ValueError):
            pass

    # Process memory RSS/VMS via /proc/self/status or resource module
    if os.path.exists("/proc/self/status"):
        try:
            with open("/proc/self/status", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("VmRSS:"):
                        val = line.split()[1]
                        res["process_rss_mb"] = round(float(val) / 1024.0, 2)
                    elif line.startswith("VmSize:"):
                        val = line.split()[1]
                        res["process_vms_mb"] = round(float(val) / 1024.0, 2)
        except (OSError, ValueError):
            pass
    else:
        try:
            import resource

            getrusage = getattr(resource, "getrusage", None)
            rusage_self = getattr(resource, "RUSAGE_SELF", 0)
            if callable(getrusage):
                usage = getrusage(rusage_self)
                maxrss = getattr(usage, "ru_maxrss", 0)
                res["process_rss_mb"] = round(
                    maxrss
                    / (1024.0 if sys.platform != "darwin" else 1024.0 * 1024.0),
                    2,
                )
        except (ImportError, AttributeError, OSError):
            pass

    return res


class GatewayMetrics:
    """Thread-safe in-memory metric collector for the Voice Gateway."""

    def __init__(self) -> None:
        self._lock: threading.Lock = threading.Lock()
        self._total_sessions_created: int = 0
        self._total_sessions_closed: int = 0
        self._total_connection_failures: int = 0
        self._total_disconnects: int = 0
        self._total_frames_received: int = 0
        self._total_frames_sent: int = 0
        self._total_frames_dropped: int = 0
        self._total_queue_overflows: int = 0
        self._total_interruptions: int = 0
        self._total_rate_limited: int = 0
        self._total_heartbeat_timeouts: int = 0
        self._total_bytes_received: int = 0
        self._total_bytes_sent: int = 0
        self._total_backend_timeouts: int = 0
        self._total_backend_http_errors: int = 0
        self._latencies: dict[str, LatencyTracker] = collections.defaultdict(
            LatencyTracker
        )

    def record_session_created(self) -> None:
        with self._lock:
            self._total_sessions_created += 1

    def record_session_closed(self) -> None:
        with self._lock:
            self._total_sessions_closed += 1

    def record_connection_failure(self) -> None:
        with self._lock:
            self._total_connection_failures += 1

    def record_disconnect(self) -> None:
        with self._lock:
            self._total_disconnects += 1

    def record_frame_received(self, byte_count: int = 0) -> None:
        with self._lock:
            self._total_frames_received += 1
            self._total_bytes_received += byte_count

    def record_frame_sent(self, byte_count: int = 0) -> None:
        with self._lock:
            self._total_frames_sent += 1
            self._total_bytes_sent += byte_count

    def record_frame_dropped(self) -> None:
        with self._lock:
            self._total_frames_dropped += 1

    def record_queue_overflow(self) -> None:
        with self._lock:
            self._total_queue_overflows += 1

    def record_interruption(self) -> None:
        with self._lock:
            self._total_interruptions += 1

    def record_rate_limited(self) -> None:
        with self._lock:
            self._total_rate_limited += 1

    def record_heartbeat_timeout(self) -> None:
        with self._lock:
            self._total_heartbeat_timeouts += 1

    def record_backend_timeout(self) -> None:
        with self._lock:
            self._total_backend_timeouts += 1

    def record_backend_http_error(self) -> None:
        with self._lock:
            self._total_backend_http_errors += 1

    def record_latency(self, metric_name: str, duration_ms: float) -> None:
        """Record a latency measurement in milliseconds under metric_name."""
        with self._lock:
            self._latencies[metric_name].record(duration_ms)

    def get_latency_summary(self) -> dict[str, dict[str, float]]:
        """Return percentiles summary for all tracked latency metrics."""
        with self._lock:
            return {
                name: tracker.get_summary() for name, tracker in self._latencies.items()
            }

    def get_snapshot(self) -> dict[str, Any]:
        """Return a snapshot of current telemetry metrics."""
        with self._lock:
            latencies = {
                name: tracker.get_summary() for name, tracker in self._latencies.items()
            }
            return {
                "sessions_created": self._total_sessions_created,
                "sessions_closed": self._total_sessions_closed,
                "active_sessions": max(
                    0, self._total_sessions_created - self._total_sessions_closed
                ),
                "connection_failures": self._total_connection_failures,
                "disconnects": self._total_disconnects,
                "frames_received": self._total_frames_received,
                "frames_sent": self._total_frames_sent,
                "frames_dropped": self._total_frames_dropped,
                "queue_overflows": self._total_queue_overflows,
                "interruptions": self._total_interruptions,
                "rate_limited_connections": self._total_rate_limited,
                "heartbeat_timeouts": self._total_heartbeat_timeouts,
                "bytes_received": self._total_bytes_received,
                "bytes_sent": self._total_bytes_sent,
                "backend_timeouts": self._total_backend_timeouts,
                "backend_http_errors": self._total_backend_http_errors,
                "latencies": latencies,
                "system_resources": collect_system_resources(),
            }

    def reset(self) -> None:
        """Reset all metrics (primarily for test harnesses)."""
        with self._lock:
            self._total_sessions_created = 0
            self._total_sessions_closed = 0
            self._total_connection_failures = 0
            self._total_disconnects = 0
            self._total_frames_received = 0
            self._total_frames_sent = 0
            self._total_frames_dropped = 0
            self._total_queue_overflows = 0
            self._total_interruptions = 0
            self._total_rate_limited = 0
            self._total_heartbeat_timeouts = 0
            self._total_bytes_received = 0
            self._total_bytes_sent = 0
            self._total_backend_timeouts = 0
            self._total_backend_http_errors = 0
            self._latencies.clear()


# Global metrics collector singleton
_global_metrics: GatewayMetrics | None = None


def get_gateway_metrics() -> GatewayMetrics:
    """Return the global GatewayMetrics collector instance."""
    global _global_metrics
    if _global_metrics is None:
        _global_metrics = GatewayMetrics()
    return _global_metrics

