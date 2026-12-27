# Technical Stack & Architectural Decisions — `reel_factory`

This document defines the exact approved runtime stack for `reel_factory`, documents the tools intentionally excluded, and captures cross-platform hardware assumptions.

---

## 1. Approved Runtime Stack

| Layer | Component | Version / Spec | Purpose & Rationale |
| :--- | :--- | :--- | :--- |
| **Language** | **Python** | `>=3.10` | Clean typing, dataclasses, `pathlib.Path`, broad OS/CI availability. Avoids 3.11-only stdlib (e.g., `tomllib`) to honor 3.10+ compatibility. |
| **TTS Engine** | **`edge-tts`** | `7.4.2` (verified in `.venv`) | Free, zero-API-key neural text-to-speech with voice/rate/pitch control and `WordBoundary` timing metadata (explicitly requested via `boundary="WordBoundary"`). |
| **Speech Alignment** | **`faster-whisper`** | `1.2.1` (verified in `.venv`, CTranslate2 backend) | Fast CPU-only transcription with `device="cpu"`, `compute_type="int8"`, bundled Silero VAD (`vad_filter=True`), and `word_timestamps=True`. Fallback chain: **`small` → `base` → `tiny`**. |
| **Config & Scripts** | **`PyYAML`** | `6.0.5` (verified in `.venv`) | Human-readable YAML config (`config.yaml`) and YAML/JSON input scripts with zero Python 3.11 dependency. |
| **HTTP Client** | **`requests`** | `2.34.2` (verified in `.venv`) | Minimal, battle-tested synchronous client for optional Pexels API calls, `Retry-After` handling, and streamed chunked downloads. |
| **Media Engine** | **FFmpeg + `ffprobe`** | `ffmpeg-full 9.1_1` / `libass 0.17.5_1` (verified macOS ARM64) | Native decoding, `scale`+`crop` 9:16 reframing, `zoompan` Ken Burns animation, `libass` ASS subtitle burn-in, `afade`/`loudnorm` audio polish, H.264/AAC encoding, and exact media probing — invoked exclusively via `subprocess.run(..., check=True)` with `list[str]` arguments. |
| **Standard Library** | `pathlib`, `subprocess`, `hashlib`, `dataclasses`, `json`, `asyncio`, `logging`, `argparse`, `tempfile` | Python stdlib | Zero-bloat CLI, atomic file caching, cross-platform paths, deterministic hashing, and structured sidecar generation. |

### `faster-whisper` CPU Fallback Chain

To balance alignment precision and CPU/RAM resilience across diverse hardware:

1. **`small`** (`device="cpu"`, `compute_type="int8"`) — Default primary model; highest word-timing accuracy on narration audio while remaining practical on modern CPUs.
2. **`base`** (`device="cpu"`, `compute_type="int8"`) — First fallback if `small` fails to load, exceeds memory constraints, or times out.
3. **`tiny`** (`device="cpu"`, `compute_type="int8"`) — Lightweight fallback for constrained environments.
4. **Non-Whisper fallback** — If all Whisper models fail or `tts_engine` produced a silence-padded fallback clip, consume `edge-tts` `WordBoundary` metadata or fall back to proportional word distribution across true `ffprobe` duration.

*(Note: `faster-whisper` depends transitively on `ctranslate2`, `av` [PyAV], `tokenizers`, `huggingface-hub`, and `numpy`. No CUDA/cuBLAS/cuDNN packages are required on CPU.)*

### Verified Stage 5 Compatibility Fixes

Two real-world library compatibility issues surfaced during Stage 5 end-to-end verification and are handled cleanly in the pipeline:

1. **`edge-tts 7.4.2` explicit `boundary="WordBoundary"` parameter (`pipeline/tts_engine.py`)**
   * Newer `edge-tts` releases default `Communicate(...)` to `SentenceBoundary` events, omitting word-level timing chunks needed for the caption fallback path.
   * `_synthesize_edge_tts_async()` now passes `boundary="WordBoundary"` explicitly (with a `TypeError` fallback to the legacy signature if run against older `edge-tts` versions).
2. **`faster-whisper 1.2.1` / PyAV bypass via direct FFmpeg PCM decoding (`pipeline/caption_aligner.py`)**
   * Passing file paths directly into `WhisperModel.transcribe()` routes decoding through PyAV (`av`), which can fail with `metadata_errors` incompatibilities across newer PyAV / FFmpeg combinations.
   * `_decode_audio_16k_mono_f32()` bypasses PyAV by decoding narration audio directly with FFmpeg (`-f f32le -acodec pcm_f32le -ac 1 -ar 16000 pipe:1`) into a NumPy `float32` array before calling `model.transcribe(...)` (falling back to the raw file path only if NumPy or FFmpeg decoding is unavailable).

---

## 2. What We Intentionally Excluded & Why

