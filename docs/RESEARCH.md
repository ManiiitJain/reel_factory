# Stage 1 Research Brief — `reel_factory`

This brief documents the **Stage 1** findings that informed our Stage 2 integration plan: Instagram Reels 2026 technical specifications, UI safe-zone geometry, and a comparative audit of 5 open-source short-form video repositories.

---

## 1. Instagram Reels 2026 Technical Specifications & Safe Zones

### Recommended Export Spec

| Parameter | Target Value | Rationale |
| :--- | :--- | :--- |
| **Resolution** | `1080 × 1920` px | Native full-HD vertical canvas for Instagram Reels |
| **Aspect Ratio** | `9:16` (`setsar=1`) | Prevents letterboxing, cropping drift, or platform re-scaling blur |
| **Frame Rate** | `30 fps` | Smooth motion for stock B-roll and Ken Burns `zoompan` without doubling CPU encode cost of 60 fps |
| **Video Codec** | `H.264` (`libx264`), `yuv420p` | Universal hardware/mobile playback compatibility |
| **Container Flags** | `.mp4` with `-movflags +faststart` | Moves `moov` atom to front for instant streaming/upload parsing |
| **Audio Codec** | `AAC`, `48 kHz`, stereo, `192 kbps` | Clean voice fidelity and seamless concatenation across scenes |
| **Loudness Target** | **`-14 LUFS`** integrated (`TP -1.5 dBTP`, `LRA 11`) | Matches mobile social-feed loudness expectations without harsh limiting |
| **Duration Sweet Spot** | **`15–30 s`** *(retention warning `>90 s`; hard flag `>180 s`)* | Short, high-density hooks maximize completion & replay rate; Instagram Reels caps standard Reels uploads at 3 minutes (`180 s`) |

### UI Safe-Zone Geometry (`1080 × 1920`)

Instagram overlays persistent UI chrome over Reels playback (top header/camera/audio badges, bottom caption drawer/music ticker/progress bar, and right-side like/comment/share/save action rail). All burned-in text (keyword headlines and active-word ASS captions) must remain strictly inside the unobstructed safe rectangle:

| Boundary | Reserved Clearance | Pixel Coordinate (`1080×1920`) | Purpose |
| :--- | :--- | :--- | :--- |
| **Top** | ~`14%` | `0 → 270 px` (headline starts at `y = 290 px`) | Clears status bar, "Reels" header, and top icons |
| **Bottom** | ~`35%` | `1248 → 1920 px` (`MarginV = 672 px` for `\an2`) | Clears profile handle, caption drawer, audio ticker, progress bar |
| **Left** | ~`8.3%` | `0 → 90 px` (`MarginL = 90 px`) | Prevents edge clipping on rounded/cropped viewports |
| **Right** | ~`13%` | `940 → 1080 px` (`MarginR = 140 px`) | Clears right-side action rail (like, comment, share, save, menu) |
| **Safe Box** | `850 × 978 px` | `x ∈ [90, 940]`, `y ∈ [270, 1248]` | Guaranteed unobstructed band for headlines and 2-line captions |

---

## 2. Open-Source Repository Comparison

