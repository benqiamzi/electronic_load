"""Verify the files and counters in a finalized prototype session directory."""

import argparse
from contextlib import ExitStack
import csv
from hashlib import file_digest
from heapq import merge
import json
from pathlib import Path


DATA_FILES = ("load_measurements.csv", "drpd_telemetry.csv", "pd_events.jsonl", "system_events.jsonl")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_session(path: Path) -> dict:
    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    metadata = json.loads((path / "metadata.json").read_text(encoding="utf-8"))
    require(manifest["format_version"] == 1 and manifest["status"] == metadata["status"] == "FINALIZED",
            "会话未完整结束或版本不受支持")
    require(manifest["session_id"] == metadata["session_id"], "会话 ID 不一致")
    require(manifest["received"] == manifest["written"] and manifest["dropped"] == manifest["pending"] == 0,
            "接收、写入或排空计数不一致")
    require(set(manifest["files"]) == {*DATA_FILES, "metadata.json", "recorder.log"}, "文件清单不完整")
    for name, info in manifest["files"].items():
        file = path / name
        with file.open("rb") as source:
            require(file.stat().st_size == info["size_bytes"], f"文件大小不匹配，{name}")
            require(file_digest(source, "sha256").hexdigest() == info["sha256"], f"SHA-256 不匹配，{name}")

    counts = dict.fromkeys(DATA_FILES, 0)

    def rows(name, stream):
        data = csv.DictReader(stream) if name.endswith(".csv") else map(json.loads, stream)
        for row in data:
            require(row["session_id"] == manifest["session_id"], f"记录会话 ID 不一致，{name}")
            require(int(row["timestamp_monotonic_ns"]) >= metadata["started_monotonic_ns"], "时间戳早于会话开始")
            counts[name] += 1
            yield int(row["sequence"]), row

    with ExitStack() as stack:
        streams = [rows(name, stack.enter_context((path / name).open(encoding="utf-8", newline="")))
                   for name in DATA_FILES]
        last_sequence = 0
        last_event = {}
        for expected, (sequence, row) in enumerate(merge(*streams, key=lambda item: item[0]), 1):
            require(sequence == expected, f"事件序号应为 {expected}，实际为 {sequence}")
            last_sequence, last_event = sequence, row
    require(last_sequence == manifest["last_written_sequence"] == manifest["written"], "最终序号与写入总数不匹配")
    for name, count in counts.items():
        require(count == manifest["files"][name]["records"], f"记录数不匹配，{name}")
    stop = last_event.get("payload", {})
    require(last_event.get("event_type") == "session_stopped" and stop.get("drpd_capture_drained") is True
            and stop.get("drpd_device_queue") == stop.get("drpd_pending") == 0, "缺少 DRPD 排空证据")
    return {"session_id": manifest["session_id"], "status": manifest["status"], "record_counts": counts,
            "written": last_sequence, "pending": 0, "dropped": 0, "sha256_files_verified": len(manifest["files"])}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=Path)
    args = parser.parse_args()
    try:
        result = check_session(args.session)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"校验失败，{exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