| Excluded Tool / Dependency | Where Seen | Why Excluded |
| :--- | :--- | :--- |
| **`moviepy`** (and `imageio-ffmpeg`) | `MoneyPrinterTurbo` | Direct project constraint violation. Adds large abstraction overhead, v1→v2 breaking API churn, zombie subprocess/handle-leak bugs, and slower pixel piping compared to native FFmpeg `filter_complex`. |
| **CUDA / PyTorch (`torch`)** | Optional in `AI-Youtube-Shorts-Generator` | Massive download footprint (GBs) and GPU requirement. `faster-whisper` runs natively on CPU `int8` via CTranslate2 without PyTorch. |
| **OpenCV (`opencv-python`)** | `AI-Youtube-Shorts-Generator` | Heavy native binary unnecessary for faceless B-roll Reels. Shot-aware/center 9:16 `scale`+`crop` in pure FFmpeg handles vertical reframing with zero CV overhead. |
| **Node.js / `Hyperframes`** | `gongnyang/reelforge` | Introduces a second runtime ecosystem (`npm ci`, version-pinned HTML frame renderer) incompatible with our pure-Python + FFmpeg mandate. |
| **Blender / Bun / Chromium** | `dan2756/ReelForge` | Extreme installation footprint for 3D segments, UI windows, and browser-based stats scraping — far outside lean batch Reel generation. |
| **Streamlit / FastAPI / Uvicorn / Redis** | `MoneyPrinterTurbo` | Unneeded web-server, UI, and broker infrastructure for a CLI-first local/batch pipeline. |
| **Paid LLM / TTS / Video APIs** (`openai`, `google-genai`, `dashscope`, `litellm`, `MIRAGEA_API_KEY`, `MUAPI_API_KEY`) | `MoneyPrinterTurbo`, `miragea-skills`, `AI-Youtube-Shorts-Generator` | Violates our zero-mandatory-paid-API rule. Users provide JSON/YAML scripts directly, TTS uses free `edge-tts`, and metadata/hashtags are extracted deterministically. |
| **`yt-dlp`** | `AI-Youtube-Shorts-Generator` | Out of scope (we consume Pexels B-roll, local footage, or generated gradient cards rather than scraping YouTube videos). |
| **`kokoro-onnx` / `onnxruntime`** | `dan2756/ReelForge` | Adds large local model downloads and extra runtime dependencies when `edge-tts` already provides crisp neural voices with boundary timestamps. |
| **`mcp` / `httpx`** | `miragea-voice-mcp` | MCP protocol SDK and second HTTP client are unnecessary; `requests` covers our single optional Pexels integration. |
| **`tomllib` (Python 3.11+)** | Modern TOML configs | Excluded so the codebase stays 100% compatible with **Python 3.10+**. `PyYAML` covers configuration cleanly. |

---

## 3. System & Hardware Assumptions

### Minimum Target Environment
* **CPU:** Any dual-core or better x86_64 or ARM64 processor (no GPU required).
* **RAM:** 4 GB minimum (8 GB+ recommended when running `faster-whisper` `small` in `int8` mode).
* **Disk:** ~1.5–2 GB free for cached Whisper weights, temporary FFmpeg intermediates, and Pexels B-roll clip cache.
* **Network:** Required only for `edge-tts` synthesis, first-time Hugging Face Whisper model download, and optional Pexels API fetching. Cached runs work offline.

### Platform Notes

| Platform | FFmpeg Installation & Notes | Path / Tooling Notes |
| :--- | :--- | :--- |
| **macOS (Apple Silicon / ARM64)** | `brew install ffmpeg-full` (verified `ffmpeg-full 9.1_1` with `libass 0.17.5_1` and `libx264`). Default `brew install ffmpeg` 9.x omits `libass`. | Keg-only binaries live at `/opt/homebrew/opt/ffmpeg-full/bin/`; `resolve_media_binary()` auto-detects them ahead of `PATH`. |
| **Linux (x86_64 / ARM64)** | `apt install ffmpeg` / `dnf install ffmpeg` (ensure distro package includes `libass` and `libx264`). | Works smoothly in headless containers and CI runners; avoid relying on system GUI fonts by specifying a known font path or bundled open-licensed font. |
| **Windows (10/11)** | `winget install Gyan.FFmpeg` or Chocolatey `choco install ffmpeg`. Ensure `ffmpeg.exe` and `ffprobe.exe` are on `PATH`. | Always invoke FFmpeg with `cwd=job_dir` and pass a relative `ass=captions.ass` filter argument to sidestep Windows drive-letter colon escaping (`C:\...`). |

### Required FFmpeg Capabilities
At startup, the pipeline assumes `ffmpeg` and `ffprobe` support:
* **Video encoders/filters:** `libx264`, `scale`, `crop`, `zoompan`, `eq`, `setsar`, `tile`, `select`, `drawbox`
* **Subtitle renderer:** `libass` (`ass` filter)
* **Audio sources/filters:** `aac`, `anullsrc`, `aresample`, `aformat`, `afade`, `loudnorm`, `concat`
* **Container flag:** `-movflags +faststart` (progressive web/mobile playback)

### Runtime Binary & Licensing Boundary
`ffmpeg` and `ffprobe` are treated strictly as **user-installed external system dependencies** — never vendored inside the repository — so `reel_factory` stays free of FFmpeg binary redistribution licensing obligations.
