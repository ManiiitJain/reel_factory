# reel_factory

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](https://www.python.org/)
[![Runtime: CPU-Only](https://img.shields.io/badge/Runtime-CPU--Only-success.svg)](#constraints--design-principles)
[![Renderer: FFmpeg](https://img.shields.io/badge/Renderer-FFmpeg%20Native-007808.svg)](#architecture--pipeline)

A **CPU-only, zero-MoviePy, FFmpeg-native** Python pipeline for generating faceless **1080×1920 Instagram Reels** from structured JSON or YAML scripts. Designed around free, local-first tooling (`edge-tts`, `faster-whisper`, `PyYAML`, `requests`, and system `ffmpeg`/`ffprobe`) with optional free Pexels B-roll and deterministic fallbacks at every stage.

> **Project Status:** **Live, verified, and production-ready (Stages 1–6 complete).** All 5 core pipeline modules, CLI orchestration, Stage 5 compatibility fixes, and documentation are finalized and verified on macOS ARM64 CPU-only hardware.

---

## Core Features & Content-Creation Upgrades

Beyond combining proven open-source patterns, `reel_factory` includes **6 original pure-Python/FFmpeg upgrades** built specifically for high-retention Instagram Reels:

1. **Hook-First Visual & Headline Pacing** — Enforces scroll-stop impact in the first 3 seconds with a Scene 1 word-count validator, stronger Ken Burns zoom/contrast lift, and ASS scale-in headline animation (`\fscx125\fscy125` → `100%`).
2. **Smooth Ken Burns Motion (`zoompan`)** — Applies jitter-free 2× upscaled `zoompan` camera motion (deterministic zoom/pan direction seeded from `scene.hash`) to static images and gradient fallback cards so no scene feels dead.
3. **Instagram UI Safe-Zone Enforcement** — Locks keyword headlines and active-word ASS captions strictly inside Instagram's unobstructed viewport (`1080×1920`: clears top 14% / `270px`, bottom 35% / `672px`, left `90px`, right `140px` action rail).
4. **Broadcast-Ready Audio Polish (`-14 LUFS`)** — Resamples every scene uniformly to 48 kHz stereo with micro `afade` seams (30ms in / 40ms out) to eliminate clicks, then normalizes the final mix to `-14 LUFS` via FFmpeg `loudnorm`.
5. **Auto-Generated Metadata & Hashtag Sidecar** — Emits companion `<slug>.metadata.json` and `<slug>.metadata.txt` files containing a punchy title, 2-line caption hook, and 15 deduplicated topic/evergreen hashtags with zero paid LLM API calls.
6. **Pre-Render `--dry-run` & Contact-Sheet QA Mode** — Validates schema, pacing, cache hits, and Instagram duration thresholds (`>90s` warning, `>180s` limit alert) before encoding, plus optional FFmpeg tile contact sheets (`--contact-sheet`) for rapid visual safe-zone verification.

---

## Constraints & Design Principles

* **Python 3.10+**, **CPU-only** (no CUDA, PyTorch, or GPU required)
* **Minimal dependencies:** `edge-tts`, `faster-whisper`, `PyYAML`, `requests` (+ Python stdlib)
* **Zero MoviePy:** pure `ffmpeg` + `ffprobe` via `subprocess.run` with explicit argument lists
* **Zero mandatory paid APIs:** only an optional free `PEXELS_API_KEY` (gracefully falls back to local B-roll or deterministic gradient cards)
* **Deterministic & cross-platform:** `pathlib.Path` throughout, content-hashed caches, atomic temp-file writes

---

## Architecture & Pipeline

The full architecture and Stage 5 refinements live in [docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md).

```mermaid
flowchart TD
    IN["Input Script (JSON / YAML)<br/>+ config.yaml (PyYAML)"] --> SP["1. script_parser.py<br/>Schema + Hook Gate + Content Hashes"]
    SP --> DRY{"--dry-run?"}
    DRY -- "Yes" --> REPORT["Pre-Render QA Summary Table<br/>(Warnings, Duration, Cache Plan)"]
    DRY -- "No" --> TTS["2. tts_engine.py<br/>edge-tts + 3x Retry + Silence Fallback<br/>(Per-Scene Hash Cache)"]
    DRY -- "No" --> VF["3. visual_fetcher.py<br/>Pexels 9:16 + 24h Cache + Local Pool<br/>(Deterministic Gradient Fallback)"]

    TTS -->|"scene_*.mp3 + ffprobe dur<br/>+ WordBoundary JSON"| CA["4. caption_aligner.py<br/>faster-whisper CPU int8 + VAD<br/>(small -> base -> tiny -> edge fallback)"]
    VF -->|"clip_*.mp4 / bg_*.png"| REN["5. renderer.py<br/>Pure FFmpeg filter_complex<br/>(Safe-Zone ASS + zoompan + loudnorm)"]
    CA -->|"captions.ass (+ .srt)"| REN

    REN --> MP4["Final Reel MP4<br/>(1080x1920, H.264/AAC, -14 LUFS)"]
    SP --> META["Metadata Sidecar Writer<br/>(.metadata.json + .metadata.txt)"]
    REN -. "optional --contact-sheet" .-> QA["Contact-Sheet PNG Grid<br/>(Safe-Zone & Crop Visual QA)"]
```

### Core 5-Module Layout

| Module | Responsibility | Primary Stack |
| :--- | :--- | :--- |
| **`script_parser.py`** | Parses JSON/YAML scripts, runs deterministic validation & hook-length checks, computes per-scene SHA-256 hashes | `PyYAML`, stdlib (`dataclasses`, `hashlib`, `json`) |
| **`tts_engine.py`** | Synthesizes voiceovers per scene with hash caching, real `ffprobe` durations, 3× retry backoff, and `anullsrc` silence fallback | `edge-tts`, `ffprobe` |
| **`visual_fetcher.py`** | Fetches 9:16 Pexels stock clips with 24h search cache & ID-keyed reuse, falling back to local B-roll or deterministic gradient cards | `requests`, `ffmpeg` |
| **`caption_aligner.py`** | Generates word-level timestamps on CPU (`int8` + Silero VAD), cascades `small` → `base` → `tiny` → Edge boundaries, builds safe-zone ASS captions | `faster-whisper`, stdlib |
| **`renderer.py`** | Composes clips/backgrounds, alternating Ken Burns `zoompan`, safe-zone ASS burn-in, seam fades, `-14 LUFS` audio polish, contact-sheet QA, and `.metadata.json`/`.metadata.txt` sidecars | `ffmpeg` + `ffprobe` (`subprocess.run`) |

All modules live under `pipeline/` and are orchestrated by `main.py`.

---

## Quick Start

The Python codebase is **live and verified** on CPU-only hardware.

### Prerequisites

* **Python 3.10+**
* **FFmpeg & `ffprobe`** compiled with `libx264`, `aac`, and **`libass`** (`ass` subtitle filter) support:
  * **macOS (Apple Silicon / ARM64):** `brew install ffmpeg-full` *(required for `libass` support — default `brew install ffmpeg` 9.x omits `libass`; `ffmpeg-full` installs keg-only at `/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg` and `reel_factory` auto-detects it via `resolve_media_binary()`)*
  * **Ubuntu / Debian:** `sudo apt update && sudo apt install ffmpeg` *(verify `ass` filter via `ffmpeg -filters`)*
  * **Windows (winget):** `winget install Gyan.FFmpeg` *(full build includes `libass`)*
* *(Optional)* Free [Pexels API key](https://www.pexels.com/api/) exported as `PEXELS_API_KEY`

### Installation

```bash
git clone https://github.com/ManiiitJain/reel_factory.git
cd reel_factory

python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# Optional: customize defaults (auto-falls back to config.example.yaml if omitted)
cp config.example.yaml config.yaml
export PEXELS_API_KEY="your-free-pexels-key"
```

### CLI Usage

```bash
# 1. Pre-render validation, hook check, duration estimate, libass status, and cache plan (no encoding)
.venv/bin/python main.py --script input/sample_script.json --dry-run

# 2. Render a single Reel MP4 + metadata sidecars + safe-zone QA contact sheet
.venv/bin/python main.py --script input/sample_script.json --contact-sheet --debug-safezone --output output/reel.mp4

# 3. Batch-process a directory of JSON/YAML scripts
.venv/bin/python main.py --batch input/ --output output/batch/
```

Additional useful flags: `--config <path>`, `--no-cache`, `--keep-temp`, and `--verbose`.

### Verified Trial Output

Validated end-to-end in Stage 5 with `input/sample_script.json` (*"Why Honey Never Spoils"*, 4 scenes, `faster-whisper:small` CPU `int8` alignment, gradient fallback visuals):

| Metric | Verified Result |
| :--- | :--- |
| **Resolution / FPS** | `1080×1920` (9:16), `30 fps` |
| **Codecs** | H.264 (`libx264`, `yuv420p`) / AAC `48 kHz` stereo (`-14.0 LUFS` target) |
| **Duration** | `32.17s` |
| **File Size** | `~2.04 MiB` (`2,141,863` bytes) |
| **Render Time** | `11s` (CPU-only on macOS ARM64) |
| **Artifacts** | `output/reel.mp4`, `output/reel.metadata.json`, `output/reel.metadata.txt`, `output/reel.contact.png` |

---

## Input Script JSON Schema Example

YAML scripts follow the exact same structure. `visual_query` is optional (defaults to `keyword`).

```json
{
  "title": "Why Honey Never Spoils",
  "cta": "Follow for one tiny fact every day.",
  "scenes": [
    {
      "id": "hook",
      "keyword": "Honey never spoils",
      "text": "Here is a food that never goes bad. Honey.",
      "visual_query": "golden honey jar macro vertical"
    },
    {
      "id": "why",
      "keyword": "Low moisture & acid",
      "text": "It is so dry and acidic that bacteria simply cannot survive in it.",
      "visual_query": "honey pouring close up"
    },
    {
      "id": "proof",
      "keyword": "3,000 years old",
      "text": "Archaeologists found edible honey inside ancient Egyptian tombs.",
      "visual_query": "ancient egypt pyramid desert"
    },
    {
      "id": "cta",
      "keyword": "Follow for more",
      "text": "Follow for one tiny fact every day.",
      "visual_query": "warm abstract bokeh vertical"
    }
  ]
}
```

---

## Documentation

| Document | Contents |
| :--- | :--- |
| [docs/PRD.md](./docs/PRD.md) | Problem statement, goals/non-goals, functional & non-functional requirements, fallback matrix, acceptance criteria, and Stage 1–6 roadmap |
| [docs/TECH_STACK.md](./docs/TECH_STACK.md) | Approved dependency stack, Whisper CPU fallback chain, intentionally excluded tools & rationale, and cross-platform hardware assumptions |
| [docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md) | Stage 2 integration diagram, per-module contracts, 6 content-creation upgrade specs, Borrow vs. Drop matrix, and license compatibility checklist |
| [docs/RESEARCH.md](./docs/RESEARCH.md) | Stage 1 Instagram Reels 2026 technical specs, UI safe-zone math, and 5-repository comparative research brief |

---

## Attribution

`reel_factory` combines and refines open-source patterns from the following projects (none of their proprietary APIs, Node/Blender stacks, or MoviePy dependencies are bundled):

* **[MoneyPrinterTurbo](https://github.com/harry0703/MoneyPrinterTurbo)** (`MIT`) — Service-layer architecture, config template layout, Pexels aspect-ratio filtering & 24h caching, and Edge/Whisper dual-path subtitle pattern.
* **[faster-whisper](https://github.com/SYSTRAN/faster-whisper)** (`MIT`) — Direct dependency powering CPU `int8` inference, Silero VAD filtering, and word-level timestamp alignment.
* **[miragea-skills (`faceless-shorts`)](https://codeberg.org/miragea-voice/miragea-skills)** & **[miragea-voice-mcp](https://github.com/RTY2345RR/miragea-voice-mcp)** (`MIT`) — Lightweight JSON scene schema (`id`, `keyword`, `text`), hash-based per-scene caching, audio-duration-driven pacing, short-cue splitting, and `--dry-run` CLI concept.
* **[ReelForge — `gongnyang/reelforge`](https://github.com/gongnyang/reelforge)** (`Apache-2.0`) & **[`dan2756/ReelForge`](https://github.com/dan2756/ReelForge)** (`MIT`) — Deterministic pre-render validation gates, contact-sheet QA concept, isolated voice module design, and high-contrast word-by-word caption pacing.
* **[AI-Youtube-Shorts-Generator](https://github.com/Anil-matcha/AI-Youtube-Shorts-Generator)** (`MIT`) — ID-keyed clip reuse cache, `mtime`/hash transcript caching, and shot-aware 9:16 vertical crop strategy.

See [docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md#6-borrow-vs-drop-matrix--license-compatibility) for detailed license compatibility and attribution notes.

---

## License

Released under the **MIT License**. See [LICENSE](./LICENSE) for full terms.
