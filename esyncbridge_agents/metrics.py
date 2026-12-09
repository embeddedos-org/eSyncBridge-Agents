"""A tiny thread-safe Prometheus registry: counters, gauges and histograms with labels, no extra dependency.

Public API (safe to call from any thread, any module; syncbridge may import this lazily):
  metrics.inc("deliveries_total", "Messages delivered", platform="slack", outcome="ok")
  metrics.observe("delivery_seconds", "Time to deliver", 0.42, platform="slack")
  metrics.set_gauge("queue_depth", "Pending retries", 3)
  metrics.render()  -> Prometheus text exposition format 0.0.4

Bounded by design: names and label names are validated, a metric keeps the label names it was first used with,
label values are truncated to MAX_LABEL_VALUE characters, and each metric holds at most MAX_SERIES label sets.
Extra series are dropped (counted in metrics_series_dropped_total) instead of growing memory without limit.
Misuse (bad name, changed label names or type) raises ValueError, so it shows up in tests, not production data.
Values live in this process only; a multi-process deployment exposes one set per process.
"""
from __future__ import annotations

import logging
import math
import re
import threading
import time
from bisect import bisect_left
from collections.abc import Iterable, Sequence

log = logging.getLogger(__name__)

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
MAX_SERIES = 1000
MAX_LABEL_VALUE = 128
DEFAULT_BUCKETS: tuple[float, ...] = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0)
DROPPED = "metrics_series_dropped_total"
PROCESS_START = time.time()  # first import of this module, i.e. process start for the gateway

_NAME = re.compile(r"^[a-zA-Z_:][a-zA-Z0-9_:]*$")
_LABEL = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
_RESERVED = {"le", "quantile"}

