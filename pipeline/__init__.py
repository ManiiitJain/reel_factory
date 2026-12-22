"""reel_factory CPU-only, FFmpeg-native Instagram Reels pipeline."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

__all__ = [
    "script_parser",
    "tts_engine",
    "visual_fetcher",
    "caption_aligner",
    "renderer",
    "resolve_media_binary",
    "check_libass_support",
]

__version__ = "0.1.0"

_HOMEBREW_FFMPEG_FULL_DIR = Path("/opt/homebrew/opt/ffmpeg-full/bin")


def resolve_media_binary(tool: str, override: str = "") -> str | None:
    """Resolve ffmpeg or ffprobe path with optional config override and Homebrew ffmpeg-full auto-detection."""
    cleaned = (override or "").strip()
    if cleaned:
        override_path = Path(cleaned).expanduser()
        if override_path.exists():
            return str(override_path.resolve())
        return shutil.which(cleaned)

    # On macOS ARM64, Homebrew's keg-only ffmpeg-full includes libass whereas default ffmpeg may not.
    keg_candidate = _HOMEBREW_FFMPEG_FULL_DIR / tool
    if keg_candidate.exists() and keg_candidate.is_file():
        return str(keg_candidate)

    found = shutil.which(tool)
    if found:
        return found

    brew_default = Path("/opt/homebrew/bin") / tool
    if brew_default.exists() and brew_default.is_file():
        return str(brew_default)

    return None


def check_libass_support(ffmpeg_bin: str) -> bool:
    """Return True if the resolved ffmpeg binary includes the libass `ass` video filter."""
    try:
        result = subprocess.run(
            [ffmpeg_bin, "-hide_banner", "-filters"],
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return False
    return bool(re.search(r"\bass\s+V->V\b", result.stdout))