| Repository | License | Runtime / Core Deps | Stages Implemented | Key Reusable Patterns | Dealbreakers vs. `reel_factory` Constraints |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`harry0703/MoneyPrinterTurbo`** | **MIT** | Python, `moviepy==2.2.1`, `edge_tts==7.3.1`, `faster-whisper==1.1.0`, `fastapi`, `streamlit`, `redis`, `openai`, `google-genai`, `litellm` | LLM script gen, TTS, Pexels/Pixabay/Coverr stock sourcing, Edge/Whisper subtitles, MoviePy rendering (`LocalMoviePyBackend`), WebUI + API | Service-layer decoupling (`app/services/`), `config.example.toml` separation, Pexels 9:16 filtering + 24h cache + HTTP 429/challenge handling, dual Edge/Whisper subtitle fallback, pluggable `render_backend` contract | `moviepy==2.2.1` (violates zero-MoviePy constraint; v1→v2 API breakage & handle leaks), heavy WebUI/API/Redis/LLM SDK bloat |
| **`SYSTRAN/faster-whisper`** | **MIT** | Python 3.9+, `ctranslate2`, `av` (PyAV), `tokenizers`, `huggingface-hub`, `numpy` | Single-stage local transcription, Silero VAD (`vad.py`), word-level timestamps (`transcribe.py`) | `WhisperModel(..., device="cpu", compute_type="int8")`, `word_timestamps=True` iterating `segment.words`, bundled Silero VAD ONNX (`vad_filter=True`), Hugging Face model caching | None for CPU (`cuBLAS`/`cuDNN` only needed for optional NVIDIA GPU mode). Selected as direct core dependency. |
| **`miragea-voice/miragea-skills`** (`faceless-shorts` on Codeberg) & **`RTY2345RR/miragea-voice-mcp`** (GitHub / PyPI `tts-mcp-server`) | **MIT** *(code only)* | `shorts.py`: Python 3, FFmpeg, Miragea API (`MIRAGEA_API_KEY`). MCP server: `mcp`, `httpx` | JSON scene list → Miragea TTS → hash cache → audio-duration-driven pacing → FFmpeg word-highlight captions (`1080×1920` MP4) + `--dry-run` | Clean JSON scene schema (`id`, `keyword`, `text`), hash-based per-scene caching, audio-duration-driven pacing, short-cue caption splitting (for Shorts/TikTok), `--dry-run` CLI flag | Requires paid/account-based `MIRAGEA_API_KEY`; MCP repo pulls `mcp` + `httpx` (unnecessary) |
| **`gongnyang/reelforge`** | **Apache-2.0** | Node.js (`npm ci`), `Hyperframes 0.7.26` HTML renderer | Agent-native brief → deterministic HTML templates → lint/validation gates → rendered short/long video | Deterministic render rules (banning wall-clock/random drift), pre-render validation/lint gate (`direction-lint.mjs` concept), contact-sheet QA (`craft-contact-sheet.mjs`) | Wrong runtime (Node.js + Hyperframes instead of Python + FFmpeg); Korean-first templates/assumptions |
| **`dan2756/ReelForge`** | **MIT** *(Kokoro model Apache-2.0)* | Python **3.11+**, `kokoro-onnx`, `onnxruntime`, Blender, FFmpeg, Bun, Chromium/Chrome/Edge | Agent skill (`SKILL.md`), isolated local voice (`studio/voice.py`), FFmpeg composition, word-by-word captions, optional 3D & stats scraping | Isolated voice module design (`studio/voice.py`), bold word-by-word caption pacing concept, agent-friendly CLI contract | Python **3.11+** (stricter than our 3.10+ target); heavy Blender, Bun, Chromium, and Kokoro-ONNX footprint |
| **`Anil-matcha/AI-Youtube-Shorts-Generator`** | **MIT** | Python 3.10+, FFmpeg; local mode adds `yt-dlp`, `faster-whisper`, `openai`, `google-genai`, `opencv-python`, optional `torch` | API mode (`MUAPI_API_KEY`) or `--mode local`: download → transcribe → LLM highlight rank → FFmpeg/OpenCV vertical crop | `mtime`-aware transcript caching, ID-keyed clip reuse (`source_<id>.mp4`), shot-aware vs. dynamic face-tracking crop modes (`--crop-mode shot` vs. `face`), clean `pipeline.py` CLI | Paid default `MUAPI_API_KEY`; LLM API keys required in local mode; `yt-dlp`, `torch`, and `opencv-python` out of scope for lean B-roll Reels |

> **Verification note on `miragea-shorts`:** On Codeberg, the faceless-shorts script resides inside `miragea-voice/miragea-skills` (`skills/faceless-shorts/scripts/shorts.py`), while `RTY2345RR/miragea-voice-mcp` on GitHub is also distributed on PyPI as `tts-mcp-server`.

---

## 3. Synthesis & Key Takeaways for Stage 2 → Stage 3

1. **No single repo satisfies all constraints out of the box** — combining the best slice of each yields a leaner, faster, zero-MoviePy architecture than any individual upstream project.
2. **`faster-whisper` (`int8` CPU)** paired with **`edge-tts`** delivers zero-cost, high-accuracy word-level alignment with resilient fallback paths (`small` → `base` → `tiny` → Edge boundaries).
3. **Pure FFmpeg `filter_complex`** cleanly replaces both `moviepy` and `opencv-python` for faceless B-roll Reels while unlocking native Ken Burns `zoompan`, `libass` active-word highlighting, and `-14 LUFS` `loudnorm` polish.
4. **Deterministic content-hash caching** (borrowed from `faceless-shorts`, `MoneyPrinterTurbo`, and `AI-Youtube-Shorts-Generator`) eliminates redundant TTS, Pexels, Whisper, and FFmpeg work during iterative script editing and batch runs.
5. **License posture is clean:** 5 MIT references + 1 Apache-2.0 conceptual reference (`gongnyang/reelforge`), all compatible with releasing `reel_factory` under the **MIT License**.
