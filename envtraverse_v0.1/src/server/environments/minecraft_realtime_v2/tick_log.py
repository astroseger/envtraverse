"""Read a private Minecraft ticks.bin file or stream it to CSV after a run."""
from __future__ import annotations

import argparse
from collections.abc import Iterator
import csv
from pathlib import Path
import struct
import sys
from typing import BinaryIO, TextIO


HEADER = struct.Struct(">8sq")
RECORD = struct.Struct(">iqq")


def read_tick_log(source: BinaryIO) -> tuple[int, Iterator[tuple[int, int, int]]]:
    """Return the Unix origin (ms) and stream (tick, start_ns, end_ns) through footer validation."""
    header = source.read(HEADER.size)
    if len(header) != HEADER.size:
        raise ValueError("Incomplete tick log header")
    magic, epoch_ms = HEADER.unpack(header)
    if magic != b"MCTICK01":
        raise ValueError("Unknown tick log format")
    return epoch_ms, _records(source)


def _records(source: BinaryIO) -> Iterator[tuple[int, int, int]]:
    count = 0
    missing = 0
    previous_tick = None
    previous_end = 0
    while True:
        record = source.read(RECORD.size)
        if len(record) != RECORD.size:
            raise ValueError(f"Incomplete tick log after {count} records (missing footer or truncated record)")
        tick, start, end = RECORD.unpack(record)
        if tick == -1:
            written, dropped = start, end
            if written != count or source.read(1):
                raise ValueError("Invalid tick log footer")
            if dropped:
                raise ValueError(f"Tick log incomplete: writer fell behind and dropped {dropped} ticks")
            if missing:
                raise ValueError(f"Tick log incomplete: {missing} missing tick numbers")
            return
        if tick < 0 or start < previous_end or end < start or (previous_tick is not None and tick <= previous_tick):
            raise ValueError(f"Invalid timing record for tick {tick}")
        if previous_tick is not None:
            missing += tick - previous_tick - 1
        previous_tick, previous_end = tick, end
        count += 1
        yield tick, start, end


def export_csv(source: BinaryIO, target: TextIO) -> None:
    epoch_ms, records = read_tick_log(source)
    writer = csv.writer(target, lineterminator="\n")
    writer.writerow(("tick", "start_ns", "end_ns", "start_unix_ms", "duration_ms", "interval_ms"))
    previous_tick = None
    previous_start = 0
    for tick, start, end in records:
        interval = ""
        if previous_tick is not None and tick == previous_tick + 1:
            interval = (start - previous_start) / 1_000_000
        writer.writerow((tick, start, end, epoch_ms + start // 1_000_000,
                         (end - start) / 1_000_000, interval))
        previous_tick, previous_start = tick, start


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path, help="path to telemetry/ticks.bin")
    args = parser.parse_args()
    try:
        with args.file.open("rb") as source:
            export_csv(source, sys.stdout)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{args.file}: {error}\n")


if __name__ == "__main__":
    main()
