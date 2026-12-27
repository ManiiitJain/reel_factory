# Stage 2 Architecture & Integration Blueprint — `reel_factory`

This document records the finalized **Stage 2 — Combining Required Skills** architecture for `reel_factory`: a unified, conflict-free, CPU-only, zero-MoviePy, FFmpeg-native pipeline that combines verified patterns from 5 open-source repositories and adds 6 original retention upgrades.

---

## 1. Fine-Tuned Module Integration Diagram & Architecture Flow

Base layout adapts **`MoneyPrinterTurbo`**'s clean service-layer decoupling (`config.yaml` + modular services + pluggable render backend contract), with MoviePy, web UI, Redis, and LLM SDKs completely stripped out. All paths are managed via `pathlib.Path`, and every media/probe call invokes `ffmpeg`/`ffprobe` directly via `subprocess.run(args, check=True)` with explicit argument lists.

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

### Implemented Repository Layout

```text
reel_factory/
├── config.example.yaml          # Non-secret defaults (voice, fonts, safe-zone, cache TTL, loudnorm)
├── requirements.txt             # edge-tts, faster-whisper, PyYAML, requests ONLY
├── main.py                      # CLI orchestrator (--script, --batch, --dry-run, --contact-sheet, --debug-safezone, --no-cache)
├── pipeline/
│   ├── __init__.py              # Package metadata, resolve_media_binary(), check_libass_support()
│   ├── script_parser.py         # Module 1: JSON/YAML parsing, validation gate, scene content hashes
│   ├── tts_engine.py            # Module 2: edge-tts synthesis (WordBoundary), retry/silence fallback, ffprobe duration
│   ├── visual_fetcher.py        # Module 3: Pexels 9:16 client, 24h/ID caches, local/gradient fallbacks
│   ├── caption_aligner.py       # Module 4: FFmpeg 16 kHz PCM decode, faster-whisper CPU int8, _merge_subword_tokens(), ASS builder
│   └── renderer.py              # Module 5: FFmpeg filter_complex composer, contact-sheet QA, metadata sidecar writer
├── input/                       # Sample and user JSON/YAML scripts (sample_script.json)
├── cache/                       # Git-ignored: pexels/, clips/, tts/, transcripts/
└── output/                      # Rendered MP4, .metadata.json/.metadata.txt sidecars, and .contact.png QA grids
```

---

## 2. Per-Module Contract Table

