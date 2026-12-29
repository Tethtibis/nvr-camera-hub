#!/usr/bin/env python3
"""
NVR Camera Hub — Module 3: Dahua / Lorex CGI Client
===================================================
Zero-pip HTTP Digest/Basic client for Dahua/Lorex NVRs:
- `mediaFileFind.cgi` with `%20` timestamp encoding (fixes silent Dahua shift bug),
  `VideoStream=Main` filtering, full `findNextFile` pagination, and HTTP 400 handling.
- `global.cgi?action=getCurrentTime` NVR clock-drift check.
- `RPC_Loadfile` authenticated `.dav` stream opener with strict path validation.
"""

from __future__ import annotations

import datetime
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

CLIP_PATH_RE = re.compile(r"^/mnt/dvr/[A-Za-z0-9_./:@\[\]-]+\.dav$")
DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")


def validate_clip_path(rel_path: str) -> str:
    cleaned = rel_path.strip()
    if ".." in cleaned or not CLIP_PATH_RE.match(cleaned):
        raise ValueError("Invalid clip path (must match /mnt/dvr/.../*.dav with no '..').")
    return cleaned


def validate_datetime(value: str, label: str = "timestamp") -> str:
    cleaned = value.strip()
    if not DATETIME_RE.match(cleaned):
        raise ValueError(f"Invalid {label} (expected 'YYYY-MM-DD HH:MM:SS').")
    return cleaned


def dvr_opener(dvr: Dict[str, Any]) -> urllib.request.OpenerDirector:
    mgr = urllib.request.HTTPPasswordMgrWithDefaultRealm()
    base_url = f"http://{dvr['host']}:{dvr.get('http_port', 80)}/"
    mgr.add_password(None, base_url, dvr.get("username", ""), dvr.get("password", ""))
    return urllib.request.build_opener(
        urllib.request.HTTPDigestAuthHandler(mgr),
        urllib.request.HTTPBasicAuthHandler(mgr),
    )


def get_dvr_time(dvr: Dict[str, Any]) -> Optional[str]:
    """Best-effort query of NVR local clock via global.cgi?action=getCurrentTime."""
    url = f"http://{dvr['host']}:{dvr.get('http_port', 80)}/cgi-bin/global.cgi?action=getCurrentTime"
    opener = dvr_opener(dvr)
    try:
        with opener.open(url, timeout=3) as resp:
            m = re.search(r"result=(.+)", resp.read().decode("utf-8", errors="replace"))
            return m.group(1).strip() if m else None
    except Exception:
        return None


def clock_drift_note(nvr_time_str: Optional[str], now: Optional[datetime.datetime] = None) -> str:
    if not nvr_time_str:
        return ""
    try:
        nvr_dt = datetime.datetime.strptime(nvr_time_str, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return ""
    ref = now or datetime.datetime.now()
    diff_min = round((nvr_dt - ref).total_seconds() / 60)
    if abs(diff_min) < 2:
        return ""
    sign = "+" if diff_min > 0 else ""
    return f"NVR clock: {nvr_time_str[11:16]} ({sign}{diff_min}m vs server)"


def parse_find_next_body(body: str, channel: int) -> Tuple[int, List[Dict[str, Any]]]:
    """Parse one `findNextFile` CGI response page into (found_count, main_stream_clips)."""
    found_m = re.search(r"^found=(\d+)", body, re.MULTILINE)
    found = int(found_m.group(1)) if found_m else 0
    if found == 0:
        return 0, []

    items: Dict[int, Dict[str, str]] = {}
    for line in body.splitlines():
        m = re.match(r"items\[(\d+)\]\.([^=]+)=(.*)", line.strip())
        if m:
            idx, k, v = int(m.group(1)), m.group(2), m.group(3).strip()
            items.setdefault(idx, {})[k] = v

    parsed: List[Dict[str, Any]] = []
    for idx in sorted(items.keys()):
        it = items[idx]
        fp = it.get("FilePath", "")
        if not fp:
            continue
        vstream = it.get("VideoStream", "")
        if vstream and vstream.lower() != "main":
            continue
        size_b = int(it.get("Length", "0") or "0")
        parsed.append({
            "channel": channel,
            "start": it.get("StartTime", ""),
            "end": it.get("EndTime", ""),
            "event": it.get("Events[0]", it.get("Flags[0]", "Record")),
            "size_mb": round(size_b / (1024 * 1024), 2),
            "path": fp,
        })
    return found, parsed


def search_dvr_clips(
    dvr: Dict[str, Any],
    channel: int,
    start_dt: str,
    end_dt: str,
    *,
    max_clips: int = 500,
) -> Tuple[List[Dict[str, Any]], bool]:
    """Query Dahua/Lorex mediaFileFind.cgi (Main stream, full pagination)."""
    start_clean = validate_datetime(start_dt, "start")
    end_clean = validate_datetime(end_dt, "end")
    base = f"http://{dvr['host']}:{dvr.get('http_port', 80)}/cgi-bin/mediaFileFind.cgi"
    opener = dvr_opener(dvr)
    oid = None
    try:
        with opener.open(f"{base}?action=factory.create", timeout=6) as resp:
            m = re.search(r"result=(\S+)", resp.read().decode("utf-8", errors="replace"))
            if not m:
                raise RuntimeError("Failed to create mediaFileFind session on NVR.")
            oid = m.group(1).strip()

        # CRITICAL: Dahua mediaFileFind.cgi requires %20 (not '+') in StartTime/EndTime
        q = urllib.parse.urlencode(
            {
                "action": "findFile",
                "object": oid,
                "condition.Channel": str(channel),
                "condition.StartTime": start_clean,
                "condition.EndTime": end_clean,
                "condition.VideoStream": "Main",
            },
            quote_via=urllib.parse.quote,
        )
        try:
            with opener.open(f"{base}?{q}", timeout=8) as resp:
                if "OK" not in resp.read().decode("utf-8", errors="replace"):
                    return [], False
        except urllib.error.HTTPError as exc:
            if exc.code == 400:
                return [], False
            raise

        clips: List[Dict[str, Any]] = []
        seen_paths: set[str] = set()
        truncated = False

        for _page in range(50):
            with opener.open(f"{base}?action=findNextFile&object={oid}&count=64", timeout=10) as resp:
                body = resp.read().decode("utf-8", errors="replace")
            found, page_clips = parse_find_next_body(body, channel)
            if found == 0:
                break
            for clip in page_clips:
                if clip["path"] in seen_paths:
                    continue
                seen_paths.add(clip["path"])
                clips.append(clip)
                if len(clips) >= max_clips:
                    truncated = True
                    break
            if truncated:
                break

        return clips, truncated
    finally:
        if oid:
            for act in ("close", "factory.destroy"):
                try:
                    opener.open(f"{base}?action={act}&object={oid}", timeout=3).read()
                except Exception:
                    pass


def open_clip_stream(dvr: Dict[str, Any], rel_path: str, timeout: int = 15):
    """Open an authenticated HTTP byte stream for a validated `.dav` clip on the NVR."""
    clean_path = validate_clip_path(rel_path)
    url = (
        f"http://{dvr['host']}:{dvr.get('http_port', 80)}"
        f"/cgi-bin/RPC_Loadfile{urllib.parse.quote(clean_path, safe='/')}"
    )
    return dvr_opener(dvr).open(url, timeout=timeout)
