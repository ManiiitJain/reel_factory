# Product Requirements Document (PRD) — `reel_factory`

| Field | Value |
| :--- | :--- |
| **Product** | `reel_factory` — CPU-Only, FFmpeg-Native Faceless Instagram Reels Generator |
| **Repository** | `https://github.com/ManiiitJain/reel_factory` |
| **Status** | Stage 6 Complete — Verified, Documented & Released |
| **License** | MIT |
| **Target Runtime** | Python 3.10+, CPU-only, FFmpeg + `ffprobe` |

---

## 1. Problem Statement

Creators, indie builders, and technical educators who produce faceless short-form video face three recurring friction points with existing open-source tools:

1. **Fragile, bloated stacks:** Many generators rely on `moviepy` (memory leaks, broken subprocess handles, v1→v2 API breakage), GPU-only PyTorch stacks, Node.js/headless-browser renderers, or multi-container web UIs that overwhelm lightweight laptops.
2. **Hidden paid API lock-in:** Tools marketed as "open-source" frequently require paid LLM, TTS, or video-API keys (`OPENAI_API_KEY`, `MIRAGEA_API_KEY`, `MUAPI_API_KEY`) just to render a basic 20-second Reel.
3. **Poor Instagram Reels polish:** Off-the-shelf outputs routinely place subtitles behind Instagram's bottom caption drawer or right-side action rail, leave static image slides motionless, clip audio at cut seams, or ship uneven loudness levels.

`reel_factory` solves this by providing a lean, deterministic, zero-MoviePy Python CLI that turns structured scripts into publication-ready 1080×1920 Instagram Reels on commodity CPUs — with zero mandatory paid APIs.

---

## 2. Target Users

* **Solo technical & educational creators** batch-producing faceless tips, facts, or explainer Reels from JSON/YAML scripts.
* **Automation engineers & AI-agent workflows** that generate structured scene scripts upstream and invoke a reliable, deterministic CLI renderer downstream.
* **Developers on CPU-only machines** (macOS ARM64, Linux laptops, headless VPS nodes, Windows workstations) who want predictable FFmpeg subprocess builds without Docker, Node.js, or CUDA setup.

---

## 3. Goals & Non-Goals

### Goals
* Render vertical **1080×1920 (9:16), 30 fps, H.264/AAC** Instagram Reels entirely via **FFmpeg + `ffprobe` subprocesses**.
* Run smoothly on **CPU-only** hardware with only 4 pip dependencies (`edge-tts`, `faster-whisper`, `PyYAML`, `requests`).
* Operate completely free of mandatory paid API keys (only an optional free `PEXELS_API_KEY`).
* Deliver high-retention defaults out of the box: hook-first pacing, Ken Burns motion, Instagram UI safe-zone enforcement, `-14 LUFS` audio polish, metadata sidecars, and `--dry-run` / contact-sheet QA.
* Cache every expensive artifact deterministically so single-line edits only recompute the affected scene.

### Non-Goals
* No built-in LLM scriptwriter or paid AI-image/video generation SDKs (scripts are supplied as JSON/YAML).
* No GUI / web dashboard (no Streamlit, FastAPI, Redis, or React frontend).
* No talking-head face tracking or OpenCV computer-vision reframing in the core pipeline.
* No automated social-media uploading, account login, or stats scraping (no Chromium/Playwright).
* No `moviepy`, Blender, Node.js/Hyperframes, or GPU/CUDA runtime requirements.

---

## 4. Functional Requirements

