"""Pure-FFmpeg single-pass composer, safe-zone contact-sheet QA, and metadata sidecar writer."""

from __future__ import annotations

import json
import logging
import math
import re
import subprocess
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pipeline import resolve_media_binary
from pipeline.caption_aligner import AlignedCaptions
from pipeline.script_parser import ReelScript, SceneSpec
from pipeline.tts_engine import AudioTrack
from pipeline.visual_fetcher import VisualAsset

logger = logging.getLogger(__name__)

STOPWORDS = {
    "a", "about", "above", "actually", "add", "after", "again", "against", "all", "also", "am",
    "an", "and", "any", "are", "around", "as", "at", "back", "bad", "be", "because", "been",
    "before", "being", "below", "best", "between", "big", "both", "but", "by", "can", "come",
    "completely", "could", "day", "days", "did", "do", "does", "doing", "down", "during", "each",
    "earth", "easily", "even", "ever", "every", "fact", "facts", "few", "find", "follow", "food",
    "for", "found", "friends", "from", "further", "get", "give", "go", "going", "good", "grow",
    "had", "has", "have", "having", "he", "her", "here", "hers", "him", "his", "how", "i", "if",
    "in", "inside", "into", "is", "it", "its", "just", "keep", "know", "later", "life", "like",
    "literally", "little", "long", "look", "low", "make", "many", "may", "might", "more", "most",
    "much", "my", "naturally", "need", "never", "new", "next", "no", "nor", "not", "now", "of",
    "off", "old", "on", "once", "one", "only", "or", "other", "our", "out", "over", "own",
    "people", "put", "real", "really", "right", "same", "save", "say", "see", "she", "should",
    "show", "simply", "since", "single", "small", "so", "some", "still", "stop", "stump", "such",
    "take", "tell", "than", "that", "the", "their", "them", "then", "there", "these", "they",
    "thing", "things", "think", "this", "those", "through", "time", "tiny", "to", "too", "true",
    "try", "two", "under", "until", "up", "use", "very", "want", "was", "way", "we", "well",
    "were", "what", "when", "where", "which", "while", "who", "whom", "why", "will", "with",
    "work", "world", "would", "year", "years", "you", "your",
}

ADVERB_FILLER_SUFFIX = ("ly",)


@dataclass(frozen=True)
class RenderResult:
    """Artifacts emitted by a completed render."""

    output_mp4: Path
    metadata_json: Path
    metadata_txt: Path
    contact_sheet_png: Path | None
    total_duration_s: float


def _escape_filter_value(value: str) -> str:
    """Escape characters that carry special syntax in FFmpeg filtergraph arguments."""
    return (
        value.replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("'", "\\'")
        .replace("[", "\\[")
        .replace("]", "\\]")
        .replace(",", "\\,")
        .replace(";", "\\;")
    )


def _build_ken_burns_filter(
    scene: SceneSpec,
    duration_s: float,
    *,
    width: int,
    height: int,
    fps: int,
    zoom_step: float,
    max_zoom: float,
    direction_override: int | None = None,
) -> str:
    """Jitter-free 2x upscaled FFmpeg zoompan expression with alternating motion directions."""
    safe_dur = max(0.2, float(duration_s))
    frames = max(1, int(math.ceil(safe_dur * fps)))
    pan_denom = max(1, frames - 1)
    up_w = width * 2
    up_h = height * 2
    if direction_override is not None:
        direction = direction_override % 4
    else:
        direction = (scene.index + int(scene.content_hash[:2], 16)) % 4

    if direction == 0:
        # Smooth zoom-in centered
        z_expr = f"min(1.0+{zoom_step:.5f}*on,{max_zoom:.3f})"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = "ih/2-(ih/zoom/2)"
    elif direction == 1:
        # Smooth zoom-out centered
        z_expr = f"max({max_zoom:.3f}-{zoom_step:.5f}*on,1.0)"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = "ih/2-(ih/zoom/2)"
    elif direction == 2:
        # Subtle pan left -> right at slight zoom
        z_expr = f"{min(max_zoom, 1.08):.3f}"
        x_expr = f"(iw-iw/zoom)*(on/{pan_denom})"
        y_expr = "ih/2-(ih/zoom/2)"
    else:
        # Subtle pan right -> left at slight zoom
        z_expr = f"{min(max_zoom, 1.08):.3f}"
        x_expr = f"(iw-iw/zoom)*(1-on/{pan_denom})"
        y_expr = "ih/2-(ih/zoom/2)"

    return (
        f"scale={up_w}:{up_h}:force_original_aspect_ratio=increase,"
        f"crop={up_w}:{up_h},"
        f"zoompan=z='{z_expr}':x='{x_expr}':y='{y_expr}':d={frames}:s={width}x{height}:fps={fps},"
        f"trim=duration={safe_dur:.4f},setpts=PTS-STARTPTS,setsar=1,format=yuv420p"
    )


