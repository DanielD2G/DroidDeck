"""Standalone, offline trace viewer. No trace strings are parsed as markup."""

import json
from pathlib import Path


def render(data):
    keys = (
        "screen",
        "identity",
        "thermal",
        "displayLink",
        "gpuByUid",
        "compositionAfter",
        "cpuFunctions",
        "fexSampler",
        "topThreads",
        "deviceMemory",
        "memory",
        "turnip",
        "wakePaths",
        "proxyToSubmit",
        "missingGpuCounters",
        "excludedIntervals",
        "gpuReplay",
        "validation",
    )
    view = {k: data[k] for k in keys if k in data}
    view["frames"] = [{k: v for k, v in f.items() if k not in ("deviceGpu",)} for f in data["frames"]]
    view["gates"] = data.get("outputPaths", {}).get("gates", {})
    view["links"] = {k: v for k, v in data.get("frameLinks", {}).items() if k != "presents"}
    view["counters"] = [
        (v["name"], v["summary"]["mean"], v["unit"]) for v in data.get("deviceGpuCounters", {}).values()
    ]
    view["regions"] = list(data.get("regionCounters", {}).get("tracks", {}).values())
    raw = json.dumps(view, ensure_ascii=True, allow_nan=False, separators=(",", ":")).replace("<", "\\u003c")
    return Path(__file__).with_suffix(".html").read_text().replace("__TRACE__", raw)
