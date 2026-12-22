#!/usr/bin/env python3
"""CLI entry point for reel_factory — CPU-only, FFmpeg-native Instagram Reels generator."""

from __future__ import annotations

import argparse
import logging
import os
import platform
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml

from pipeline import check_libass_support, resolve_media_binary
from pipeline.caption_aligner import align_and_build_captions
from pipeline.renderer import render_reel
from pipeline.script_parser import ReelScript, ScriptValidationError, parse_script
from pipeline.tts_engine import compute_tts_cache_key, synthesize_script_audio
from pipeline.visual_fetcher import _compute_search_cache_key, fetch_all_visuals

logger = logging.getLogger("reel_factory")

SCRIPT_EXTS = {".json", ".yaml", ".yml"}


def _configure_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="[%(levelname)s] %(message)s",
    )


def _ffmpeg_install_hint() -> str:
    os_name = platform.system().lower()
    if "darwin" in os_name:
        return (
            "macOS (Homebrew, with libass): brew install ffmpeg-full\n"
            "  (Default 'brew install ffmpeg' 9.x omits libass; ffmpeg-full installs keg-only at "
            "/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg, which reel_factory auto-detects.)"
        )
    if "windows" in os_name:
        return "Windows (winget): winget install Gyan.FFmpeg  (full build includes libass)"
    return "Linux (Debian/Ubuntu): sudo apt update && sudo apt install ffmpeg  (requires libass)"


def resolve_configured_binaries(cfg: dict[str, Any]) -> tuple[str | None, str | None]:
    paths_cfg = cfg.get("paths", {})
    ffmpeg_bin = resolve_media_binary("ffmpeg", str(paths_cfg.get("ffmpeg_path", "") or ""))
    ffprobe_bin = resolve_media_binary("ffprobe", str(paths_cfg.get("ffprobe_path", "") or ""))
    return ffmpeg_bin, ffprobe_bin


def check_system_binaries(cfg: dict[str, Any]) -> tuple[str, str]:
    """Verify ffmpeg (with libass `ass` filter) and ffprobe are available."""
    ffmpeg_bin, ffprobe_bin = resolve_configured_binaries(cfg)
    missing: list[str] = []
    if not ffmpeg_bin:
        missing.append("ffmpeg")
    if not ffprobe_bin:
        missing.append("ffprobe")
    if missing:
        raise SystemExit(
            f"Missing required system binary/binaries: {', '.join(missing)}.\n"
            f"Please install FFmpeg (with libass) or set paths.ffmpeg_path / paths.ffprobe_path in config.yaml.\n"
            f"  {_ffmpeg_install_hint()}"
        )

    assert ffmpeg_bin is not None and ffprobe_bin is not None
    if not check_libass_support(ffmpeg_bin):
        raise SystemExit(
            f"FFmpeg binary found at '{ffmpeg_bin}', but it was built WITHOUT libass (`ass` subtitle filter).\n"
            f"Install a libass-enabled FFmpeg build or set paths.ffmpeg_path in config.yaml:\n"
            f"  {_ffmpeg_install_hint()}"
        )

    logger.info("Using ffmpeg: %s (libass=OK)", ffmpeg_bin)
    logger.info("Using ffprobe: %s", ffprobe_bin)
    return ffmpeg_bin, ffprobe_bin


def load_config(config_path: Path) -> dict[str, Any]:
    """Load YAML config, falling back to config.example.yaml if default config.yaml is absent."""
    resolved = config_path
    if not resolved.exists():
        example_path = config_path.parent / "config.example.yaml"
        if config_path.name == "config.yaml" and example_path.exists():
            logger.info("config.yaml not found; using %s defaults.", example_path.name)
            resolved = example_path
        else:
            raise SystemExit(f"Config file not found: {config_path}")

    raw = yaml.safe_load(resolved.read_text(encoding="utf-8"))
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise SystemExit(f"Config file must be a YAML mapping: {resolved}")
    return raw


