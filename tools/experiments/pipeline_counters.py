"""List GPU counter IDs advertised by the device's Perfetto service."""

import argparse
from collections import defaultdict
import json
import subprocess


def fields(data):
    index = 0

    def integer():
        nonlocal index
        value = 0
        for shift in range(0, 70, 7):
            if index >= len(data):
                break
            byte = data[index]
            index += 1
            value |= (byte & 127) << shift
            if byte < 128:
                return value
        raise ValueError("invalid protobuf varint")

    result = defaultdict(list)
    while index < len(data):
        number, wire = divmod(integer(), 8)
        if not number or wire not in (0, 1, 2, 5):
            raise ValueError("invalid protobuf field")
        if wire == 0:
            result[number].append(integer())
        else:
            size = integer() if wire == 2 else 8 if wire == 1 else 4
            if index + size > len(data):
                raise ValueError("truncated protobuf")
            result[number].append(data[index : index + size])
            index += size
    return result


def catalog(raw):
    # TracingServiceState.data_sources -> DataSource.ds_descriptor -> GpuCounterDescriptor.
    sources = {}
    for source in fields(raw)[2]:
        descriptor = fields(fields(source)[1][0])
        name = descriptor[1][0].decode()
        if not (name == "gpu.counters" or name.startswith("gpu.counters.")):
            continue
        if name in sources:
            raise ValueError("duplicate GPU counter producer")
        gpu = fields(descriptor.get(5, [b""])[0])
        counters = {}
        for spec in gpu[1]:
            row = fields(spec)
            key = row[1][0]
            if key in counters:
                raise ValueError("duplicate GPU counter ID")
            counters[key] = dict(name=row[2][0].decode(), description=row.get(3, [b""])[0].decode())
        sources[name] = dict(
            minPeriodNs=gpu.get(3, [None])[0], maxPeriodNs=gpu.get(4, [None])[0], counters=counters
        )
    return sources


def select(sources, producer, ids, period):
    if producer not in sources:
        raise ValueError("Perfetto GPU counter producer not registered")
    source = sources[producer]
    if (source["minPeriodNs"] or 0) > period or (source["maxPeriodNs"] or period) < period:
        raise ValueError("GPU sampling period outside advertised limits")
    if not ids or not set(ids).issubset(source["counters"]):
        raise ValueError("unknown GPU counter ID")
    return dict(
        producer=producer, periodNs=period, counters={i: source["counters"][i] for i in sorted(set(ids))}
    )


def discover(serial):
    return catalog(
        subprocess.check_output(["adb", "-s", serial, "exec-out", "perfetto", "--query-raw"], timeout=15)
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", required=True)
    print(json.dumps(discover(parser.parse_args().serial), indent=2))
