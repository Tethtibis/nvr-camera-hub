#!/usr/bin/env python3
"""
NVR Camera Hub — Module 4: Zero-Pip Multi-DVR Live Wall & Footage Reviewer
==========================================================================
- 100% Python 3 Standard Library + go2rtc (WebRTC/MSE) + ffmpeg lossless remux.
- Supports Dahua/Lorex NVRs (grid + recorded DHAV->MP4 playback/download),
  Tigersecu/Novatek DVRs (single-stream selector + H.265->H.264 on-demand),
  and generic RTSP IP cameras.
- Bounded ffmpeg concurrency, strict path/timestamp validation, XSS-safe UI,
  and default localhost bind (127.0.0.1:8085).
"""

from __future__ import annotations

import argparse
import html
import http.server
import json
import re
import subprocess
import sys
import threading
import urllib.parse
from typing import Any, Dict, Optional

from config import HubConfig, load_hub_config, public_dvrs_view
from dahua_cgi import (
    clock_drift_note,
    get_dvr_time,
    open_clip_stream,
    search_dvr_clips,
    validate_clip_path,
)

INDEX_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>__APP_TITLE__</title>
<style>
  :root { --bg:#0a0a0a; --panel:#141414; --border:#2c2c2c; --accent:#cc5500; --accent2:#ff7722; --text:#f0f0f0; --muted:#999; }
  * { box-sizing:border-box; }
  body { margin:0; background:var(--bg); color:var(--text); font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; }
  header { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:10px; padding:12px 18px; background:#111; border-bottom:2px solid var(--accent); }
  h1 { margin:0; font-size:1.1rem; color:var(--accent2); letter-spacing:1px; }
  .bar { display:flex; flex-wrap:wrap; gap:8px; align-items:center; }
  button, select, input { background:#1e1e1e; color:var(--text); border:1px solid #444; border-radius:4px; padding:7px 12px; font-family:inherit; font-size:0.85rem; }
  button { cursor:pointer; font-weight:700; }
  button.primary, button.active { background:var(--accent); color:#000; border-color:var(--accent2); }
  button:hover { border-color:var(--accent2); }
  .hidden { display:none !important; }

  .grid { display:grid; gap:6px; padding:8px; height:calc(100vh - 64px); }
  .g1 { grid-template-columns:1fr; }
  .g2 { grid-template-columns:repeat(2,1fr); }
  .g3 { grid-template-columns:repeat(3,1fr); }
  .g4 { grid-template-columns:repeat(4,1fr); }
  .tile { position:relative; background:#000; border:1px solid var(--border); border-radius:4px; overflow:hidden; min-height:140px; }
  .tile iframe { width:100%; height:100%; border:0; display:block; }
  .tile-bar { position:absolute; top:0; left:0; right:0; display:flex; justify-content:space-between; align-items:center; padding:4px 8px; background:rgba(0,0,0,0.68); font-size:0.78rem; z-index:2; pointer-events:none; }
  .tile-bar button { pointer-events:auto; padding:2px 8px; font-size:0.72rem; }
  .single-bar { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px; padding:8px 14px; background:#141414; border-bottom:1px solid var(--border); }
  .grid.single-mode { height:calc(100vh - 118px); }

  .wrap { max-width:1100px; margin:16px auto; padding:0 16px; }
  .card { background:var(--panel); border:1px solid var(--border); border-radius:6px; padding:14px; margin-bottom:14px; }
  table { width:100%; border-collapse:collapse; font-size:0.85rem; }
  th, td { text-align:left; padding:8px; border-bottom:1px solid #262626; }
  th { color:var(--accent2); }
  video { width:100%; max-height:62vh; background:#000; border:1px solid var(--accent); border-radius:4px; }
</style>
</head>
<body>
<header>
  <h1>__APP_TITLE__</h1>
  <div class="bar">
    <select id="dvrSelect" onchange="onDvrChange()"></select>
    <button id="tabLiveBtn" class="active" onclick="showTab('live')">LIVE WALL</button>
    <button id="tabPlayBtn" onclick="showTab('play')">RECORDED FOOTAGE</button>
    <span id="gridBtns" class="bar">
      <button onclick="setGrid(2)">2x2</button>
      <button onclick="setGrid(3)">3x3</button>
      <button class="active" onclick="setGrid(4)">4x4</button>
    </span>
    <button id="backGridBtn" class="primary hidden" onclick="exitFocus()">BACK TO GRID</button>
  </div>
</header>

<div id="singleCamBar" class="single-bar hidden">
  <div id="singleCamBtns" class="bar"></div>
  <div class="bar">
    <button id="qualSubBtn" class="active" onclick="setSingleQuality('sub')">SUB (FAST)</button>
    <button id="qualMainBtn" onclick="setSingleQuality('main')">MAIN (HD)</button>
    <button onclick="renderGrid()" title="Reload active stream">&#x21bb; RELOAD</button>
  </div>
</div>

<div id="liveView" class="grid g4"></div>

<div id="playView" class="wrap hidden">
  <div id="externalPlayCard" class="card hidden">
    <div style="margin-bottom:10px;color:#ff7722;font-weight:700;">NATIVE DVR PLAYBACK &amp; EXPORT</div>
    <p style="margin:0 0 12px 0;color:#ccc;font-size:0.88rem;line-height:1.45;">
      This DVR does not expose Dahua CGI recording search. Use its built-in web player directly:
    </p>
    <a id="externalPlayLink" href="#" target="_blank" rel="noopener noreferrer">
      <button type="button" class="primary">OPEN DVR RECORDED PLAYBACK</button>
    </a>
  </div>

  <div id="noPlayCard" class="card hidden">
    <div style="color:#ff7722;font-weight:700;margin-bottom:6px;">LIVE-ONLY SOURCE</div>
    <p style="margin:0;color:#ccc;font-size:0.88rem;">Generic RTSP sources support the Live Wall only (no NVR recording index configured).</p>
  </div>

  <div id="dahuaPlayPanel">
    <div class="card">
      <div class="bar">
        <label>Camera: <select id="playCam"></select></label>
        <label>Date: <input id="playDate" type="date"></label>
        <label>From: <input id="playStart" type="time" value="00:00"></label>
        <label>To: <input id="playEnd" type="time" value="23:59"></label>
        <button class="primary" onclick="searchClips()">SEARCH RECORDINGS</button>
        <span id="playStatus" style="color:#ff7722;font-size:0.85rem;"></span>
      </div>
    </div>

    <div id="playerCard" class="card hidden">
      <div class="bar" style="justify-content:space-between;margin-bottom:8px;">
        <strong id="playerTitle" style="color:#ff7722;"></strong>
        <div class="bar">
          <button onclick="setSpeed(0.5)">0.5x</button>
          <button onclick="setSpeed(1)">1x</button>
          <button onclick="setSpeed(2)">2x</button>
          <button onclick="setSpeed(4)">4x</button>
        </div>
      </div>
      <video id="clipVideo" controls autoplay playsinline></video>
    </div>

    <div class="card">
      <table>
        <thead><tr><th>Start</th><th>End</th><th>Event</th><th>Size</th><th>Actions</th></tr></thead>
        <tbody id="clipRows"><tr><td colspan="5" style="color:#888;">Select a camera and date, then click SEARCH RECORDINGS.</td></tr></tbody>
      </table>
    </div>
  </div>
</div>

<script>
let dvrs = [];
let curDvr = null;
let gridCols = 4;
let focusedCam = null;
let singleCamCh = 1;
let singleQuality = 'sub';
let tileTimers = [];
const go2rtcBase = `${location.protocol}//${location.hostname}:__GO2RTC_PORT__`;

function escHtml(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function isSingleMode() {
  return curDvr && curDvr.type === 'tigersecu';
}

function selectSingleCam(ch) {
  singleCamCh = ch;
  renderSingleBar();
  renderGrid();
}

function setSingleQuality(q) {
  singleQuality = q;
  document.getElementById('qualSubBtn').classList.toggle('active', q === 'sub');
  document.getElementById('qualMainBtn').classList.toggle('active', q === 'main');
  renderGrid();
}

function renderSingleBar() {
  if (!curDvr) return;
  const wrap = document.getElementById('singleCamBtns');
  wrap.innerHTML = curDvr.cameras.map(c =>
    `<button class="${c.channel === singleCamCh ? 'active' : ''}" data-ch="${c.channel}">Ch ${c.channel}: ${escHtml(c.name)}</button>`
  ).join('');
  wrap.querySelectorAll('button').forEach(btn => {
    btn.addEventListener('click', () => selectSingleCam(parseInt(btn.dataset.ch, 10)));
  });
}

async function init() {
  const now = new Date();
  const yyyy = now.getFullYear();
  const mm = String(now.getMonth() + 1).padStart(2, '0');
  const dd = String(now.getDate()).padStart(2, '0');
  document.getElementById('playDate').value = `${yyyy}-${mm}-${dd}`;

  const res = await fetch('/api/dvrs');
  dvrs = await res.json();
  const sel = document.getElementById('dvrSelect');
  sel.innerHTML = dvrs.map(d => `<option value="${escHtml(d.id)}">${escHtml(d.name)}</option>`).join('');
  if (dvrs.length) {
    curDvr = dvrs[0];
    onDvrChange();
  }
}

function onDvrChange() {
  const id = document.getElementById('dvrSelect').value;
  curDvr = dvrs.find(d => d.id === id) || dvrs[0];
  focusedCam = null;
  if (curDvr && curDvr.cameras.length) singleCamCh = curDvr.cameras[0].channel;

  const pcam = document.getElementById('playCam');
  pcam.innerHTML = curDvr.cameras.map(c =>
    `<option value="${c.channel}">Ch ${c.channel} — ${escHtml(c.name)}</option>`
  ).join('');

  const single = isSingleMode();
  document.getElementById('singleCamBar').classList.toggle('hidden', !single);
  document.getElementById('gridBtns').classList.toggle('hidden', single);
  document.getElementById('backGridBtn').classList.add('hidden');
  if (single) renderSingleBar();

  const isDahua = curDvr.type === 'dahua';
  const hasWeb = !isDahua && !!curDvr.web_url;
  document.getElementById('dahuaPlayPanel').classList.toggle('hidden', !isDahua);
  document.getElementById('externalPlayCard').classList.toggle('hidden', !hasWeb);
  document.getElementById('noPlayCard').classList.toggle('hidden', isDahua || hasWeb);
  if (hasWeb) document.getElementById('externalPlayLink').href = curDvr.web_url;

  renderGrid();
}

function showTab(tab) {
  const isLive = tab === 'live';
  document.getElementById('liveView').classList.toggle('hidden', !isLive);
  document.getElementById('playView').classList.toggle('hidden', isLive);
  document.getElementById('tabLiveBtn').classList.toggle('active', isLive);
  document.getElementById('tabPlayBtn').classList.toggle('active', !isLive);
  const single = isSingleMode();
  document.getElementById('singleCamBar').classList.toggle('hidden', !isLive || !single);
  document.getElementById('gridBtns').classList.toggle('hidden', !isLive || single || focusedCam !== null);
  if (!isLive) {
    tileTimers.forEach(clearTimeout);
    tileTimers = [];
    document.getElementById('liveView').innerHTML = '';
  } else {
    renderGrid();
  }
}

function setGrid(cols) {
  gridCols = cols;
  focusedCam = null;
  document.getElementById('backGridBtn').classList.add('hidden');
  document.querySelectorAll('#gridBtns button').forEach(b => {
    b.classList.toggle('active', b.textContent === `${cols}x${cols}`);
  });
  renderGrid();
}

function focusCam(ch) {
  focusedCam = ch;
  document.getElementById('backGridBtn').classList.remove('hidden');
  document.getElementById('gridBtns').classList.add('hidden');
  renderGrid();
}

function exitFocus() {
  focusedCam = null;
  document.getElementById('backGridBtn').classList.add('hidden');
  document.getElementById('gridBtns').classList.remove('hidden');
  renderGrid();
}

function renderGrid() {
  tileTimers.forEach(clearTimeout);
  tileTimers = [];
  const view = document.getElementById('liveView');
  if (!curDvr) return;

  const single = isSingleMode();
  view.classList.toggle('single-mode', single);

  let cams = curDvr.cameras;
  let qual = 'sub';
  if (single) {
    cams = curDvr.cameras.filter(c => c.channel === singleCamCh);
    qual = singleQuality;
    view.className = 'grid g1 single-mode';
  } else if (focusedCam !== null) {
    cams = curDvr.cameras.filter(c => c.channel === focusedCam);
    qual = 'main';
    view.className = 'grid g1';
  } else {
    view.className = `grid g${gridCols}`;
  }

  view.innerHTML = '';
  cams.forEach((c, idx) => {
    const streamName = `${curDvr.id}_ch${c.channel}_${qual}`;
    const src = `${go2rtcBase}/stream.html?src=${encodeURIComponent(streamName)}&mode=webrtc,mse`;
    const tile = document.createElement('div');
    tile.className = 'tile';

    const bar = document.createElement('div');
    bar.className = 'tile-bar';
    const label = document.createElement('span');
    label.textContent = `Ch ${c.channel}: ${c.name}${qual === 'main' ? ' [HD]' : ''}`;
    bar.appendChild(label);

    if (!single && focusedCam === null) {
      const hdBtn = document.createElement('button');
      hdBtn.textContent = 'HD';
      hdBtn.addEventListener('click', () => focusCam(c.channel));
      bar.appendChild(hdBtn);
    }

    const iframe = document.createElement('iframe');
    iframe.allow = 'autoplay; fullscreen';
    tile.appendChild(bar);
    tile.appendChild(iframe);
    view.appendChild(tile);

    const t = setTimeout(() => { iframe.src = src; }, idx * 90);
    tileTimers.push(t);
  });
}

async function searchClips() {
  const ch = document.getElementById('playCam').value;
  const dt = document.getElementById('playDate').value;
  const st = document.getElementById('playStart').value || '00:00';
  const et = document.getElementById('playEnd').value || '23:59';
  const status = document.getElementById('playStatus');
  status.textContent = 'Querying NVR hard drive...';
  const q = new URLSearchParams({ dvr: curDvr.id, channel: ch, start: `${dt} ${st}:00`, end: `${dt} ${et}:59` });
  const res = await fetch('/api/search?' + q.toString());
  const data = await res.json();
  if (!data.ok) { status.textContent = data.error || 'Search failed'; return; }

  let msg = `Found ${data.clips.length} main-stream clip(s)${data.truncated ? ' (capped at 500 — narrow window)' : ''}.`;
  if (data.nvr_clock_note) msg += `  |  ${data.nvr_clock_note}`;
  status.textContent = msg;

  const tbody = document.getElementById('clipRows');
  if (!data.clips.length) {
    tbody.innerHTML = '<tr><td colspan="5" style="color:#888;">No recordings found for that window.</td></tr>';
    return;
  }

  tbody.innerHTML = data.clips.map(c => {
    const url = `/api/clip?dvr=${encodeURIComponent(curDvr.id)}&path=${encodeURIComponent(c.path)}`;
    const dlName = `ch${c.channel}_${String(c.start).replace(/[: ]/g, '-')}.mp4`;
    const dl = `${url}&download=1&name=${encodeURIComponent(dlName)}`;
    const title = `Ch ${c.channel} (${c.start} - ${c.end})`;
    return `<tr>
      <td>${escHtml(c.start)}</td><td>${escHtml(c.end)}</td><td>${escHtml(c.event)}</td><td>${escHtml(c.size_mb)} MB</td>
      <td>
        <button class="primary play-btn" data-url="${escHtml(url)}" data-title="${escHtml(title)}">PLAY</button>
        <a href="${escHtml(dl)}" style="margin-left:6px;"><button type="button">DOWNLOAD .MP4</button></a>
      </td>
    </tr>`;
  }).join('');

  tbody.querySelectorAll('.play-btn').forEach(btn => {
    btn.addEventListener('click', () => playClip(btn.dataset.url, btn.dataset.title));
  });
}

function playClip(url, title) {
  document.getElementById('playerCard').classList.remove('hidden');
  document.getElementById('playerTitle').textContent = title;
  const v = document.getElementById('clipVideo');
  v.pause();
  v.removeAttribute('src');
  v.load();
  const bust = (url.includes('?') ? '&' : '?') + '_t=' + Date.now();
  v.src = url + bust;
  v.load();
  v.play().catch(() => {});
}

function setSpeed(rate) {
  document.getElementById('clipVideo').playbackRate = rate;
}

init();
</script>
</body>
</html>
"""


class CamHubServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, cfg: HubConfig) -> None:
        self.cfg = cfg
        self.remux_sem = threading.BoundedSemaphore(value=cfg.max_concurrent_remux)
        self.index_html = (
            INDEX_HTML_TEMPLATE
            .replace("__APP_TITLE__", html.escape(cfg.app_title))
            .replace("__GO2RTC_PORT__", str(cfg.go2rtc_port))
            .encode("utf-8")
        )
        super().__init__((cfg.host, cfg.port), CamHubHandler)


class CamHubHandler(http.server.BaseHTTPRequestHandler):
    server: CamHubServer

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write(f"[nvr-camera-hub] {self.client_address[0]} - {fmt % args}\n")

    def _send_headers(self, code: int, ctype: str, extra: Optional[Dict[str, str]] = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cache-Control", "no-store")
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)
        self.end_headers()

    def _send_json(self, code: int, payload: Any) -> None:
        body = json.dumps(payload).encode("utf-8")
        self._send_headers(code, "application/json; charset=utf-8")
        self.wfile.write(body)

    def _find_dvr(self, dvr_id: str) -> Optional[Dict[str, Any]]:
        return next((d for d in self.server.cfg.dvrs if d["id"] == dvr_id), None)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)

        if parsed.path in ("/", "/index.html"):
            self._send_headers(200, "text/html; charset=utf-8")
            self.wfile.write(self.server.index_html)
            return

        if parsed.path == "/api/dvrs":
            self._send_json(200, public_dvrs_view(self.server.cfg))
            return

        if parsed.path == "/api/search":
            try:
                dvr_id = qs.get("dvr", [""])[0]
                ch = int(qs.get("channel", ["1"])[0])
                start_dt = qs.get("start", [""])[0]
                end_dt = qs.get("end", [""])[0]
                dvr = self._find_dvr(dvr_id)
                if not dvr:
                    self._send_json(404, {"ok": False, "error": "Unknown DVR"})
                    return
                if dvr["type"] != "dahua":
                    self._send_json(400, {"ok": False, "error": "This DVR does not support Dahua CGI recording search."})
                    return
                clips, truncated = search_dvr_clips(dvr, ch, start_dt, end_dt)
                nvr_clock_note = clock_drift_note(get_dvr_time(dvr))
                self._send_json(200, {
                    "ok": True,
                    "clips": clips,
                    "truncated": truncated,
                    "nvr_clock_note": nvr_clock_note,
                })
            except ValueError as e:
                self._send_json(400, {"ok": False, "error": str(e)})
            except Exception as e:
                self._send_json(500, {"ok": False, "error": str(e)})
            return

        if parsed.path == "/api/clip":
            dvr_id = qs.get("dvr", [""])[0]
            rel_path = qs.get("path", [""])[0]
            download = qs.get("download", ["0"])[0] == "1"
            dl_name = re.sub(r"[^A-Za-z0-9._-]", "_", qs.get("name", ["clip.mp4"])[0])

            try:
                clean_path = validate_clip_path(rel_path)
            except ValueError as e:
                self._send_json(400, {"ok": False, "error": str(e)})
                return

            dvr = self._find_dvr(dvr_id)
            if not dvr:
                self._send_json(404, {"ok": False, "error": "Unknown DVR"})
                return
            if dvr["type"] != "dahua":
                self._send_json(400, {"ok": False, "error": "Clip remux is only supported for Dahua/Lorex NVRs."})
                return

            if not self.server.remux_sem.acquire(blocking=False):
                self._send_json(503, {"ok": False, "error": "Too many active clip streams. Retry in a moment."})
                return

            proc: Optional[subprocess.Popen[bytes]] = None
            remote = None
            try:
                try:
                    remote = open_clip_stream(dvr, clean_path, timeout=15)
                except Exception as e:
                    self._send_json(502, {"ok": False, "error": f"NVR fetch failed: {e}"})
                    return

                extra = {"Content-Disposition": f'attachment; filename="{dl_name}"'} if download else None
                self._send_headers(200, "video/mp4", extra)

                proc = subprocess.Popen(
                    [
                        "ffmpeg", "-hide_banner", "-loglevel", "error",
                        "-f", "dhav", "-i", "pipe:0",
                        "-c:v", "copy", "-an",
                        "-movflags", "frag_keyframe+empty_moov+default_base_moof",
                        "-f", "mp4", "pipe:1",
                    ],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                )

                def _feed() -> None:
                    try:
                        while True:
                            chunk = remote.read(65536)
                            if not chunk:
                                break
                            assert proc is not None and proc.stdin is not None
                            proc.stdin.write(chunk)
                    except Exception:
                        pass
                    finally:
                        if proc and proc.stdin:
                            try:
                                proc.stdin.close()
                            except Exception:
                                pass
                        try:
                            remote.close()
                        except Exception:
                            pass

                feeder = threading.Thread(target=_feed, daemon=True)
                feeder.start()
                try:
                    assert proc.stdout is not None
                    while True:
                        out_chunk = proc.stdout.read(65536)
                        if not out_chunk:
                            break
                        self.wfile.write(out_chunk)
                except (BrokenPipeError, ConnectionResetError):
                    proc.terminate()
            finally:
                if proc is not None:
                    if proc.poll() is None:
                        proc.terminate()
                        try:
                            proc.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait()
                    else:
                        proc.wait()
                self.server.remux_sem.release()
            return

        self._send_json(404, {"ok": False, "error": "Not found"})


def main() -> int:
    parser = argparse.ArgumentParser(description="NVR Camera Hub — Zero-Pip Multi-DVR Wall & Lossless DHAV->MP4 Reviewer")
    parser.add_argument("--config", help="Path to dvrs.json (default: ./dvrs.json or $CAMHUB_CONFIG)")
    parser.add_argument("--host", help="Override bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, help="Override bind port (default: 8085)")
    parser.add_argument("--go2rtc-port", type=int, help="Override go2rtc HTTP port (default: 1984)")
    args = parser.parse_args()

    cfg = load_hub_config(
        args.config,
        host_override=args.host,
        port_override=args.port,
        go2rtc_port_override=args.go2rtc_port,
    )
    server = CamHubServer(cfg)
    sys.stderr.write(f"[nvr-camera-hub] Listening on http://{cfg.host}:{cfg.port} (go2rtc :{cfg.go2rtc_port})\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        sys.stderr.write("\n[nvr-camera-hub] Shutting down.\n")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
