"""Validate a formal .itest-session without opening either device."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

from electronic_load_gui.services.integrated_session_package import IntegratedSessionPackage
from electronic_load_gui.services.integrated_test_store import IntegratedTestStore


def check_session(package: Path) -> dict:
    with TemporaryDirectory(prefix="check-itest-") as folder:
        with IntegratedTestStore(Path(folder) / "verify.sqlite3") as store:
            identifier, _ = IntegratedSessionPackage().restore(store, package)
            session = store.session(identifier)
            counts = {kind: sum(1 for _ in store.events(identifier, kind))
                      for kind in ("measurement", "analog_sample", "protocol_event")}
            return {"session_id": identifier, "name": session["name"], "status": session["status"],
                    "duration_seconds": session["duration_ns"] / 1e9, "records": session["written"],
                    "capture_id": session["capture_id"], "counts": counts, "dropped": session["dropped"],
                    "capture_sha256": store.capture_digest(identifier)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(check_session(args.package), ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError, TypeError, BadZipFile) as exc:
        parser.exit(1, f"校验失败，{exc}\n")
