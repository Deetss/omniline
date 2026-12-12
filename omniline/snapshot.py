"""Atomic JSON usage snapshots for external status-bar consumers.

Each adapter records its latest normalized rate-limit/quota payload here
(an Orca status bar plugin, for example) without clobbering the other
harness's entry. Writes are atomic (temp file + os.replace) and every
failure is swallowed: a snapshot problem must never break a statusline
render.
"""
import json
import os
import tempfile
import time


def snapshot_path():
    override = os.environ.get("OMNILINE_SNAPSHOT_PATH")
    if override:
        return os.path.expanduser(override)
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(base, "omniline", "usage.json")


def record(harness, entry, now=None):
    try:
        if not isinstance(harness, str) or not harness:
            return False
        if not isinstance(entry, dict):
            return False

        ts = float(time.time() if now is None else now)
        target = snapshot_path()
        parent = os.path.dirname(target) or "."

        harnesses = {}
        if os.path.exists(target):
            try:
                with open(target, encoding="utf-8") as f:
                    existing = json.load(f)
                if isinstance(existing, dict) and isinstance(existing.get("harnesses"), dict):
                    harnesses = existing["harnesses"]
            except Exception:
                harnesses = {}

        harnesses[harness] = dict(entry, updated_at=ts)
        payload = {"version": 1, "updated_at": ts, "harnesses": harnesses}

        os.makedirs(parent, exist_ok=True)

        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=parent,
                prefix=".usage-",
                suffix=".tmp",
                delete=False,
            ) as tmp:
                tmp_path = tmp.name
                json.dump(payload, tmp, indent=2, sort_keys=True)
                tmp.flush()
            os.replace(tmp_path, target)
        except Exception:
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            return False

        return True
    except Exception:
        return False