| Module | Inputs | Outputs | Caching Key | Error Fallback | Source Repo Inspiration |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`script_parser.py`** | Script file (`.json`/`.yaml`), `Config` (`max_duration_s`, `hook_max_words`) | Validated `ReelScript` dataclass (`title`, `scenes: list[SceneSpec]` with `id`, `keyword`, `text`, `visual_query`, `hash`, `est_duration_s`, `warnings: list[str]`) | N/A (fast deterministic parse); emits canonical `scene.hash = sha256(id \| keyword \| text \| visual_query)` | Hard-fail with clear line/field errors on malformed schema, empty text, duplicate IDs, or non-deterministic fields; emit soft warnings for wordy hooks or `>180s` estimated length | **`miragea-skills/faceless-shorts`** (`id`/`keyword`/`text` scene schema + `--dry-run`) + **`gongnyang/reelforge`** (deterministic pre-render validation gate) + **`MoneyPrinterTurbo`** (config-template layout) |
| **`tts_engine.py`** | `SceneSpec`, `TTSConfig` (`voice`, `rate`, `pitch`), `cache_dir` | `AudioAsset` (`audio_path: Path`, `duration_s: float` via `ffprobe`, `word_boundaries: list[dict]`, `is_fallback: bool`) | `sha256(scene.text \| voice \| rate \| pitch)` → `cache/tts/<key>.mp3` + `<key>.boundaries.json` | **3× exponential backoff retry** (1s, 2s, 4s) on Edge TTS websocket/network errors. After 3 failures: generate deterministic silent MP3 via FFmpeg `anullsrc` sized to `max(1.2, word_count / 2.6)` s, mark `is_fallback=True`, log warning, continue batch | **`MoneyPrinterTurbo`** (`app/services/voice.py` Edge TTS voice/rate/pitch controls) + **`dan2756/ReelForge`** (`studio/voice.py` isolation) + **`faceless-shorts`** (hash cache + real audio-duration pacing) |
| **`visual_fetcher.py`** | `SceneSpec` (`keyword`, `visual_query`), `target_duration_s`, `VisualConfig`, optional `PEXELS_API_KEY` | `VisualAsset` (`path: Path`, `kind: "video" \| "image" \| "gradient"`, `source_id: str`, `is_fallback: bool`) | **Search cache:** `sha256(query \| orientation \| min_dur)` → `cache/pexels/<key>.json` (24h TTL). **Clip cache:** `cache/clips/pexels_<media_id>.mp4` | Missing API key → local `assets/broll/` pool (deterministic hash pick). HTTP 429/timeout/HTML challenge → 2× retry honoring `Retry-After` + delete partial `.part` files → broaden query once → local pool → **deterministic FFmpeg gradient PNG card** (seeded from `scene.hash`) | **`MoneyPrinterTurbo`** (`app/services/material.py` 9:16 aspect filtering, 24h cache, 429/challenge handling, partial-file cleanup) + **`AI-Youtube-Shorts-Generator`** (ID-keyed clip reuse cache) |
| **`caption_aligner.py`** | `list[AudioAsset]`, `list[SceneSpec]`, `CaptionConfig` (`model_chain`, `max_words_per_cue`, safe-zone margins) | `AlignedCaptions` (`ass_path: Path`, `srt_path: Path`, `words_json_path: Path`, `engine_used: str`) | `sha256(audio_sha256 \| audio_mtime \| model_name \| caption_style_ver)` → `cache/transcripts/<key>.json` | **Model fallback chain:** `small` → `base` → `tiny` (all `device="cpu"`, `compute_type="int8"`, `vad_filter=True`). If all Whisper loads/runs fail or `audio.is_fallback=True` → fall back to `edge_tts` `WordBoundary` timestamps → last resort: proportional word distribution across real `duration_s` | **`SYSTRAN/faster-whisper`** (CPU `int8`, `word_timestamps=True`, Silero VAD) + **`MoneyPrinterTurbo`** (`subtitle.py` dual-path Edge vs. Whisper fallback) + **`AI-Youtube-Shorts-Generator`** (`mtime`/hash transcript cache) + **`miragea-voice-mcp`** (short-cue splitting) |
| **`renderer.py`** | `ReelScript`, `list[AudioAsset]`, `list[VisualAsset]`, `AlignedCaptions`, `RenderConfig` | Final `output/<slug>.mp4` (1080×1920, 30 fps, `libx264`, `yuv420p`, AAC 48 kHz) + optional `output/<slug>.contact.png` | Per-scene normalized intermediate segments keyed by `sha256(visual_hash \| audio_hash \| duration_ms \| render_cfg_ver)` | Cleanup temp intermediates on failure via `try/finally`; capture `stderr` tail on non-zero FFmpeg exit with exact command vector logged; fallback `libx264 -preset fast` → `veryfast` if memory constrained | **`MoneyPrinterTurbo`** (pluggable render backend replacing `LocalMoviePyBackend`) + **`AI-Youtube-Shorts-Generator`** (shot-aware 9:16 center `scale`+`crop`) + **`gongnyang/reelforge`** (deterministic render guarantees) |

---

## 3. Six Original Content-Creation Upgrade Specs

All 6 upgrades use **only Python stdlib + FFmpeg/ASS** — zero MoviePy, zero OpenCV, zero GPU, zero paid APIs.