| ID | Requirement | Description |
| :--- | :--- | :--- |
| **FR-01** | **Script Ingestion & Validation** | Accept JSON or YAML scripts containing `title`, optional `cta`, and ordered `scenes` (`id`, `keyword`, `text`, optional `visual_query`). Reject malformed schemas, empty text, or duplicate scene IDs before any network/CPU work. Compute canonical SHA-256 hash per scene. |
| **FR-02** | **Hook & Duration Validation** | Warn if Scene 1 exceeds configurable `hook_max_words` (default `12` words / ~3.5s) or lacks a `keyword` headline. Warn on estimated duration `>90s` (retention sweet spot) and flag `>180s` (Instagram 3-minute Reels limit). |
| **FR-03** | **Text-to-Speech Synthesis** | Synthesize per-scene narration with `edge-tts` using configurable `voice`, `rate`, and `pitch`. Capture `WordBoundary`/`SentenceBoundary` metadata via `edge_tts.SubMaker`. Probe true duration via `ffprobe`. Cache by `(text, voice, rate, pitch)` hash. |
| **FR-04** | **Visual Fetching & Gradient Fallback** | Query Pexels API (when `PEXELS_API_KEY` is present) filtering strictly for 9:16 vertical assets. Cache search JSON for 24h and reuse downloaded clips by media ID. Fall back deterministically to a local `assets/broll/` pool or FFmpeg-generated gradient PNG cards seeded from `scene.hash`. |
| **FR-05** | **Word-Level Caption Alignment & ASS Styling** | Align narration audio using `faster-whisper` (`device="cpu"`, `compute_type="int8"`, `word_timestamps=True`, Silero VAD). Emit short-cue ASS subtitles with active-word highlight tags (plus optional SRT and word-level JSON). |
| **FR-06** | **Hook-First Pacing & Ken Burns Motion** | Apply animated ASS scale-in headline pop, tighter Ken Burns zoom rate, and subtle contrast lift on Scene 1. Apply jitter-free 2× upscaled `zoompan` motion to all static images and gradient fallback cards. |
| **FR-07** | **Instagram Safe-Zone Enforcement** | Render all headlines and captions strictly inside `x ∈ [90, 940]` and `y ∈ [270, 1248]` on the 1080×1920 canvas (`MarginL=90`, `MarginR=140`, top `14%`, bottom `35%`). Estimate and wrap cues to fit `850px` usable width (max 2 lines). |
| **FR-08** | **Pure-FFmpeg Composition & Audio Polish** | Scale/crop clips cleanly to 1080×1920 30 fps (`setsar=1`), concatenate with uniform 48 kHz stereo audio + 30ms/40ms seam `afade`, normalize final audio to `-14 LUFS` (`loudnorm`), burn in ASS captions via relative `cwd`-scoped path, and export H.264 (`yuv420p`) + AAC 192k (`+faststart`). |
| **FR-09** | **Batch CLI Mode** | Support both single-script invocation and directory batch processing (`cli.py scripts/batch/`), isolating per-job failures so one bad script does not abort the rest of the batch. |
| **FR-10** | **Metadata Sidecar Export** | Generate `<slug>.metadata.json` and `<slug>.metadata.txt` beside each MP4 with a punchy title, 2-line caption hook, 15 deduplicated topic/evergreen hashtags, duration, cache hit ratio, and fallback flags — zero LLM required. |
| **FR-11** | **`--dry-run` & Contact-Sheet QA** | Provide `--dry-run` (summary table of scenes, durations, warnings, and cache status without rendering) and `--contact-sheet` (thumbnail grid PNG, plus optional `--debug-safezone` box overlays). |

---

## 5. Non-Functional Requirements

* **NFR-01 — CPU-Only Execution:** Full pipeline must complete without CUDA, ROCm, Metal PyTorch, or GPU hardware acceleration.
* **NFR-02 — Zero MoviePy:** No import or transitive dependency on `moviepy` or `imageio-ffmpeg`.
* **NFR-03 — Cross-Platform Paths & Subprocesses:** Use `pathlib.Path` everywhere, invoke `ffmpeg`/`ffprobe` with `list[str]` and `shell=False`, and pass relative `captions.ass` using `cwd=job_dir` to avoid OS-specific filter escaping issues.
* **NFR-04 — Determinism & Atomic Caching:** Seed all fallback/variation choices (Ken Burns direction, gradient palette, local B-roll pick) from `scene.hash`. Write downloads and intermediate media to `.tmp`/`.part` files and atomically `Path.replace()` on success.
* **NFR-05 — Python Compatibility:** Target Python 3.10+ cleanly (avoid Python 3.11-only stdlib modules such as `tomllib`).
* **NFR-06 — Error Handling & Observability:** Log structured per-stage progress, cache hit/miss counts, fallback activations, and bounded `stderr` tails on FFmpeg failures. Clean up temporary files inside `try/finally` blocks.

### Error Handling & Fallback Matrix