def _print_dry_run_plan(
    script: ReelScript,
    output_path: Path,
    cfg: dict[str, Any],
    *,
    use_cache: bool,
) -> None:
    paths_cfg = cfg.get("paths", {})
    tts_cfg = cfg.get("tts", {})
    vis_cfg = cfg.get("visuals", {})
    cap_cfg = cfg.get("captions", {})
    ren_cfg = cfg.get("render", {})

    cache_dir = Path(str(paths_cfg.get("cache_dir", "cache")))
    voice = str(tts_cfg.get("voice", "en-US-AndrewMultilingualNeural"))
    rate = str(tts_cfg.get("rate", "+5%"))
    pitch = str(tts_cfg.get("pitch", "+0Hz"))
    orientation = str(vis_cfg.get("orientation", "portrait"))
    has_pexels = bool(os.environ.get("PEXELS_API_KEY", "").strip() or vis_cfg.get("pexels_api_key", ""))
    model_chain = " -> ".join(cap_cfg.get("model_chain", ["small", "base", "tiny"]))
    ffmpeg_bin, _ffprobe_bin = resolve_configured_binaries(cfg)
    libass_status = "OK" if (ffmpeg_bin and check_libass_support(ffmpeg_bin)) else "MISSING"

    print("=" * 78)
    print(f"DRY RUN — {script.title}")
    print("=" * 78)
    print(f"Source script : {script.source_path}")
    print(f"Planned output: {output_path}")
    print(f"Scenes        : {len(script.scenes)} | Total words: {script.total_words} | Est. duration: {script.est_total_duration_s:.1f}s")
    print(f"Voice         : {voice} (rate={rate}, pitch={pitch})")
    print(f"FFmpeg binary : {ffmpeg_bin or 'NOT FOUND'} (libass={libass_status})")
    print(
        f"Visual source : {'Pexels API (portrait preference) + fallbacks' if has_pexels else 'Local B-roll / Gradient fallback (no PEXELS_API_KEY set)'}"
    )
    print(
        f"Captions      : faster-whisper ({model_chain}) CPU int8 | safe zone L={cap_cfg.get('safe_margin_left_px', 90)} "
        f"R={cap_cfg.get('safe_margin_right_px', 140)} T={cap_cfg.get('safe_margin_top_px', 290)} B={cap_cfg.get('safe_margin_bottom_px', 672)}"
    )
    print(
        f"Render target : {ren_cfg.get('width', 1080)}x{ren_cfg.get('height', 1920)} @ {ren_cfg.get('fps', 30)}fps | "
        f"loudnorm {ren_cfg.get('loudnorm_i', -14.0)} LUFS | FFmpeg NOT invoked"
    )
    print("-" * 78)
    print(f"{'#':<3} {'Scene ID':<16} {'Words':<6} {'Est(s)':<7} {'TTS':<6} {'Search':<7} {'Keyword':<18} {'Hash'}")
    print("-" * 78)

    for scene in script.scenes:
        tts_key = compute_tts_cache_key(scene.text, voice, rate, pitch)
        tts_cached = use_cache and (cache_dir / "tts" / f"{tts_key}.mp3").exists()
        vid_key = _compute_search_cache_key(scene.visual_query, orientation, "video")
        img_key = _compute_search_cache_key(scene.visual_query, orientation, "photo")
        vis_cached = use_cache and has_pexels and (
            (cache_dir / "pexels" / f"video_{vid_key}.json").exists()
            or (cache_dir / "pexels" / f"photo_{img_key}.json").exists()
        )
        kw_display = scene.keyword if len(scene.keyword) <= 17 else scene.keyword[:14] + "..."
        print(
            f"{scene.index + 1:<3} {scene.id:<16} {scene.word_count:<6} {scene.est_duration_s:<7.1f} "
            f"{'HIT' if tts_cached else 'MISS':<6} {'HIT' if vis_cached else 'MISS':<7} "
            f"{kw_display:<18} {scene.content_hash[:8]}"
        )

    print("-" * 78)
    if script.warnings:
        print("WARNINGS:")
        for w in script.warnings:
            print(f"  ! {w}")
    else:
        print("Validation: PASS (no warnings)")
    print("=" * 78)