LabelKey = tuple[str, ...]


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _escape_help(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n")


def _number(value: float) -> str:
    if math.isinf(value):
        return "+Inf" if value > 0 else "-Inf"
    if math.isnan(value):
        return "NaN"
    return str(int(value)) if float(value).is_integer() and abs(value) < 2**53 else repr(float(value))


def _labels(names: Sequence[str], values: Sequence[str], extra: str = "") -> str:
    parts = [f'{n}="{_escape_label(v)}"' for n, v in zip(names, values, strict=True)]
    if extra:
        parts.append(extra)
    return "{" + ",".join(parts) + "}" if parts else ""


class _Metric:
    def __init__(self, name: str, kind: str, help_text: str, label_names: tuple[str, ...],
                 buckets: tuple[float, ...] = ()):
        self.name, self.kind, self.help, self.label_names, self.buckets = name, kind, help_text, label_names, buckets
        self.values: dict[LabelKey, float] = {}  # counter / gauge
        self.hist: dict[LabelKey, list[float]] = {}  # histogram: per-bucket counts..., sum, count

    def series(self) -> int:
        return len(self.hist) if self.kind == "histogram" else len(self.values)

    def lines(self) -> Iterable[str]:
        yield f"# HELP {self.name} {_escape_help(self.help)}"
        yield f"# TYPE {self.name} {self.kind}"
        if self.kind != "histogram":
            for key, value in sorted(self.values.items()):
                yield f"{self.name}{_labels(self.label_names, key)} {_number(value)}"
            return
        for key, data in sorted(self.hist.items()):
            cumulative = 0.0
            for bound, count in zip((*self.buckets, math.inf), data, strict=False):
                cumulative += count
                le = f'le="{_number(bound)}"'
                yield f"{self.name}_bucket{_labels(self.label_names, key, le)} {_number(cumulative)}"
            yield f"{self.name}_sum{_labels(self.label_names, key)} {_number(data[-2])}"
            yield f"{self.name}_count{_labels(self.label_names, key)} {_number(data[-1])}"


class Registry:
    def __init__(self, max_series: int = MAX_SERIES):
        self.max_series = max_series
        self._lock = threading.Lock()
        self._metrics: dict[str, _Metric] = {}
        self._warned: set[str] = set()

    def _get(self, name: str, kind: str, help_text: str, labels: dict[str, object],
             buckets: tuple[float, ...] = ()) -> tuple[_Metric, LabelKey] | None:
        """Find or create the metric and the series key. Caller holds the lock. None = series dropped."""
        if not _NAME.match(name) or name.startswith("__"):
            raise ValueError(f"Invalid metric name {name!r}")
        names = tuple(sorted(labels))
        for label in names:
            if not _LABEL.match(label) or label.startswith("__") or (kind == "histogram" and label in _RESERVED):
                raise ValueError(f"Invalid label name {label!r} for metric {name}")
        metric = self._metrics.get(name)
        if metric is None:
            metric = self._metrics[name] = _Metric(name, kind, help_text, names, buckets)
        elif metric.kind != kind:
            raise ValueError(f"Metric {name} is a {metric.kind}, not a {kind}")
        elif metric.label_names != names:
            raise ValueError(f"Metric {name} uses labels {metric.label_names}, got {names}")
        key = tuple(str(labels[n])[:MAX_LABEL_VALUE] for n in names)
        known = key in (metric.hist if kind == "histogram" else metric.values)
        if not known and metric.series() >= self.max_series:
            if name not in self._warned:
                self._warned.add(name)
                log.warning("Metric %s reached %d label sets; dropping new ones", name, self.max_series)
            if name != DROPPED:
                dropped = self._get(DROPPED, "counter", "Metric samples dropped because a metric had too many "
                                    "label sets.", {"metric": name})
                if dropped is not None:
                    dropped[0].values[dropped[1]] = dropped[0].values.get(dropped[1], 0.0) + 1
            return None
        return metric, key

    def inc(self, name: str, help_text: str, value: float = 1, **labels: object) -> None:
        """Add to a counter (names should end in _total). Negative values are refused: counters only go up."""
        if value < 0 or math.isnan(value):
            raise ValueError("Counters can only increase")
        with self._lock:
            found = self._get(name, "counter", help_text, labels)
            if found is not None:
                metric, key = found
                metric.values[key] = metric.values.get(key, 0.0) + value

    def set_gauge(self, name: str, help_text: str, value: float, **labels: object) -> None:
        with self._lock:
            found = self._get(name, "gauge", help_text, labels)
            if found is not None:
                found[0].values[found[1]] = float(value)

    def observe(self, name: str, help_text: str, value: float, buckets: Sequence[float] | None = None,
                **labels: object) -> None:
        """Record one observation in a histogram. Buckets are fixed by the first call for that name."""
        if math.isnan(value):
            return
        chosen = tuple(sorted(float(b) for b in (buckets or DEFAULT_BUCKETS) if math.isfinite(b)))
        with self._lock:
            found = self._get(name, "histogram", help_text, labels, chosen)
            if found is None:
                return
            metric, key = found
            data = metric.hist.get(key)
            if data is None:
                data = metric.hist[key] = [0.0] * (len(metric.buckets) + 3)
            data[bisect_left(metric.buckets, value)] += 1  # index len(buckets) is the +Inf bucket
            data[-2] += value
            data[-1] += 1

    def render(self) -> str:
        with self._lock:
            lines = [line for name in sorted(self._metrics) for line in self._metrics[name].lines()]
        return "\n".join(lines) + "\n" if lines else ""

    def clear(self) -> None:
        with self._lock:
            self._metrics.clear()
            self._warned.clear()


REGISTRY = Registry()


def inc(name: str, help_text: str, value: float = 1, **labels: object) -> None:
    REGISTRY.inc(name, help_text, value, **labels)


def observe(name: str, help_text: str, value: float, buckets: Sequence[float] | None = None, **labels: object) -> None:
    REGISTRY.observe(name, help_text, value, buckets, **labels)


def set_gauge(name: str, help_text: str, value: float, **labels: object) -> None:
    REGISTRY.set_gauge(name, help_text, value, **labels)


def render() -> str:
    return REGISTRY.render()
