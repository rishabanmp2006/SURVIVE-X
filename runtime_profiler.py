"""SURVIVE-X Integrated Lightweight Runtime Profiler (Stage 6.2.4).

Records bounded ring-buffer telemetry across host rendering, Router Bridge RPC,
MCU instrumentation, compass/joystick acquisition, and AI inference.
Clearly distinguishes host-side metrics, instrumented MCU metrics, and
uninstrumented physical TFT pixel latency.
"""
from collections import deque
import os
import resource
import statistics
import time
from typing import Any, Deque, Dict, Optional


def _percentile(values: list[float], pct: float) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 2)


class RuntimeProfiler:
    """Bounded, low-overhead runtime profiler for SURVIVE-X."""

    def __init__(self, maxlen: int = 200):
        self.maxlen = maxlen
        self.started_mono = time.monotonic()
        self.touch_dispatch_ms: Deque[float] = deque(maxlen=maxlen)
        self.frame_duration_ms: Deque[float] = deque(maxlen=maxlen)
        self.rpc_latency_ms: Deque[float] = deque(maxlen=maxlen)
        self.compass_ages_ms: Deque[float] = deque(maxlen=maxlen)
        self.full_frames = 0
        self.delta_frames = 0
        self.dropped_frames = 0
        self.coalesced_frames = 0
        self.ai_ttft_ms: Optional[float] = None
        self.ai_tps: Optional[float] = None
        self._last_cpu_t = time.process_time()
        self._last_wall_t = time.monotonic()

    def record_touch_dispatch(self, latency_ms: float) -> None:
        self.touch_dispatch_ms.append(float(latency_ms))

    def record_frame(self, duration_ms: float, is_delta: bool) -> None:
        self.frame_duration_ms.append(float(duration_ms))
        if is_delta:
            self.delta_frames += 1
        else:
            self.full_frames += 1

    def record_rpc(self, latency_ms: float) -> None:
        self.rpc_latency_ms.append(float(latency_ms))

    def record_compass_age(self, age_ms: float) -> None:
        self.compass_ages_ms.append(float(age_ms))

    def host_resources(self) -> Dict[str, Any]:
        now_wall = time.monotonic()
        now_cpu = time.process_time()
        dw = max(1e-6, now_wall - self._last_wall_t)
        cpu_pct = round(100.0 * (now_cpu - self._last_cpu_t) / dw, 1)
        self._last_wall_t = now_wall
        self._last_cpu_t = now_cpu
        rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # macOS reports ru_maxrss in bytes; Linux reports in KiB
        rss_mb = round(rss_kb / (1024 * 1024) if os.uname().sysname == "Darwin" else rss_kb / 1024, 2)
        return {"cpu_pct": cpu_pct, "rss_mb": rss_mb}

    def summarize(self, link=None, ai_worker=None) -> Dict[str, Any]:
        mcu = link.get_magnetometer_telemetry() if link else None
        touch_list = list(self.touch_dispatch_ms)
        if not touch_list and link and getattr(link, "touch_latencies_ms", None):
            touch_list = list(link.touch_latencies_ms)
        frame_list = list(self.frame_duration_ms)
        if not frame_list and link and getattr(link, "frame_latencies_ms", None):
            frame_list = list(link.frame_latencies_ms)
        comp_list = list(self.compass_ages_ms)
        if not comp_list and link and getattr(link, "compass_ages_ms", None):
            comp_list = list(link.compass_ages_ms)

        bottlenecks = []
        p95_touch = _percentile(touch_list, 95)
        if p95_touch is not None and p95_touch > 100.0:
            bottlenecks.append(f"Touch dispatch P95 {p95_touch}ms > 100ms")
        p95_frame = _percentile(frame_list, 95)
        if p95_frame is not None and p95_frame > 200.0:
            bottlenecks.append(f"Frame presentation P95 {p95_frame}ms > 200ms")
        if isinstance(mcu, dict):
            if mcu.get("render_max_ms", 0) > 120:
                bottlenecks.append(f"MCU render max {mcu['render_max_ms']}ms > 120ms")
            if mcu.get("err", 0) > 0:
                bottlenecks.append(f"I2C errors detected ({mcu['err']})")
            if mcu.get("mag_gap_max_ms", 0) > 500:
                bottlenecks.append(f"Compass gap max {mcu['mag_gap_max_ms']}ms > 500ms")
        if link and getattr(link, "dropped_touches", 0) > 0:
            bottlenecks.append(f"Dropped touches: {link.dropped_touches}")

        return {
            "scope": {
                "host_metrics": True,
                "mcu_instrumented": isinstance(mcu, dict),
                "physical_tft_latency_measured": False,
            },
            "host": {
                **self.host_resources(),
                "touch_median_ms": round(statistics.median(touch_list), 2) if touch_list else None,
                "touch_p95_ms": p95_touch,
                "frame_median_ms": round(statistics.median(frame_list), 2) if frame_list else None,
                "frame_p95_ms": p95_frame,
                "full_frames": self.full_frames,
                "delta_frames": self.delta_frames,
                "dropped_frames": self.dropped_frames,
                "coalesced_frames": self.coalesced_frames,
                "compass_age_p95_ms": _percentile(comp_list, 95),
            },
            "bridge": {
                "compass_coalesced": getattr(link, "coalesced_compass", 0) if link else 0,
                "stale_compass": getattr(link, "stale_compass_samples", 0) if link else 0,
                "dropped_touches": getattr(link, "dropped_touches", 0) if link else 0,
                "input_queue_max_ms": getattr(link, "max_input_delay_ms", 0) if link else 0,
            },
            "mcu": mcu,
            "ai": {
                "status": getattr(ai_worker, "status", None) if ai_worker else None,
                "startup_s": getattr(ai_worker, "startup_seconds", None) if ai_worker else None,
                "response_s": getattr(ai_worker, "response_seconds", None) if ai_worker else None,
                "ttft_ms": self.ai_ttft_ms,
                "tps": self.ai_tps,
            },
            "bottlenecks": bottlenecks or ["None detected in sampled window"],
        }
