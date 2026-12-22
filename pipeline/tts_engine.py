"""Text-to-speech engine using edge-tts with hash caching, retries, and seam polish."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pipeline import resolve_media_binary
from pipeline.script_parser import SceneSpec

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AudioAsset:
    """Synthesized (or cached) narration audio for a single scene."""

    scene_id: str
    audio_path: Path
    cache_key: str
    duration_s: float
    start_s: float
    end_s: float
    word_boundaries: list[dict[str, Any]]
    cache_hit: bool
    is_fallback: bool


@dataclass(frozen=True)
class AudioTrack:
    """Per-scene audio assets plus the concatenated uniform narration track."""

    scenes: list[AudioAsset]
    concat_path: Path
    total_duration_s: float


def probe_audio_duration(audio_path: Path, ffprobe_bin: str | None = None) -> float:
    """Measure exact media duration in seconds using ffprobe."""
    probe = ffprobe_bin or resolve_media_binary("ffprobe") or "ffprobe"
    cmd = [
        probe,
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(audio_path),
    ]
    result = subprocess.run(cmd, check=True, capture_output=True, text=True)
    raw = result.stdout.strip()
    if not raw:
        raise RuntimeError(f"ffprobe returned empty duration for {audio_path}")
    return max(0.05, float(raw))


def compute_tts_cache_key(text: str, voice: str, rate: str, pitch: str) -> str:
    payload = f"{text.strip()}|{voice.strip()}|{rate.strip()}|{pitch.strip()}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _extract_word_boundary(chunk: dict[str, Any]) -> dict[str, Any] | None:
    """Convert an edge-tts boundary chunk (100ns ticks) into seconds."""
    if chunk.get("type") != "WordBoundary":
        return None
    text = str(chunk.get("text", "")).strip()
    if not text:
        return None
    offset_ticks = float(chunk.get("offset", 0.0))
    duration_ticks = float(chunk.get("duration", 0.0))
    start_s = offset_ticks / 10_000_000.0
    end_s = max(start_s + 0.04, (offset_ticks + duration_ticks) / 10_000_000.0)
    return {
        "word": text,
        "start": round(start_s, 3),
        "end": round(end_s, 3),
    }


async def _synthesize_edge_tts_async(
    text: str,
    voice: str,
    rate: str,
    pitch: str,
    mp3_path: Path,
) -> list[dict[str, Any]]:
    import edge_tts

    tmp_mp3 = mp3_path.with_suffix(".tmp.mp3")
    try:
        communicate = edge_tts.Communicate(
            text=text,
            voice=voice,
            rate=rate,
            pitch=pitch,
            boundary="WordBoundary",
        )
    except TypeError:
        communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate, pitch=pitch)
    word_boundaries: list[dict[str, Any]] = []

    try:
        with tmp_mp3.open("wb") as handle:
            async for chunk in communicate.stream():
                chunk_type = chunk.get("type")
                if chunk_type == "audio":
                    handle.write(chunk["data"])
                else:
                    boundary = _extract_word_boundary(chunk)
                    if boundary is not None:
                        word_boundaries.append(boundary)

        if not tmp_mp3.exists() or tmp_mp3.stat().st_size == 0:
            raise RuntimeError("edge-tts produced an empty audio file.")

        tmp_mp3.replace(mp3_path)
    finally:
        if tmp_mp3.exists():
            tmp_mp3.unlink(missing_ok=True)

    return word_boundaries


def _generate_silence_mp3(
    output_path: Path,
    duration_s: float,
    sample_rate: int = 48000,
    ffmpeg_bin: str | None = None,
) -> None:
    """Create a deterministic silent MP3 using FFmpeg anullsrc."""
    ffmpeg = ffmpeg_bin or resolve_media_binary("ffmpeg") or "ffmpeg"
    tmp_path = output_path.with_suffix(".tmp.mp3")
    cmd = [
        ffmpeg,
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"anullsrc=r={sample_rate}:cl=stereo",
        "-t",
        f"{duration_s:.3f}",
        "-c:a",
        "libmp3lame",
        "-b:a",
        "128k",
        str(tmp_path),
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True)
        tmp_path.replace(output_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def _synthesize_scene(
    scene: SceneSpec,
    *,
    voice: str,
    rate: str,
    pitch: str,
    cache_dir: Path,
    job_dir: Path,
    max_retries: int,
    sample_rate: int,
    use_cache: bool,
    ffmpeg_bin: str | None = None,
) -> tuple[Path, list[dict[str, Any]], str, bool, bool]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    job_dir.mkdir(parents=True, exist_ok=True)

    cache_key = compute_tts_cache_key(scene.text, voice, rate, pitch)
    cached_mp3 = cache_dir / f"{cache_key}.mp3"
    cached_meta = cache_dir / f"{cache_key}.boundaries.json"
    scene_mp3 = job_dir / f"scene_{scene.id}.mp3"

    cache_hit = False
    is_fallback = False
    word_boundaries: list[dict[str, Any]] = []

    if use_cache and cached_mp3.exists() and cached_mp3.stat().st_size > 0:
        cache_hit = True
        if cached_meta.exists():
            try:
                loaded = json.loads(cached_meta.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    word_boundaries = list(loaded.get("word_boundaries", []))
                    is_fallback = bool(loaded.get("is_fallback", False))
            except json.JSONDecodeError:
                word_boundaries = []
        logger.info("TTS cache hit for scene '%s' (%s)", scene.id, cache_key[:8])
    else:
        last_error: Exception | None = None
        for attempt in range(1, max_retries + 1):
            try:
                logger.info(
                    "Synthesizing scene '%s' via edge-tts (attempt %d/%d)...",
                    scene.id,
                    attempt,
                    max_retries,
                )
                word_boundaries = asyncio.run(
                    _synthesize_edge_tts_async(
                        text=scene.text,
                        voice=voice,
                        rate=rate,
                        pitch=pitch,
                        mp3_path=cached_mp3,
                    )
                )
                is_fallback = False
                last_error = None
                break
            except Exception as exc:
                last_error = exc
                logger.warning(
                    "edge-tts failed for scene '%s' (attempt %d/%d): %s",
                    scene.id,
                    attempt,
                    max_retries,
                    exc,
                )
                if attempt < max_retries:
                    time.sleep(2 ** (attempt - 1))

        if last_error is not None:
            logger.warning(
                "All %d edge-tts attempts failed for scene '%s'; generating %.2fs silence fallback.",
                max_retries,
                scene.id,
                scene.est_duration_s,
            )
            _generate_silence_mp3(
                cached_mp3,
                scene.est_duration_s,
                sample_rate=sample_rate,
                ffmpeg_bin=ffmpeg_bin,
            )
            word_boundaries = []
            is_fallback = True

        # Persist boundary metadata atomically alongside cached audio.
        tmp_meta = cached_meta.with_suffix(".tmp.json")
        tmp_meta.write_text(
            json.dumps(
                {
                    "scene_id": scene.id,
                    "cache_key": cache_key,
                    "voice": voice,
                    "rate": rate,
                    "pitch": pitch,
                    "is_fallback": is_fallback,
                    "word_boundaries": word_boundaries,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        tmp_meta.replace(cached_meta)

    shutil.copy2(cached_mp3, scene_mp3)
    return scene_mp3, word_boundaries, cache_key, cache_hit, is_fallback


def _concatenate_with_fades(
    scene_paths_and_durations: list[tuple[Path, float]],
    output_path: Path,
    *,
    sample_rate: int = 48000,
    fade_in_ms: int = 30,
    fade_out_ms: int = 40,
    ffmpeg_bin: str | None = None,
    ffprobe_bin: str | None = None,
) -> float:
    """Concatenate per-scene audio into one uniform 48kHz stereo track with seam fades."""
    if not scene_paths_and_durations:
        raise ValueError("Cannot concatenate empty audio scene list.")

    ffmpeg = ffmpeg_bin or resolve_media_binary("ffmpeg") or "ffmpeg"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = output_path.with_suffix(".tmp.wav")

    cmd: list[str] = [ffmpeg, "-y"]
    filter_parts: list[str] = []
    concat_inputs: list[str] = []

    fade_in_s = max(0.0, fade_in_ms / 1000.0)
    fade_out_s = max(0.0, fade_out_ms / 1000.0)

    for idx, (audio_path, dur_s) in enumerate(scene_paths_and_durations):
        cmd.extend(["-i", str(audio_path.resolve())])
        safe_fade_in = min(fade_in_s, dur_s * 0.25)
        safe_fade_out = min(fade_out_s, dur_s * 0.25)
        fade_out_start = max(0.0, dur_s - safe_fade_out)

        chain = (
            f"[{idx}:a]aresample={sample_rate},"
            f"aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"afade=t=in:st=0:d={safe_fade_in:.4f},"
            f"afade=t=out:st={fade_out_start:.4f}:d={safe_fade_out:.4f}[a{idx}]"
        )
        filter_parts.append(chain)
        concat_inputs.append(f"[a{idx}]")

    n = len(scene_paths_and_durations)
    filter_parts.append(f"{''.join(concat_inputs)}concat=n={n}:v=0:a=1[aout]")
    filter_complex = ";".join(filter_parts)

    cmd.extend(
        [
            "-filter_complex",
            filter_complex,
            "-map",
            "[aout]",
            "-c:a",
            "pcm_s16le",
            "-ar",
            str(sample_rate),
            str(tmp_out),
        ]
    )

    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True)
        tmp_out.replace(output_path)
    finally:
        if tmp_out.exists():
            tmp_out.unlink(missing_ok=True)

    return probe_audio_duration(output_path, ffprobe_bin=ffprobe_bin)


def synthesize_script_audio(
    scenes: list[SceneSpec],
    *,
    tts_cfg: dict[str, Any],
    cache_dir: Path,
    job_dir: Path,
    sample_rate: int = 48000,
    use_cache: bool = True,
    ffmpeg_bin: str | None = None,
    ffprobe_bin: str | None = None,
) -> AudioTrack:
    """Generate/cache narration for every scene and produce one seam-faded track."""
    if not scenes:
        raise ValueError("Cannot synthesize audio for an empty scene list.")
    voice = str(tts_cfg.get("voice", "en-US-AndrewMultilingualNeural"))
    rate = str(tts_cfg.get("rate", "+5%"))
    pitch = str(tts_cfg.get("pitch", "+0Hz"))
    max_retries = int(tts_cfg.get("max_retries", 3))
    fade_in_ms = int(tts_cfg.get("seam_fade_in_ms", 30))
    fade_out_ms = int(tts_cfg.get("seam_fade_out_ms", 40))

    tts_cache_dir = cache_dir / "tts"
    audio_assets: list[AudioAsset] = []
    concat_items: list[tuple[Path, float]] = []
    cursor_s = 0.0

    for scene in scenes:
        scene_mp3, word_boundaries, cache_key, cache_hit, is_fallback = _synthesize_scene(
            scene,
            voice=voice,
            rate=rate,
            pitch=pitch,
            cache_dir=tts_cache_dir,
            job_dir=job_dir,
            max_retries=max_retries,
            sample_rate=sample_rate,
            use_cache=use_cache,
            ffmpeg_bin=ffmpeg_bin,
        )
        duration_s = probe_audio_duration(scene_mp3, ffprobe_bin=ffprobe_bin)
        if duration_s < 0.5:
            logger.warning(
                "Scene '%s' audio is very short (%.2fs); seam fades and headline timings will be clamped.",
                scene.id,
                duration_s,
            )
        start_s = cursor_s
        end_s = cursor_s + duration_s
        cursor_s = end_s

        audio_assets.append(
            AudioAsset(
                scene_id=scene.id,
                audio_path=scene_mp3,
                cache_key=cache_key,
                duration_s=duration_s,
                start_s=start_s,
                end_s=end_s,
                word_boundaries=word_boundaries,
                cache_hit=cache_hit,
                is_fallback=is_fallback,
            )
        )
        concat_items.append((scene_mp3, duration_s))

    concat_path = job_dir / "narration_concat.wav"
    total_duration_s = _concatenate_with_fades(
        concat_items,
        concat_path,
        sample_rate=sample_rate,
        fade_in_ms=fade_in_ms,
        fade_out_ms=fade_out_ms,
        ffmpeg_bin=ffmpeg_bin,
        ffprobe_bin=ffprobe_bin,
    )
    logger.info(
        "Audio track ready: %d scenes, total duration %.2fs (%s)",
        len(audio_assets),
        total_duration_s,
        concat_path,
    )
    return AudioTrack(
        scenes=audio_assets,
        concat_path=concat_path,
        total_duration_s=total_duration_s,
    )
