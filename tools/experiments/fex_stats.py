"""Delta of two FEX SHMStats v2 snapshots of the same Windows process on AArch64."""

import argparse
import json
import struct
from pathlib import Path


HEADER = struct.Struct('<BBH48sII4x')
SLOT = struct.Struct('<II12Q8x')
COUNTERS = ('jitTicks', 'signalTicks', 'sigbus', 'smc', 'floatFallback', 'cacheMiss',
            'cacheReadLockTicks', 'cacheWriteLockTicks', 'jitCount', 'diskHit', 'diskMiss', 'diskLookupTicks')


def snapshot(data):
    if len(data) < HEADER.size:
        raise ValueError('Truncated FEX header')
    version, abi, stride, build, offset, size = HEADER.unpack_from(data)
    if version != 2 or abi not in (2, 3) or stride != SLOT.size or not HEADER.size <= size <= len(data):
        raise ValueError('Expected complete SHMStats v2 for ARM64EC or WOW64')
    entries = {}
    seen = set()
    while offset:
        if offset in seen or offset < HEADER.size or offset % 16 or offset + stride > size:
            raise ValueError('Invalid thread slot')
        seen.add(offset)
        nxt, tid, *counts = SLOT.unpack_from(data, offset)
        if tid:
            if tid in entries:
                raise ValueError('Duplicate TID')
            entries[tid] = (offset, counts)
        offset = nxt
    return (abi, build.split(b'\0')[0].decode('ascii')), entries


def delta(before, after, hz):
    identity, start = snapshot(before)
    other, end = snapshot(after)
    if hz <= 0 or identity != other:
        raise ValueError('Expected matching FEX builds and positive CNTFRQ_EL0')
    rows = []
    for tid in start.keys() & end.keys():
        slot, old = start[tid]
        current, new = end[tid]
        counts = [y - x for x, y in zip(old, new)]
        if slot == current and min(counts) >= 0:
            rows.append(counts)
    if not rows:
        raise ValueError('No stable thread slots')
    totals = dict(zip(COUNTERS, map(sum, zip(*rows))))
    return dict(build=identity[1], cntfrq=hz, startThreads=len(start), endThreads=len(end),
                comparedThreads=len(rows), counters=totals,
                aggregateJitMs=round(totals['jitTicks'] * 1000 / hz, 3),
                maxThreadJitMs=round(max(row[0] for row in rows) * 1000 / hz, 3))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('before', type=Path)
    parser.add_argument('after', type=Path)
    parser.add_argument('--cntfrq', type=int, required=True)
    args = parser.parse_args()
    print(json.dumps(delta(args.before.read_bytes(), args.after.read_bytes(), args.cntfrq), indent=2))