def _process_single_script(
    script_path: Path,
    output_path: Path,
    cfg: dict[str, Any],
    *,
    dry_run: bool,
    contact_sheet: bool,
    debug_safezone: bool,
    use_cache: bool,
    keep_temp: bool,
    ffmpeg_bin: str | None = None,
    ffprobe_bin: str | None = None,
) -> None:
    paths_cfg = cfg.get("paths", {})
    val_cfg = cfg.get("validation", {})
    tts_cfg = cfg.get("tts", {})
    vis_cfg = cfg.get("visuals", {})
    cap_cfg = cfg.get("captions", {})
    ren_cfg = cfg.get("render", {})
    meta_cfg = cfg.get("metadata", {})

    script = parse_script(
        script_path,
        hook_max_words=int(val_cfg.get("hook_max_words", 12)),
        retention_warn_seconds=float(val_cfg.get("retention_warn_seconds", 90.0)),
        max_duration_seconds=float(val_cfg.get("max_duration_seconds", 180.0)),
        words_per_second=float(val_cfg.get("words_per_second_estimate", 2.6)),
    )

    if dry_run:
        _print_dry_run_plan(script, output_path, cfg, use_cache=use_cache)
        return

    for warning in script.warnings:
        logger.warning("%s", warning)

    cache_dir = Path(str(paths_cfg.get("cache_dir", "cache"))).resolve()
    local_broll_dir = Path(str(paths_cfg.get("local_broll_dir", "assets/broll"))).resolve()
    width = int(ren_cfg.get("width", 1080))
    height = int(ren_cfg.get("height", 1920))
    sample_rate = int(ren_cfg.get("audio_sample_rate", 48000))

    temp_ctx = tempfile.TemporaryDirectory(prefix="reel_factory_")
    job_dir = Path(temp_ctx.name)
    try:
        audio_track = synthesize_script_audio(
            script.scenes,
            tts_cfg=tts_cfg,
            cache_dir=cache_dir,
            job_dir=job_dir,
            sample_rate=sample_rate,
            use_cache=use_cache,
            ffmpeg_bin=ffmpeg_bin,
            ffprobe_bin=ffprobe_bin,
        )
        visuals = fetch_all_visuals(
            script.scenes,
            visuals_cfg=vis_cfg,
            cache_dir=cache_dir,
            local_broll_dir=local_broll_dir,
            width=width,
            height=height,
            use_cache=use_cache,
            ffmpeg_bin=ffmpeg_bin,
        )
        captions = align_and_build_captions(
            script.scenes,
            audio_track,
            captions_cfg=cap_cfg,
            cache_dir=cache_dir,
            job_dir=job_dir,
            width=width,
            height=height,
            use_cache=use_cache,
            ffmpeg_bin=ffmpeg_bin,
        )
        result = render_reel(
            script,
            audio_track,
            visuals,
            captions,
            output_path,
            render_cfg=ren_cfg,
            captions_cfg=cap_cfg,
            metadata_cfg=meta_cfg,
            job_dir=job_dir,
            contact_sheet=contact_sheet,
            debug_safezone=debug_safezone,
            ffmpeg_bin=ffmpeg_bin,
        )
        print(f"Done: {result.output_mp4} ({result.total_duration_s:.2f}s)")
        print(f"  Metadata: {result.metadata_json}")
        print(f"  Copy    : {result.metadata_txt}")
        if result.contact_sheet_png is not None:
            print(f"  QA Grid : {result.contact_sheet_png}")
    finally:
        if keep_temp:
            logger.info("Keeping temp job directory at: %s", job_dir)
        else:
            temp_ctx.cleanup()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="reel_factory",
        description="CPU-only, zero-MoviePy, FFmpeg-native faceless Instagram Reels generator.",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--script",
        type=Path,
        help="Path to a single JSON/YAML Reel script file.",
    )
    mode.add_argument(
        "--batch",
        type=Path,
        help="Directory containing multiple JSON/YAML Reel scripts to render.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Output MP4 path (single mode) or output directory (batch mode).",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("config.yaml"),
        help="Path to YAML configuration file (default: config.yaml).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate script, estimate duration, show cache plan without calling FFmpeg.",
    )
    parser.add_argument(
        "--contact-sheet",
        action="store_true",
        help="Generate a 4x3 PNG contact sheet for quick visual safe-zone QA.",
    )
    parser.add_argument(
        "--debug-safezone",
        action="store_true",
        help="Draw Instagram safe-zone box outlines on the contact sheet.",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Bypass TTS, Pexels search, visual, and Whisper transcript caches.",
    )
    parser.add_argument(
        "--keep-temp",
        action="store_true",
        help="Preserve intermediate job directory for debugging.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    _configure_logging(verbose=args.verbose)

    cfg = load_config(args.config)
    default_out_dir = Path(str(cfg.get("paths", {}).get("output_dir", "output")))

    ffmpeg_bin: str | None = None
    ffprobe_bin: str | None = None
    if not args.dry_run:
        ffmpeg_bin, ffprobe_bin = check_system_binaries(cfg)

    use_cache = not args.no_cache

    if args.script is not None:
        out_mp4 = args.output or (default_out_dir / f"{args.script.stem}.mp4")
        try:
            _process_single_script(
                args.script,
                out_mp4,
                cfg,
                dry_run=args.dry_run,
                contact_sheet=args.contact_sheet,
                debug_safezone=args.debug_safezone,
                use_cache=use_cache,
                keep_temp=args.keep_temp,
                ffmpeg_bin=ffmpeg_bin,
                ffprobe_bin=ffprobe_bin,
            )
            return 0
        except ScriptValidationError as exc:
            logger.error("Script validation failed: %s", exc)
            return 2

    # Batch mode.
    batch_dir: Path = args.batch
    if not batch_dir.exists() or not batch_dir.is_dir():
        logger.error("Batch directory not found: %s", batch_dir)
        return 2

    scripts = sorted(p for p in batch_dir.iterdir() if p.is_file() and p.suffix.lower() in SCRIPT_EXTS)
    if not scripts:
        logger.error("No JSON/YAML scripts found in %s", batch_dir)
        return 2

    batch_out_dir = args.output or default_out_dir
    failures: list[tuple[Path, str]] = []

    for script_file in scripts:
        target_mp4 = batch_out_dir / f"{script_file.stem}.mp4"
        logger.info("Batch item: %s -> %s", script_file.name, target_mp4)
        try:
            _process_single_script(
                script_file,
                target_mp4,
                cfg,
                dry_run=args.dry_run,
                contact_sheet=args.contact_sheet,
                debug_safezone=args.debug_safezone,
                use_cache=use_cache,
                keep_temp=args.keep_temp,
                ffmpeg_bin=ffmpeg_bin,
                ffprobe_bin=ffprobe_bin,
            )
        except Exception as exc:
            logger.error("Failed on %s: %s", script_file.name, exc)
            failures.append((script_file, str(exc)))

    if failures:
        logger.error("Batch finished with %d/%d failure(s).", len(failures), len(scripts))
        for path, err in failures:
            logger.error("  - %s: %s", path.name, err)
        return 1

    logger.info("Batch finished successfully (%d/%d scripts).", len(scripts), len(scripts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