| # | Feature | Retention Impact | Exact FFmpeg / Python Implementation Approach |
| :--- | :--- | :--- | :--- |
| **1** | **Hook-First Visual & Headline Pacing** | Maximizes 0–3s scroll-stop rate by pairing immediate motion with punchy visual hierarchy and preventing bloated openings. | • **Validator (`script_parser.py`):** Warn if Scene 1 exceeds `hook_max_words` (default `12` words / ~3.5s est.) or lacks a `keyword` headline.<br>• **Visual punch (`renderer.py`):** On Scene 1, apply stronger `zoompan` rate (`+0.0014`/frame vs `+0.0008`/frame) or an optional midpoint `1.0 → 1.08` punch-in crop cut if hook exceeds 2.0s, plus brief contrast lift (`eq=contrast=1.06:saturation=1.08`).<br>• **Headline animation (`caption_aligner.py`):** ASS override tags `\fscx125\fscy125\t(0,220,\fscx100\fscy100)\fad(60,150)` on Scene 1's keyword headline. |
| **2** | **Smooth Ken Burns Motion for Static Fallbacks / Images** | Eliminates "dead slide" drop-offs when Pexels is unavailable or image cards are used; every frame retains organic motion without repeating the same move back-to-back. | • Upscale first to `2160×3840` to eliminate FFmpeg integer-coordinate jitter, then run `zoompan` down to `1080×1920`.<br>• Deterministic alternating cycling: `base_direction = int(script.scenes[0].content_hash[:2], 16) % 4`, then `direction_override = (base_direction + idx) % 4` so consecutive scenes cycle smoothly through zoom-in, zoom-out, pan L→R, and pan R→L.<br>• Example (zoom-in): `scale=2160:3840:force_original_aspect_ratio=increase,crop=2160:3840,zoompan=z='min(1.0+0.00080*on,1.120)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s=1080x1920:fps=30,trim=duration={dur},setpts=PTS-STARTPTS,setsar=1,format=yuv420p`. |
| **3** | **Instagram UI Safe-Zone Enforcement** | Prevents likes/comment icons, audio pills, and IG's caption drawer from obscuring headlines or subtitles. | • Set ASS canvas `PlayResX: 1080`, `PlayResY: 1920`.<br>• Reserve **top 14%** (`270px`), **bottom 35% + descender padding** (`696px` margin), **left margin `90px`**, **right margin `140px`** (extra clearance for IG's right-side action rail; usable width `850px`).<br>• **Caption style (`Alignment=2`):** `caption_font_size: 56`, `MarginV=696`, `MarginL=90`, `MarginR=140`.<br>• **Headline style (`Alignment=8`):** `headline_font_size: 74`, `MarginV=290`, `MarginL=90`, `MarginR=140`.<br>• Pre-render check wraps cues to `max_chars_per_line: 22` / `2` lines inside `850px` so text never overflows into UI rails.<br>• Invoke FFmpeg with `cwd=job_dir` and bare relative `ass=captions.ass` to avoid cross-platform Windows path-escaping bugs. |
| **4** | **Broadcast-Ready Audio Polish** | Removes harsh seam clicks/pops between TTS clips and ensures consistent phone-speaker loudness matching Reels/TikTok norms. | • Per-scene resample & fade before concat: `aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,afade=t=in:st=0:d=0.03,afade=t=out:st={dur-0.04}:d=0.04`.<br>• Final mixed audio track: `loudnorm=I=-14:TP=-1.5:LRA=11` (optional `--two-pass-audio` flag for exact measured pass using JSON stats from `stderr`).<br>• Encode with `-c:a aac -b:a 192k -ar 48000 -movflags +faststart`. |
| **5** | **Auto-Generated Reels Metadata Sidecar** | Cuts post-production publishing friction with ready-to-paste copy and discoverability tags — zero LLM cost. | • Built directly into `pipeline/renderer.py` (`write_metadata_sidecars` / `_extract_hashtags`, stdlib only): applies tightened `STOPWORDS` and `-ly` adverb filler filtering on body prose, awards specificity bonuses for longer topic nouns (`>=7` chars), and prioritizes compact title-slug and compound scene-keyword hashtags (e.g., `#whyhoneyneverspoils`, `#3000years`).<br>• Emits `<slug>.metadata.json` and `<slug>.metadata.txt` containing: punchy title, 2-line caption hook (Scene 1 + final CTA), **15 deduplicated hashtags** (topic terms + evergreen niche tags), duration, cache hit ratios, and any TTS/visual fallback flags. |
| **6** | **Pre-Render `--dry-run` & Contact-Sheet QA Mode** | Saves CPU time by catching pacing, duration, and safe-zone layout errors before full encoding. | • **`--dry-run`:** Runs `script_parser` + cache inspection only; prints an ASCII summary table (`Scene ID \| Est. Sec \| Words \| Cache Hit (TTS/Vis) \| Warnings`), flags `>90s` (retention warning) and **`>180s`** (Instagram 3-minute Reels limit alert).<br>• **`--contact-sheet`:** After rendering, runs `ffmpeg -i out.mp4 -vf "select='not(mod(n,{step}))',scale=270:480,tile=4x3" -frames:v 1 out.contact.png` (optional `drawbox` safe-zone guide overlay in `--debug-safezone` mode) for instant visual inspection. |

