#!/usr/bin/env python3
"""
NVR Camera Hub — Module 1: Configuration Loader & Credential Sanitizer
======================================================================
Loads NVR/DVR definitions from JSON (never committing real credentials) and
exposes a sanitized metadata view for the browser UI.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

VALID_DVR_TYPES = ("dahua", "tigersecu", "rtsp")
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


@dataclass(frozen=True)
class HubConfig:
    app_title: str
    host: str
    port: int
    go2rtc_port: int
    max_concurrent_remux: int
    dvrs: List[Dict[str, Any]]
    config_path: Path


def _validate_web_url(url: str) -> str:
    cleaned = url.strip()
    if not cleaned:
        return ""
    if not (cleaned.startswith("http://") or cleaned.startswith("https://")):
        raise ValueError(f"Invalid web_url (must start with http:// or https://): {cleaned!r}")
    return cleaned


def load_hub_config(
    config_path: Optional[str] = None,
    *,
    host_override: Optional[str] = None,
    port_override: Optional[int] = None,
    go2rtc_port_override: Optional[int] = None,
) -> HubConfig:
    raw_path = config_path or os.environ.get("CAMHUB_CONFIG") or "dvrs.json"
    cfg_file = Path(raw_path).expanduser().resolve()
    if not cfg_file.exists():
        raise FileNotFoundError(
            f"Config file not found: {cfg_file}. Copy dvrs.example.json to dvrs.json and edit it."
        )

    data = json.loads(cfg_file.read_text(encoding="utf-8"))
    host = str(host_override or os.environ.get("CAMHUB_HOST") or data.get("host", "127.0.0.1")).strip()
    port = int(port_override or os.environ.get("CAMHUB_PORT") or data.get("port", 8085))
    go2rtc_port = int(go2rtc_port_override or os.environ.get("GO2RTC_PORT") or data.get("go2rtc_port", 1984))
    max_remux = max(1, min(16, int(data.get("max_concurrent_remux", 4))))

    if not (1 <= port <= 65535) or not (1 <= go2rtc_port <= 65535):
        raise ValueError("Invalid port configuration.")

    raw_dvrs = data.get("dvrs", [])
    if not isinstance(raw_dvrs, list):
        raise ValueError("'dvrs' must be a JSON list.")

    seen_ids: set[str] = set()
    validated_dvrs: List[Dict[str, Any]] = []
    for d in raw_dvrs:
        if not isinstance(d, dict):
            raise ValueError("Each DVR entry must be a JSON object.")
        did = str(d.get("id", "")).strip()
        if not ID_RE.match(did):
            raise ValueError(f"Invalid DVR id {did!r} (alphanumeric, '-', '_' only).")
        if did in seen_ids:
            raise ValueError(f"Duplicate DVR id: {did!r}")
        seen_ids.add(did)

        dtype = str(d.get("type", "dahua")).strip().lower()
        if dtype not in VALID_DVR_TYPES:
            raise ValueError(f"Invalid DVR type {dtype!r}. Allowed: {VALID_DVR_TYPES}")

        cams = d.get("cameras", [])
        if not isinstance(cams, list) or not cams:
            raise ValueError(f"DVR '{did}' must define at least one camera.")

        clean_cams: List[Dict[str, Any]] = []
        for c in cams:
            ch = int(c["channel"])
            name = str(c.get("name", f"Cam {ch}")).strip()
            entry: Dict[str, Any] = {"channel": ch, "name": name}
            if dtype == "rtsp":
                sub_url = str(c.get("sub_url", "")).strip()
                main_url = str(c.get("main_url", "")).strip() or sub_url
                if not sub_url and not main_url:
                    raise ValueError(f"RTSP camera ch {ch} on '{did}' requires sub_url or main_url.")
                entry["sub_url"] = sub_url or main_url
                entry["main_url"] = main_url
            clean_cams.append(entry)

        clean_dvr: Dict[str, Any] = {
            "id": did,
            "name": str(d.get("name", did)).strip(),
            "type": dtype,
            "web_url": _validate_web_url(str(d.get("web_url", ""))),
            "cameras": clean_cams,
        }
        if dtype in ("dahua", "tigersecu"):
            clean_dvr["host"] = str(d["host"]).strip()
            clean_dvr["http_port"] = int(d.get("http_port", 80))
            clean_dvr["rtsp_port"] = int(d.get("rtsp_port", 554))
            clean_dvr["username"] = str(d.get("username", ""))
            clean_dvr["password"] = str(d.get("password", ""))
        validated_dvrs.append(clean_dvr)

    return HubConfig(
        app_title=str(data.get("app_title", "NVR CAMERA HUB")).strip(),
        host=host,
        port=port,
        go2rtc_port=go2rtc_port,
        max_concurrent_remux=max_remux,
        dvrs=validated_dvrs,
        config_path=cfg_file,
    )


def public_dvrs_view(cfg: HubConfig) -> List[Dict[str, Any]]:
    """Return DVR metadata safe to expose to the browser (zero credentials or RTSP URLs)."""
    return [
        {
            "id": d["id"],
            "name": d["name"],
            "type": d["type"],
            "web_url": d.get("web_url", ""),
            "cameras": [{"channel": c["channel"], "name": c["name"]} for c in d["cameras"]],
        }
        for d in cfg.dvrs
    ]
