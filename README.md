# NVR Camera Hub

**Zero-Pip Multi-DVR Live Wall & Lossless `DHAV -> MP4` NVR Footage Reviewer (`Python 3` + `go2rtc` + `ffmpeg`).**

Dahua, Lorex, and budget BNC DVR web interfaces are notoriously broken in modern browsers (legacy plugins, choppy playback, painful clip exports). **NVR Camera Hub** replaces them with a single, lightweight server:

* **Zero-CPU Live Wall:** Static `go2rtc` WebRTC/MSE passthrough (`2x2` / `3x3` / `4x4` grid + click-to-HD main stream).
* **Lossless On-the-Fly `DHAV -> MP4` Playback & Download (Dahua / Lorex):** Searches NVR hard-drive recordings via `mediaFileFind.cgi` and pipes `RPC_Loadfile` `.dav` clips straight through `ffmpeg -c:v copy` into fragmented MP4—**instant browser playback and `.mp4` download with zero temp files and zero re-encoding**.
* **Battle-Tested Dahua/Lorex Quirks Fixed:**
  * Uses `%20` (not `+`) in `mediaFileFind.cgi` timestamps to prevent silent NVR date-shift bugs.
  * Filters `VideoStream=Main` and loops full `findNextFile` pagination (past Dahua's ~32-item page cap).
  * Handles HTTP `400` future/empty windows gracefully and flags NVR clock drift (`global.cgi?action=getCurrentTime`).
* **Single-Stream Mode for Budget/Novatek DVRs (e.g., Tigersecu):** Prevents concurrent RTSP starvation with a 1-camera-at-a-time selector (`SUB` / `MAIN HD` / `RELOAD`) and automatic on-demand `go2rtc` H.265 → H.264 transcoding for Linux Chrome/Firefox compatibility.
* **Generic RTSP Support:** Mix standalone IP cameras (Reolink, Amcrest, UniFi, etc.) alongside NVRs in the same interface.

---

## Architecture

```text
[Browser Client]
   ├── Live Video ──► go2rtc (:1984 WebRTC/MSE) ──► NVR / DVR / IP Cam RTSP
   └── UI & Clips ──► camera_hub.py (:8085 Zero-Pip Python 3)
                        ├── /api/dvrs   ──► Sanitized DVR/camera list (zero creds)
                        ├── /api/search ──► Dahua mediaFileFind.cgi + clock drift
                        └── /api/clip   ──► RPC_Loadfile (.dav) ──► ffmpeg -c:v copy ──► MP4
```

---

## Prerequisites

1. **Python 3.9+** (standard library only — zero `pip install`)
2. **`ffmpeg`** (`sudo apt install ffmpeg`)
3. **`go2rtc`** static binary from [AlexxIT/go2rtc Releases](https://github.com/AlexxIT/go2rtc/releases)

---

## Quick Start (Localhost Default)

1. **Clone & configure your NVRs:**
   ```bash
   git clone https://github.com/Tethtibis/nvr-camera-hub.git
   cd nvr-camera-hub
   cp dvrs.example.json dvrs.json
   chmod 600 dvrs.json
   ```
   Edit `dvrs.json` with your NVR IP, credentials, and camera labels. (`dvrs.json` and `go2rtc.yaml` are gitignored.)

2. **Generate `go2rtc.yaml` (`0600`):**
   ```bash
   python3 gen_go2rtc_config.py --config dvrs.json --out go2rtc.yaml
   ```
   *(Defaults to `127.0.0.1:1984`. Pass `--lan` only if deploying on a firewalled LAN.)*

3. **Start `go2rtc` and `camera_hub.py`:**
   ```bash
   go2rtc -config go2rtc.yaml &
   python3 camera_hub.py --config dvrs.json
   ```

4. Open **`http://127.0.0.1:8085`**.

---

## LAN Deployment & Security Notes

* **Safe by Default:** Both `camera_hub.py` (`127.0.0.1:8085`) and `gen_go2rtc_config.py` (`127.0.0.1:1984`) bind to localhost only unless you explicitly change `"host": "0.0.0.0"` / pass `--lan`.
* **Firewall Required for LAN:** This tool is designed for trusted internal LANs or VPNs (e.g., WireGuard). Restrict ports `8085` (UI), `1984` (`go2rtc`), and `8555` (WebRTC TCP/UDP) to your admin subnet via UFW/nftables, or put behind an authenticated HTTPS reverse proxy.
* **Built-In Protections:**
  * Credentials stay strictly server-side (`dvrs.json` `0600`, never returned by `/api/dvrs`).
  * Bounded `ffmpeg` remux semaphore (`max_concurrent_remux: 4`) prevents NVR HTTP saturation and zombie processes.
  * Strict clip-path regex (`/mnt/dvr/.../*.dav`, zero `..`) and XSS-safe DOM rendering.
* **Systemd Units:** Least-privilege templates are included in [`deploy/go2rtc.service`](deploy/go2rtc.service) and [`deploy/nvr-camera-hub.service`](deploy/nvr-camera-hub.service).

---

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

---

## Provenance & License

* **Author & Systems Architecture:** Bill (`Tethtibis`) — hardware reverse-engineering, Dahua/Lorex CGI & Tigersecu H.265 diagnostics, and operational validation.
* **Orchestration:** Engineered with **The Rykr Framework (v4.0)** ([`https://github.com/Tethtibis/rykr-framework`](https://github.com/Tethtibis/rykr-framework)) using its Gemini reasoning engine under the 4-Stage Genesis Pipeline (Skeleton -> Adversarial Audit -> Modular Execution -> Crystallization).
* **License:** [MIT License](LICENSE)