---

## 4. Stage 5 Implementation Refinements

During end-to-end Stage 5 review and verification, five targeted refinements were incorporated directly into `pipeline/`:

1. **`resolve_media_binary()` + `check_libass_support()` (`pipeline/__init__.py`)** — Resolves configured overrides, auto-detects Homebrew's keg-only `/opt/homebrew/opt/ffmpeg-full/bin/` on macOS ARM64, falls back to `PATH`, and explicitly verifies the `libass` `ass` video filter (`\bass\s+V->V\b`) before attempting renders (failing fast with OS-specific install hints).
2. **Alternating Ken Burns direction cycling (`pipeline/renderer.py`)** — Seeds `base_direction = int(script.scenes[0].content_hash[:2], 16) % 4` and cycles `(base_direction + idx) % 4` per scene so consecutive slides never repeat the same camera move.
3. **`_merge_subword_tokens()` (`pipeline/caption_aligner.py`)** — Re-joins hyphenated and contraction continuation tokens emitted by Whisper (e.g., `"mind"` + `"-blowing"`, `"'s"`, `"'t"`, `"'re"`, `"'ve"`, `"'ll"`, `"'d"`) before cue wrapping so highlighted active words stay natural.
4. **Tightened Instagram safe-zone padding (`config.example.yaml` / `pipeline/caption_aligner.py`)** — Tuned caption defaults to `caption_font_size: 56`, `max_chars_per_line: 22`, and `MarginV: 696` (`safe_margin_bottom_px: 696`) to add descender clearance above Instagram's bottom drawer and eliminate horizontal clipping.
5. **Tightened stopword & compound hashtag scoring (`pipeline/renderer.py`)** — Expanded `STOPWORDS`, filtered `-ly` adverb fillers in body prose (`ADVERB_FILLER_SUFFIX`), added a specificity bonus for longer nouns (`len >= 7`), and prioritized compact title-slug and compound scene-keyword hashtags (e.g., `#whyhoneyneverspoils`, `#3000years`).

---

## 5. Cross-Cutting Determinism & Cross-Platform Guarantees

* **Zero hidden randomness:** Every fallback or visual variation (gradient palette, Ken Burns pan direction, local B-roll selection) is seeded deterministically from `scene.hash`.
* **No Python 3.11-only stdlib:** Uses `PyYAML` + `json` (no `tomllib`), `from __future__ import annotations`, and `pathlib.Path` throughout.
* **Safe subprocesses:** Never uses `shell=True`; always passes `list[str]` and checks return codes with bounded `stderr` diagnostics.
* **Atomic caching:** Writes downloads/renders to `<target>.tmp`/`.part` and atomically commits via `Path.replace()` only on exit code `0`.

