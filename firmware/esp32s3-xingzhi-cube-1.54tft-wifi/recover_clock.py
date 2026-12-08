"""Inspect a copy of LOCKREC. Write timestamp-corrected copies only to a new directory."""
import argparse
from collections import defaultdict
from datetime import datetime
from pathlib import Path
import os
import re
import shutil
import struct
import sys

HEADER = struct.Struct("<IIQqq")
MIN_UTC_MS = 1577836800000
PCM_BYTES_PER_SECOND = 32000


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--clip", help="filename of a clip with a known start time")
    parser.add_argument("--start", help="start of that clip in ISO 8601 with UTC offset")
    parser.add_argument("--output", type=Path, help="new directory for corrected PCM files")
    args = parser.parse_args()
    if bool(args.clip) != bool(args.start):
        parser.error("--clip and --start must be used together")
    if not args.directory.is_dir():
        parser.error("provide the LOCKREC backup directory")
    if args.output and args.output.exists():
        parser.error("--output must be a new directory")
    groups = defaultdict(list)
    anchors = {}
    for path in sorted(args.directory.iterdir()):
        match = re.fullmatch(r"R([0-9A-F]{7})\.PCM", path.name, re.I)
        if not match:
            continue
        try:
            with path.open("rb") as file:
                size = os.fstat(file.fileno()).st_size
                magic, sequence, boot, utc, tick = HEADER.unpack(file.read(HEADER.size))
        except (OSError, struct.error) as err:
            print(f"Skipping {path.name}: {err}", file=sys.stderr)
            continue
        if magic != 0x4C4B5231 or sequence != int(match[1], 16) or tick < 0 or (utc and utc < MIN_UTC_MS):
            print(f"Skipping {path.name}: invalid clip header", file=sys.stderr)
            continue
        if size < HEADER.size + 2:
            print(f"Skipping {path.name}: empty clip", file=sys.stderr)
            continue
        groups[boot].append((path, utc, tick, (size - HEADER.size) & ~1))
        if utc:
            anchors[boot] = utc - tick
    if args.clip:
        matches = [(boot, tick) for boot, clips in groups.items() for path, _, tick, _ in clips
                   if path.name.casefold() == args.clip.casefold()]
        if len(matches) != 1:
            parser.error("anchor clip not found")
        boot, tick = matches[0]
        try:
            at = datetime.fromisoformat(args.start)
        except ValueError:
            parser.error("--start must use ISO 8601, for example 2026-12-07T12:00:00+08:00")
        if at.utcoffset() is None or not MIN_UTC_MS <= at.timestamp() * 1000 <= datetime.now().timestamp() * 1000:
            parser.error("supply an explicit UTC offset and a valid recording date")
        if boot in anchors:
            parser.error("this boot already has a recorded UTC anchor")
        anchors[boot] = round(at.timestamp() * 1000) - tick
    pending = []
    if not groups:
        print("No valid PCM clips found.")
    for boot, clips in groups.items():
        missing = [(path, tick, size) for path, utc, tick, size in clips if not utc]
        seconds = sum(size for _, _, size in missing) // PCM_BYTES_PER_SECOND
        state = "complete" if not missing else ("anchor available" if boot in anchors else "start time needed")
        print(f"{boot:016x}  {clips[0][0].name} .. {clips[-1][0].name}: "
              f"{len(missing)} pending ({seconds // 60}:{seconds % 60:02d}), {state}")
        if boot in anchors:
            pending.extend((path, anchors[boot] + tick) for path, tick, _ in missing)
    if args.output and pending:
        if any(utc < MIN_UTC_MS for _, utc in pending):
            parser.error("invalid reconstructed time")
        args.output.mkdir(exist_ok=False)
        for path, utc in pending:
            target = args.output / path.name
            partial = target.with_suffix(".partial")
            shutil.copyfile(path, partial)
            with partial.open("r+b") as file:
                file.seek(16)
                file.write(struct.pack("<q", utc))
                file.flush()
                os.fsync(file.fileno())
            partial.rename(target)
        print(f"Wrote {len(pending)} corrected copies to {args.output}")
    elif args.output:
        print("No corrected copies were written.")


if __name__ == "__main__":
    main()