def _run_ffmpeg_render(
    cmd: list[str],
    *,
    cwd: Path,
    tmp_out: Path,
    final_out: Path,
) -> None:
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True, cwd=str(cwd))
        tmp_out.replace(final_out)
    except subprocess.CalledProcessError as exc:
        stderr_tail = "\n".join((exc.stderr or "").splitlines()[-25:])
        raise RuntimeError(f"FFmpeg render failed (exit {exc.returncode}):\n{stderr_tail}") from exc
    finally:
        if tmp_out.exists():
            tmp_out.unlink(missing_ok=True)


def _extract_hashtags(script: ReelScript, evergreen: list[str], count: int = 15) -> list[str]:
    weighted_terms: Counter[str] = Counter()
    title_tokens = {
        tok for tok in re.findall(r"[a-zA-Z0-9]+", script.title.lower()) if len(tok) >= 3
    }

    def add_text(raw: str, weight: int, *, is_body: bool = False) -> None:
        for token in re.findall(r"[a-zA-Z0-9]+", raw.lower()):
            if len(token) < 4 or token in STOPWORDS or token.isdigit():
                continue
            if is_body and token not in title_tokens and token.endswith(ADVERB_FILLER_SUFFIX):
                continue
            # Slight bonus for specific/longer topic nouns over short generic words.
            specificity_bonus = 1 if len(token) >= 7 else 0
            weighted_terms[token] += weight + specificity_bonus

    tags: list[str] = []
    seen: set[str] = set()

    def push_tag(raw: str) -> None:
        clean = re.sub(r"[^a-zA-Z0-9]+", "", raw.lower())
        if len(clean) >= 4 and clean not in seen and clean not in STOPWORDS:
            seen.add(clean)
            tags.append(f"#{clean}")

    # 1. Compact title hashtag first (high topical signal).
    title_slug = re.sub(r"[^a-zA-Z0-9]+", "", script.title.lower())
    if 4 <= len(title_slug) <= 24:
        push_tag(title_slug)

    # 2. Punchy compound keyword hashtags from scenes (e.g., "3000 YEARS" -> #3000years).
    for scene in script.scenes:
        kw_clean = re.sub(r"[^a-zA-Z0-9]+", "", scene.keyword.lower())
        if kw_clean and kw_clean not in STOPWORDS and len(kw_clean) <= 22:
            push_tag(kw_clean)

    # 3. High-intent topic keywords scored from title, keywords, and body prose.
    add_text(script.title, 4)
    for scene in script.scenes:
        add_text(scene.keyword, 3)
        add_text(scene.text, 2 if scene.is_hook else 1, is_body=True)

    for term, _score in weighted_terms.most_common():
        if len(tags) >= count:
            break
        push_tag(term)

    # 4. Curated evergreen Reels tags to round out exactly `count` unique hashtags.
    for tag in evergreen:
        if len(tags) >= count:
            break
        push_tag(tag)

    return tags[:count]