---

## 6. Borrow vs. Drop Matrix & License Compatibility

| Repository | What We Borrow | What We Drop | License | Compatibility & Attribution Notes |
| :--- | :--- | :--- | :--- | :--- |
| **`harry0703/MoneyPrinterTurbo`** | Service-layer layout (`app/services/`), dual Edge/Whisper subtitle fallback pattern, Pexels aspect-ratio filtering & 24h search caching, HTTP 429/challenge error handling & stale cache cleanup, config-template separation, pluggable render backend interface | `moviepy==2.2.1` (`LocalMoviePyBackend`), `streamlit`, `fastapi`/`uvicorn`/`starlette`, `redis`, `pydub`, `freetype-py`, `imageio-ffmpeg`, LLM SDKs (`openai`, `google-genai`, `dashscope`, `litellm`) | **MIT** | Compatible with MIT & Apache-2.0. Include original copyright + MIT notice in `THIRD_PARTY_NOTICES.md` if any snippets are adapted. |
| **`SYSTRAN/faster-whisper`** | Direct library dependency (`WhisperModel` with `device="cpu"`, `compute_type="int8"`), `word_timestamps=True`, bundled Silero VAD (`vad_filter`), Hugging Face model caching | CUDA / `cuBLAS` / `cuDNN` GPU stack; `BatchedInferencePipeline` | **MIT** | Compatible direct `pip` dependency. Retain MIT notice only if vendoring code. |
| **`miragea-voice/miragea-skills`** (`faceless-shorts`) & **`RTY2345RR/miragea-voice-mcp`** | Scene schema (`id`, `keyword`, `text`), hash-based per-scene TTS/render caching, audio-duration-driven scene pacing, short-cue caption splitting concept, `--dry-run` CLI flag | `MIRAGEA_API_KEY` / paid Miragea speech API, voice cloning backend, `mcp` SDK, `httpx` | **MIT** *(code only)* | Compatible. Proprietary Miragea API is **not** used. Credit MIT notice if adapting helper code. |
| **`gongnyang/reelforge`** | Deterministic render rules (no wall-clock/random drift), pre-render validation/lint gate concept, contact-sheet preview QA idea | Node.js runtime, `Hyperframes 0.7.26` HTML renderer, Korean-first templates/assumptions | **Apache-2.0** | Compatible with MIT (one-way). **If copying code verbatim:** must preserve Apache-2.0 license text, original copyright, any `NOTICE` file, and mark modified files. Clean-room Python re-implementation avoids notice propagation; brief attribution in `THIRD_PARTY_NOTICES.md` is recommended. |
| **`dan2756/ReelForge`** | Isolated TTS module design (`studio/voice.py`), word-by-word high-contrast caption pacing concept, agent-friendly CLI contract | Python 3.11+ requirement, `kokoro-onnx` / `onnxruntime`, Blender, Bun, Chromium/Chrome/Edge stats scraping | **MIT** *(Kokoro model is Apache-2.0, unused)* | Compatible. Neither Kokoro nor Blender/Bun/Chromium are bundled. |
| **`Anil-matcha/AI-Youtube-Shorts-Generator`** | `mtime`-aware transcript caching & ID-keyed downloaded-clip reuse, shot-aware vs. dynamic 9:16 vertical crop concepts, clean `pipeline.py` CLI orchestration | `MUAPI_API_KEY` API mode, `openai` / `google-genai` / Ollama highlight ranking, `yt-dlp`, `torch`, `opencv-python` | **MIT** | Compatible. Credit MIT notice in `THIRD_PARTY_NOTICES.md` if adapting helpers. |

> **Runtime binary note:** `ffmpeg` and `ffprobe` remain user-installed system dependencies (not vendored inside the repository).
