"""Quality checks for matched, stationary-camera measurements."""

from itertools import combinations
from statistics import mean


def scene(path):
    from PIL import Image

    with Image.open(path) as image:
        w, h = image.size
        crop = image.crop((w // 6, h // 6, w * 5 // 6, h * 5 // 6))
        return list(crop.convert("RGB").resize((24, 14), Image.Resampling.BOX).tobytes())


def difference(a, b):
    if not a or len(a) != len(b):
        raise ValueError("incompatible scene fingerprints")
    return mean(abs(x - y) for x, y in zip(a, b)) / 255


def validate(report):
    flags = []
    if report.get("diagnosticOnly") is not None:
        flags.append("Captura de diagnóstico")
    if any(t.get("status") != 0 for t in report.get("thermal", [])):
        flags.append("Intervención térmica o estado desconocido")
    if report.get("missingGpuCounters"):
        flags.append("Faltan contadores de hardware")
    if report.get("turnip") or report.get("frameLinks"):
        flags.append("Captura profunda con instrumentación de comandos")
    if report.get("displayLink", {}).get("unmatched"):
        flags.append("Hay presentaciones sin token verificado")
    if report.get("cpuFunctions", {}).get("unknownThread"):
        flags.append("Hay muestras de hilos sin verificar")
    if report.get("cpuFunctions", {}).get("samples") == 0:
        flags.append("No hay muestras de CPU en la ventana")
    if report.get("excludedIntervals"):
        flags.append("Se recortaron extremos fuera de la ventana común")
    return dict(warnings=flags)


def compare(reports, images, max_temp_delta=1.0, max_difference=0.065):
    if len(reports) < 2 or len(reports) != len(images) or max_temp_delta < 0 or not 0 <= max_difference <= 1:
        raise ValueError("need one pair of scene fingerprints per run and valid limits")
    flags = []
    temps = []
    caps = set()
    for key in ("app", "device", "output", "refreshHz"):
        if any(
            not r["identity"].get(key) or r["identity"][key] != reports[0]["identity"][key] for r in reports
        ):
            flags.append(key)
    for key in ("targetFps", "refreshPeriodsNs"):
        if any(r["screen"][key] != reports[0]["screen"][key] for r in reports):
            flags.append(key)
    for r in reports:
        if len(r.get("thermal", [])) != 2:
            flags.append("missingThermal")
        if len(r["screen"]["refreshPeriodsNs"]) != 1:
            flags.append("mixedRefresh")
        flags.extend(validate(r)["warnings"])
        for t in r.get("thermal", []):
            if t.get("batteryC") is None:
                flags.append("missingTemperature")
            else:
                temps.append(t["batteryC"])
            caps.add(tuple(sorted((k, v.get("maxKHz")) for k, v in t.get("cpu", {}).items())))
    if len(caps) > 1 or not all(caps):
        flags.append("cpuCaps")
    span = max(temps) - min(temps) if temps else None
    if span is not None and span > max_temp_delta:
        flags.append("temperature")
    if any(len(pair) != 2 or not all(pair) for pair in images):
        flags.append("missingScene")
        delta = None
    else:
        delta = max(difference(a, b) for a, b in combinations([i for pair in images for i in pair], 2))
        if delta > max_difference:
            flags.append("scene")

    def instrumentation(r):
        request = r.get("counterRequest", {})
        return (
            r["mode"],
            request.get("producer"),
            request.get("periodNs"),
            sorted(request.get("counters", {})),
            r.get("cpuSampling", {}).get("hz"),
            "temporaryEngine" in r,
        )

    if any(instrumentation(r) != instrumentation(reports[0]) for r in reports):
        flags.append("instrumentation")
    return dict(
        accepted=not flags,
        reasons=sorted(set(flags)),
        maxSceneDistance=delta,
        temperatureSpanC=span,
        limits=dict(scene=max_difference, temperatureC=max_temp_delta),
    )