def write_metadata_sidecars(
    script: ReelScript,
    audio_track: AudioTrack,
    visuals: list[VisualAsset],
    captions: AlignedCaptions,
    output_mp4: Path,
    *,
    render_cfg: dict[str, Any],
    metadata_cfg: dict[str, Any],
) -> tuple[Path, Path]:
    """Emit companion .metadata.json and .metadata.txt sidecars (zero LLM required)."""
    evergreen = list(
        metadata_cfg.get(
            "evergreen_hashtags",
            [
                "reels", "instagramreels", "didyouknow", "funfacts", "dailyfacts",
                "shorts", "mindblown", "knowledge", "viral", "learn",
            ],
        )
    )
    hashtags = _extract_hashtags(script, evergreen, count=15)
    cta_line = script.cta or script.scenes[-1].text
    hook_line = script.scenes[0].text
    description = f"{hook_line}\n\n{cta_line}\n\n{' '.join(hashtags)}"

    tts_hits = sum(1 for a in audio_track.scenes if a.cache_hit)
    vis_hits = sum(1 for v in visuals if v.cache_hit)
    tts_fallbacks = [a.scene_id for a in audio_track.scenes if a.is_fallback]
    vis_fallbacks = [v.scene_id for v in visuals if v.is_fallback]

    payload = {
        "title": script.title,
        "output_mp4": str(output_mp4),
        "hook": hook_line,
        "cta": cta_line,
        "description": description,
        "hashtags": hashtags,
        "technical": {
            "resolution": f"{int(render_cfg.get('width', 1080))}x{int(render_cfg.get('height', 1920))}",
            "fps": int(render_cfg.get("fps", 30)),
            "duration_s": round(audio_track.total_duration_s, 2),
            "loudnorm_target_lufs": float(render_cfg.get("loudnorm_i", -14.0)),
            "caption_engine": captions.engine_used,
            "scene_count": len(script.scenes),
            "cache_hits": {
                "tts": f"{tts_hits}/{len(audio_track.scenes)}",
                "visuals": f"{vis_hits}/{len(visuals)}",
            },
            "fallbacks": {
                "tts_silence": tts_fallbacks,
                "visual_fallback": vis_fallbacks,
            },
        },
        "warnings": script.warnings,
    }

    stem_path = output_mp4.with_suffix("")
    meta_json = stem_path.with_suffix(".metadata.json")
    meta_txt = stem_path.with_suffix(".metadata.txt")

    meta_json.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    meta_txt.write_text(
        f"TITLE: {script.title}\n"
        f"DURATION: {audio_track.total_duration_s:.2f}s | {payload['technical']['resolution']} @ {payload['technical']['fps']}fps\n"
        f"LOUDNESS TARGET: {payload['technical']['loudnorm_target_lufs']} LUFS\n"
        f"CAPTION ENGINE: {captions.engine_used}\n\n"
        f"--- CAPTION & HASHTAGS ---\n"
        f"{description}\n",
        encoding="utf-8",
    )
    return meta_json, meta_txt


def generate_contact_sheet(
    video_path: Path,
    output_png: Path,
    *,
    duration_s: float,
    captions_cfg: dict[str, Any],
    debug_safezone: bool = False,
    ffmpeg_bin: str | None = None,
) -> Path:
    """Create a 4x3 thumbnail contact-sheet PNG (with optional Instagram safe-zone box)."""
    ffmpeg = ffmpeg_bin or resolve_media_binary("ffmpeg") or "ffmpeg"
    output_png.parent.mkdir(parents=True, exist_ok=True)
    tmp_png = output_png.with_suffix(".tmp.png")
    fps_sample = max(0.1, 12.0 / max(1.0, duration_s))

    vf_parts = [f"fps={fps_sample:.4f}", "scale=270:480"]
    if debug_safezone:
        # Scale Instagram's true 1080x1920 safe zone (top 14%, bottom 35%) down by 4x for 270x480 tiles.
        x = int(captions_cfg.get("safe_margin_left_px", 90)) // 4
        right = int(captions_cfg.get("safe_margin_right_px", 140)) // 4
        top = 270 // 4
        bottom = 672 // 4
        w = 270 - x - right
        h = 480 - top - bottom
        vf_parts.append(f"drawbox=x={x}:y={top}:w={w}:h={h}:color=lime@0.9:t=2")

    vf_parts.append("tile=4x3")
    cmd = [
        ffmpeg,
        "-y",
        "-i",
        str(video_path.resolve()),
        "-vf",
        ",".join(vf_parts),
        "-frames:v",
        "1",
        str(tmp_png.resolve()),
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True)
        tmp_png.replace(output_png)
    finally:
        if tmp_png.exists():
            tmp_png.unlink(missing_ok=True)
    logger.info("Contact sheet written -> %s", output_png)
    return output_png