| Stage | Failure Condition | Fallback Behavior |
| :--- | :--- | :--- |
| `script_parser.py` | Malformed JSON/YAML, missing required keys, duplicate `id` | Fail fast with exact field path and clear remediation message |
| `tts_engine.py` | Edge TTS timeout / websocket / HTTP error | 3× exponential backoff (`1s`, `2s`, `4s`) → deterministic FFmpeg `anullsrc` silent MP3 matched to estimated speech length (`is_fallback=True`) |
| `visual_fetcher.py` | No `PEXELS_API_KEY`, HTTP 429, timeout, HTML challenge | Retry 2× honoring `Retry-After` (cleanup `.part`) → broaden query once → local `assets/broll/` pool → deterministic FFmpeg gradient PNG card |
| `caption_aligner.py` | Whisper model OOM/load failure or silent fallback audio | Cascade `small` → `base` → `tiny` (CPU `int8`) → `edge_tts` `WordBoundary` timestamps → linear word distribution across real `duration_s` |
| `renderer.py` | FFmpeg memory pressure or non-zero exit | Fall back `libx264 -preset fast` → `veryfast`; on hard failure log command vector + `stderr` tail and remove partial `.tmp` artifacts |

---

## 6. Acceptance Criteria

1. Running `python3 cli.py <script>.json --dry-run` validates schema, flags a >12-word hook and >180s script, prints cache status, and exits `0` without calling `ffmpeg` encoding.
2. Running `python3 cli.py <script>.json --contact-sheet` with **no `PEXELS_API_KEY`** produces a playable `1080×1920`, `30 fps`, `H.264/AAC` MP4 using animated Ken Burns gradient backgrounds, `-14 LUFS` audio, safe-zone ASS captions, `.metadata.json`, `.metadata.txt`, and `.contact.png`.
3. Re-running the identical script hits TTS, visual, transcript, and segment caches (near-instant rebuild). Editing one scene's text only invalidates that scene's TTS/segment caches.
4. `ffprobe` confirms output video stream is `1080×1920`, `yuv420p`, `30 fps`, and audio stream is `aac`, `48000 Hz`, stereo, with measured loudness near `-14 LUFS`.
5. `--debug-safezone` contact sheet visually confirms zero headline or caption pixels enter top 14% (`<270px`), bottom 35% (`>1248px`), left `<90px`, or right `>940px`.
6. Zero imports of `moviepy`, `cv2`, `torch`, `openai`, or `google.genai` anywhere in the repo.
7. Automated smoke/unit test suite passes on CPU in Python 3.10+.

---

## 7. Project Roadmap (Stages 1–6)

| Stage | Name | Status | Key Deliverables |
| :--- | :--- | :--- | :--- |
| **Stage 1** | **Repository Research & Audit** | ✅ Done | Comparative analysis of 5 open-source repos, licenses, dependencies, and Reels 2026 specs ([RESEARCH.md](./RESEARCH.md)) |
| **Stage 2** | **Combine Skills & Integration Plan** | ✅ Done | Fine-tuned 5-module blueprint, Mermaid architecture diagram, 6 original upgrades, license checklist ([ARCHITECTURE.md](./ARCHITECTURE.md)) |
| **Stage 2.5** | **Documentation & GitHub Baseline** | ✅ Done | `README.md`, `LICENSE`, `.gitignore`, `docs/PRD.md`, `docs/TECH_STACK.md`, `docs/ARCHITECTURE.md`, `docs/RESEARCH.md` pushed to `main` |
| **Stage 3** | **Build the Python Codebase** | ✅ Done | `config.example.yaml`, `requirements.txt`, `main.py`, `pipeline/` (5 core modules + metadata sidecars), `input/sample_script.json` |
| **Stage 4** | **Integration QA & End-to-End Tuning** | ✅ Done | Verified CPU-only end-to-end render (`1080×1920`, `30 fps`, `32.17s`, `~2.04 MiB`, `11s`), `edge-tts` WordBoundary & FFmpeg PCM Whisper fixes |
| **Stage 5** | **Review Hardening & Output Polish** | ✅ Done | `resolve_media_binary()` + `check_libass_support()`, alternating Ken Burns cycling, `_merge_subword_tokens()`, safe-zone padding (`56px`/`22ch`/`MarginV: 696`), tightened hashtag scoring |
| **Stage 6** | **Final Documentation Sync & Handover** | ✅ Done | Updated `README.md`, `docs/TECH_STACK.md`, `docs/ARCHITECTURE.md`, and `docs/PRD.md`; pushed to `origin/main` and synced to Google Drive |
