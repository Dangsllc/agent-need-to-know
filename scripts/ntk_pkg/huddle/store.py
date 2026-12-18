"""Huddle storage: append-only JSONL logs with a hash chain.

Each room has data_dir/huddle/rooms/<room>.jsonl; access, refusals and human
actions go to data_dir/huddle/audit.jsonl. Every record carries `seq`,
`prev_hash` and `hash` (sha256 of the previous hash plus the record's canonical
JSON without `hash`), so an edited, removed or reordered line breaks the chain
at that record and `verify` reports it.

Appends take an exclusive flock on the file, read the last record under the lock
and write one line, so concurrent sessions never lose a post. Do not use
config.atomic_write here: temp-then-rename drops lines written in between.

These logs are not part of ntk's history/undo and nothing here deletes a line.
Hiding a post is a later `tombstone` event that references it.

Tamper-evident, not tamper-proof: every agent runs as the same OS user, so a
determined one could rewrite a whole file. `verify` and the digest, which records
each chain head daily, make that visible.
"""
import fcntl
import hashlib
import json
import os
import re
import time

GENESIS = "0" * 64
ROOM_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
TAIL_BYTES = 1 << 16


def huddle_dir(data_dir):
    return os.path.join(data_dir, "huddle")


def rooms_dir(data_dir):
    return os.path.join(huddle_dir(data_dir), "rooms")


def room_path(data_dir, room):
    if not ROOM_RE.match(room or ""):
        raise ValueError("bad room name: %r" % (room,))
    return os.path.join(rooms_dir(data_dir), room + ".jsonl")


def audit_path(data_dir):
    return os.path.join(huddle_dir(data_dir), "audit.jsonl")


def canonical(rec):
    body = {k: v for k, v in rec.items() if k != "hash"}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def chain_hash(prev, rec):
    return hashlib.sha256((prev + "\n" + canonical(rec)).encode("utf-8")).hexdigest()


def _last_record(f):
    """The last complete record of an open file, None when it is empty, or
    {"_broken": True} when the last line is not valid JSON."""
    f.seek(0, os.SEEK_END)
    end = f.tell()
    size = TAIL_BYTES
    while end:
        start = max(0, end - size)
        f.seek(start)
        lines = f.read(end - start).split(b"\n")
        if start > 0:
            lines = lines[1:]  # the first piece may be the tail of a longer line
        lines = [l for l in lines if l.strip()]
        if lines:
            try:
                return json.loads(lines[-1].decode("utf-8"))
            except ValueError:
                return {"_broken": True}
        if start == 0:
            break
        size *= 2
    return None


def append(path, rec):
    """Append `rec` (a dict without seq/prev_hash/hash/ts) under an exclusive lock.
    -> the stored record. Refuses to extend a chain whose last line is unreadable."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "r+b") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            last = _last_record(f)
            if last and last.get("_broken"):
                raise IOError("%s: last line is not valid JSON; run `ntk huddle verify`" % path)
            out = dict(rec)
            out["seq"] = (last["seq"] + 1) if last else 1
            out["ts"] = out.get("ts") or round(time.time(), 3)
            out["prev_hash"] = last["hash"] if last else GENESIS
            out["hash"] = chain_hash(out["prev_hash"], out)
            f.seek(0, os.SEEK_END)
            f.write((json.dumps(out, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
            return out
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def read_all(path):
    """Every record in order (shared lock). Unparseable lines come back as
    {"_broken": True, "line": n} so callers can show them without crashing."""
    try:
        f = open(path, "rb")
    except OSError:
        return []
    out = []
    with f:
        fcntl.flock(f, fcntl.LOCK_SH)
        try:
            for n, raw in enumerate(f, 1):
                if not raw.strip():
                    continue
                try:
                    out.append(json.loads(raw.decode("utf-8")))
                except ValueError:
                    out.append({"_broken": True, "line": n})
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)
    return out


def verify(path):
    """Check one file's chain. -> {"ok", "records", "head", "error"}."""
    prev, n = GENESIS, 0
    for rec in read_all(path):
        n += 1
        if rec.get("_broken"):
            return {"ok": False, "records": n, "head": prev, "error": "line %d is not valid JSON" % rec["line"]}
        if rec.get("seq") != n:
            return {"ok": False, "records": n, "head": prev,
                    "error": "record %d has seq %r (a line was removed, added or reordered)" % (n, rec.get("seq"))}
        if rec.get("prev_hash") != prev:
            return {"ok": False, "records": n, "head": prev, "error": "record %d does not follow record %d" % (n, n - 1)}
        if chain_hash(prev, rec) != rec.get("hash"):
            return {"ok": False, "records": n, "head": prev, "error": "record %d was edited after it was written" % n}
        prev = rec["hash"]
    return {"ok": True, "records": n, "head": prev, "error": None}


def list_room_files(data_dir):
    d = rooms_dir(data_dir)
    try:
        return sorted(n[:-6] for n in os.listdir(d) if n.endswith(".jsonl") and ROOM_RE.match(n[:-6]))
    except OSError:
        return []