def render_reel(
    script: ReelScript,
    audio_track: AudioTrack,
    visuals: list[VisualAsset],
    captions: AlignedCaptions,
    output_mp4: Path,
    *,
    render_cfg: dict[str, Any],
    captions_cfg: dict[str, Any],
    metadata_cfg: dict[str, Any],
    job_dir: Path,
    contact_sheet: bool = False,
    debug_safezone: bool = False,
    ffmpeg_bin: str | None = None,
) -> RenderResult:
    """Single-pass FFmpeg filter_complex render with ASS burn-in, Ken Burns, and -14 LUFS polish."""
    if not script.scenes or not (len(script.scenes) == len(audio_track.scenes) == len(visuals)):
        raise ValueError("Scenes, audio assets, and visuals must be non-empty and equal in length.")

    ffmpeg = ffmpeg_bin or resolve_media_binary("ffmpeg") or "ffmpeg"
    output_mp4 = output_mp4.resolve()
    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = output_mp4.with_suffix(".tmp.mp4")

    width = int(render_cfg.get("width", 1080))
    height = int(render_cfg.get("height", 1920))
    fps = int(render_cfg.get("fps", 30))
    video_codec = str(render_cfg.get("video_codec", "libx264"))
    primary_preset = str(render_cfg.get("preset", "fast"))
    fallback_preset = str(render_cfg.get("fallback_preset", "veryfast"))
    crf = int(render_cfg.get("crf", 21))
    audio_bitrate = str(render_cfg.get("audio_bitrate", "192k"))
    audio_sample_rate = int(render_cfg.get("audio_sample_rate", 48000))
    loud_i = float(render_cfg.get("loudnorm_i", -14.0))
    loud_tp = float(render_cfg.get("loudnorm_tp", -1.5))
    loud_lra = float(render_cfg.get("loudnorm_lra", 11.0))

    default_zoom_step = float(render_cfg.get("ken_burns_zoom_step", 0.0008))
    hook_zoom_step = float(render_cfg.get("hook_zoom_step", 0.0014))
    default_max_zoom = float(render_cfg.get("default_max_zoom", 1.12))
    hook_max_zoom = float(render_cfg.get("hook_max_zoom", 1.16))

    input_args: list[str] = []
    filter_parts: list[str] = []
    v_labels: list[str] = []

    # Seed starting motion direction deterministically, then cycle so consecutive scenes never repeat.
    base_direction = int(script.scenes[0].content_hash[:2], 16) % 4

    for idx, (scene, asset, visual) in enumerate(zip(script.scenes, audio_track.scenes, visuals)):
        dur = max(0.2, asset.duration_s)
        if visual.kind == "video":
            # Loop shorter clips seamlessly (-stream_loop -1) and trim longer clips to exact TTS duration
            # at target fps with zero-based PTS so narration and visuals stay synced with no freeze frames.
            input_args.extend(["-stream_loop", "-1", "-i", str(visual.path.resolve())])
            eq_boost = ",eq=contrast=1.06:saturation=1.08" if scene.is_hook else ""
            chain = (
                f"[{idx}:v]setpts=PTS-STARTPTS,fps={fps},"
                f"trim=duration={dur:.4f},setpts=PTS-STARTPTS,"
                f"scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},setsar=1{eq_boost},format=yuv420p[v{idx}]"
            )
        else:
            input_args.extend(["-i", str(visual.path.resolve())])
            z_step = hook_zoom_step if scene.is_hook else default_zoom_step
            z_max = hook_max_zoom if scene.is_hook else default_max_zoom
            kb = _build_ken_burns_filter(
                scene,
                dur,
                width=width,
                height=height,
                fps=fps,
                zoom_step=z_step,
                max_zoom=z_max,
                direction_override=(base_direction + idx) % 4,
            )
            eq_boost = ",eq=contrast=1.06:saturation=1.08" if scene.is_hook else ""
            chain = f"[{idx}:v]{kb}{eq_boost}[v{idx}]"

        filter_parts.append(chain)
        v_labels.append(f"[v{idx}]")

    # Concatenated narration audio input index.
    audio_idx = len(visuals)
    input_args.extend(["-i", str(audio_track.concat_path.resolve())])

    n_scenes = len(visuals)
    # Run FFmpeg with cwd=job_dir and escaped relative ASS filename for cross-platform safety.
    rel_ass = _escape_filter_value(captions.ass_path.name)
    filter_parts.append(f"{''.join(v_labels)}concat=n={n_scenes}:v=1:a=0[vcat]")
    filter_parts.append(f"[vcat]ass={rel_ass}[vout]")
    filter_parts.append(
        f"[{audio_idx}:a]loudnorm=I={loud_i:.1f}:TP={loud_tp:.1f}:LRA={loud_lra:.1f}[aout]"
    )
    filter_complex = ";".join(filter_parts)

    def build_cmd(preset: str) -> list[str]:
        return [
            ffmpeg,
            "-y",
            *input_args,
            "-filter_complex",
            filter_complex,
            "-map",
            "[vout]",
            "-map",
            "[aout]",
            "-t",
            f"{audio_track.total_duration_s:.4f}",
            "-c:v",
            video_codec,
            "-preset",
            preset,
            "-crf",
            str(crf),
            "-pix_fmt",
            "yuv420p",
            "-r",
            str(fps),
            "-c:a",
            "aac",
            "-b:a",
            audio_bitrate,
            "-ar",
            str(audio_sample_rate),
            "-movflags",
            "+faststart",
            str(tmp_out),
        ]

    logger.info(
        "Rendering %s (%dx%d @ %dfps, %.2fs, loudnorm=%.1f LUFS)...",
        output_mp4.name,
        width,
        height,
        fps,
        audio_track.total_duration_s,
        loud_i,
    )
    try:
        _run_ffmpeg_render(build_cmd(primary_preset), cwd=job_dir, tmp_out=tmp_out, final_out=output_mp4)
    except RuntimeError as first_err:
        if primary_preset == fallback_preset:
            raise
        logger.warning("Primary preset '%s' failed; retrying with '%s'...", primary_preset, fallback_preset)
        try:
            _run_ffmpeg_render(
                build_cmd(fallback_preset),
                cwd=job_dir,
                tmp_out=tmp_out,
                final_out=output_mp4,
            )
        except RuntimeError as second_err:
            raise RuntimeError(f"{first_err}\nFallback retry also failed:\n{second_err}") from second_err

    meta_json, meta_txt = write_metadata_sidecars(
        script,
        audio_track,
        visuals,
        captions,
        output_mp4,
        render_cfg=render_cfg,
        metadata_cfg=metadata_cfg,
    )

    sheet_path: Path | None = None
    if contact_sheet:
        sheet_path = output_mp4.with_suffix(".contact.png")
        generate_contact_sheet(
            output_mp4,
            sheet_path,
            duration_s=audio_track.total_duration_s,
            captions_cfg=captions_cfg,
            debug_safezone=debug_safezone,
            ffmpeg_bin=ffmpeg,
        )

    logger.info("Render complete -> %s (metadata: %s, %s)", output_mp4, meta_json.name, meta_txt.name)
    return RenderResult(
        output_mp4=output_mp4,
        metadata_json=meta_json,
        metadata_txt=meta_txt,
        contact_sheet_png=sheet_path,
        total_duration_s=audio_track.total_duration_s,
    )
