# ClipForge — Universal Media Downloader

ClipForge is a decoupled, full-stack web application for previewing video metadata, checking estimated file sizes across resolutions, and downloading merged **MP4** videos or **192 kbps MP3** audio from publicly accessible media links.

* **Live Web App (GitHub Pages):** https://ankanlearn2003.github.io/ClipForge/
* **High Engine API (Railway):** https://clipforge-production-c07ae792.up.railway.app
* **Low Engine API (Render):** https://clipforge-12qy.onrender.com

---

## Features

* **Dual-Engine Backend Switcher:** Toggle directly in the UI between **Low Engine** (Render, kept warm via scheduled health pings for general platforms) and **High Engine** (Railway Serverless, optimized for YouTube extraction and on-demand scaling). Preferences persist in `localStorage` with live `/health` status checks.
* **Multi-Platform Support:** Extracts metadata and streams from YouTube, Vimeo, X/Twitter, Instagram, Facebook, and LinkedIn (subject to platform availability and public access).
* **MP4 Stream Merging & MP3 Extraction:** Combines separate high-resolution video streams and M4A audio into a single `.mp4` container using **FFmpeg**, or converts audio tracks into `.mp3` at 192 kbps.
* **Smart File Size Estimation:** Prioritizes direct streams with exact byte sizes over manifest-only streams, includes estimated audio track size for merged MP4s, falls back to bitrate × duration when byte counts are omitted, and flags files exceeding the **200 MB** ceiling.
* **Resilient Extraction Fallbacks:**
  * Automatically retries public Vimeo links via `player.vimeo.com/video/{id}` when the standard web client requires login.
  * Automatically rotates YouTube player clients (`web_safari`, `tv`, `web`) if the default client encounters an HTTP 403 or empty player response.
  * Supports optional Netscape-format `cookies.txt` and outbound proxies (`YTDLP_PROXY`).
* **Security & Resource Guardrails:**
  * **SSRF Protection:** Resolves target hostnames and blocks private, loopback, link-local, multicast, and reserved IP ranges.
  * **Rate Limiting:** Powered by `slowapi` (`15 requests/minute` on `/api/info`, `6 requests/minute` on `/api/download`).
  * **Automatic Cleanup:** Uses FastAPI `BackgroundTasks` to delete temporary downloads and cookie copies immediately after serving each file.

---

## Architecture

| Component | Hosting | Role |
| :--- | :--- | :--- |
| **Frontend (`docs/index.html`)** | GitHub Pages | Static HTML/CSS/JS interface with engine toggle, format/size selector, and blob download handling |
| **Low Engine (`main.py`)** | Render (Docker) | Always-warm backup backend kept active via `cron-job.org` pings every 10 minutes |
| **High Engine (`main.py`)** | Railway (Docker) | Serverless container backend scaling to zero when idle and waking on demand for YouTube & high-resolution fetches |
| **Media Engine** | `yt-dlp` + Deno + FFmpeg | JavaScript challenge solving via Deno, format extraction via `yt-dlp`, and container merging/audio encoding via FFmpeg |

---

## Repository Structure

```text
ClipForge/
├── docs/
│   └── index.html        # GitHub Pages frontend UI with Low/High Engine switcher
├── main.py               # FastAPI backend (v1.4.0) with yt-dlp, FFmpeg, SSRF & rate guards
├── Dockerfile            # Container image with Python, FFmpeg, and Deno JS runtime
├── requirements.txt      # FastAPI, Uvicorn, yt-dlp, slowapi, Pydantic
├── .dockerignore
├── .gitignore
└── README.md
