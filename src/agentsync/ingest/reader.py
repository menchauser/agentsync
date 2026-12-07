"""Incremental, read-only ingestion of source files into raw tables."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from psycopg.types.json import Jsonb


def _strip_nul(obj):
    if isinstance(obj, str):
        return obj.replace("\x00", "�")
    if isinstance(obj, list):
        return [_strip_nul(x) for x in obj]
    if isinstance(obj, dict):
        return {_strip_nul(k): _strip_nul(v) for k, v in obj.items()}
    return obj


def read_new_lines(conn, source: str, path: Path, session_id: str | None) -> int:
    """Store complete lines appended since the last read. Returns rows inserted."""
    try:
        st = path.stat()
    except FileNotFoundError:
        return 0
    key = str(path)
    row = conn.execute(
        "select inode, read_offset, next_line_no from source_file where path=%s", (key,)
    ).fetchone()
    offset, line_no = 0, 0
    if row and row["inode"] == st.st_ino and st.st_size >= row["read_offset"]:
        offset, line_no = row["read_offset"], row["next_line_no"]

    inserted = 0
    if st.st_size > offset:
        with path.open("rb") as fh:
            fh.seek(offset)
            chunk = fh.read(st.st_size - offset)
        end = chunk.rfind(b"\n")
        complete = chunk[: end + 1] if end >= 0 else b""
        rows = []
        pos = offset
        for raw in complete.split(b"\n")[:-1]:
            text = raw.decode("utf-8", errors="replace").rstrip("\r")
            h = hashlib.sha256(raw).hexdigest()
            try:
                data, raw_text = Jsonb(_strip_nul(json.loads(text))), None
            except ValueError:
                data, raw_text = None, text.replace("\x00", "�")
            rows.append((source, key, line_no, pos, h, data, raw_text))
            pos += len(raw) + 1
            line_no += 1
        offset += len(complete)
        with conn.cursor() as cur:
            for r in rows:
                cur.execute(
                    "insert into raw_record(source, file_path, line_no, byte_offset, content_hash, data, raw_text) "
                    "values (%s,%s,%s,%s,%s,%s,%s) on conflict do nothing", r)
                inserted += cur.rowcount

    conn.execute(
        "insert into source_file(path, source, session_id, inode, size, read_offset, next_line_no, last_seen_at) "
        "values (%s,%s,%s,%s,%s,%s,%s, now()) on conflict (path) do update set "
        "source=excluded.source, session_id=excluded.session_id, inode=excluded.inode, size=excluded.size, "
        "read_offset=excluded.read_offset, next_line_no=excluded.next_line_no, last_seen_at=now()",
        (key, source, session_id, st.st_ino, st.st_size, offset, line_no))
    return inserted


def snapshot_file(conn, source: str, path: Path) -> bool:
    """Store a whole-file snapshot if its content changed. Returns True if stored."""
    try:
        data = path.read_bytes()
    except (FileNotFoundError, IsADirectoryError):
        return False
    h = hashlib.sha256(data).hexdigest()
    content = data.decode("utf-8", errors="replace").replace("\x00", "�")
    latest = conn.execute(
        "select content_hash from raw_file where path=%s order by captured_at desc, id desc limit 1",
        (str(path),)).fetchone()
    if latest and latest["content_hash"] == h:
        return False
    conn.execute(
        "insert into raw_file(source, path, content_hash, content, captured_at) "
        "values (%s,%s,%s,%s, clock_timestamp()) "
        "on conflict (path, content_hash) do update set captured_at = clock_timestamp()",
        (source, str(path), h, content))
    return True
