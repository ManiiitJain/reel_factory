"""Visual asset fetcher (Pexels API + local pool + deterministic FFmpeg gradient fallback)."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

from pipeline import resolve_media_binary
from pipeline.script_parser import SceneSpec

logger = logging.getLogger(__name__)

PEXELS_VIDEO_SEARCH_URL = "https://api.pexels.com/videos/search"
PEXELS_PHOTO_SEARCH_URL = "https://api.pexels.com/v1/search"
PEXELS_SIGNUP_URL = "https://www.pexels.com/api/"

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}

# Curated high-contrast dark palettes (top-left hex, bottom-right hex) for Reels typography.
GRADIENT_PALETTES: list[tuple[str, str]] = [
    ("#0F2027", "#2C5364"),
    ("#1A1A2E", "#16213E"),
    ("#23074D", "#CC5333"),
    ("#141E30", "#243B55"),
    ("#1D2B64", "#4B2C5E"),
    ("#0B486B", "#3B8686"),
    ("#2B1055", "#7597DE"),
    ("#1F1C2C", "#4E4376"),
]


@dataclass(frozen=True)
class VisualAsset:
    """Resolved visual asset for a single scene."""

    scene_id: str
    path: Path
    kind: str  # "video" | "image" | "gradient"
    source_id: str
    cache_hit: bool
    is_fallback: bool


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    cleaned = hex_color.strip().lstrip("#")
    if len(cleaned) != 6:
        raise ValueError(f"Invalid hex color: {hex_color}")
    return int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16)


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", text.lower()).strip("_")
    return slug[:40] or "scene"


def _compute_search_cache_key(query: str, orientation: str, media_type: str) -> str:
    payload = f"{query.lower().strip()}|{orientation}|{media_type}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _resolve_pexels_key(visuals_cfg: dict[str, Any]) -> str:
    env_key = os.environ.get("PEXELS_API_KEY", "").strip()
    if env_key:
        return env_key
    cfg_key = str(visuals_cfg.get("pexels_api_key", "") or "").strip()
    return cfg_key


def resolve_local_scene_clip(
    scene: SceneSpec,
    *,
    local_clips_dir: Path | None = None,
    script_dir: Path | None = None,
) -> Path | None:
    """Resolve an explicit scene.video_path or assets/clips/{scene.id}.mp4 (.mov) if it exists."""
    if scene.video_path:
        raw_path = Path(scene.video_path).expanduser()
        candidates = [raw_path]
        if not raw_path.is_absolute() and script_dir is not None:
            candidates.append(script_dir / raw_path)
        for candidate in candidates:
            if candidate.exists() and candidate.is_file():
                return candidate.resolve()
        logger.warning(
            "Scene '%s' video_path not found on disk ('%s'); checking assets/clips/ and fallbacks.",
            scene.id,
            scene.video_path,
        )

    clips_dir = local_clips_dir or Path("assets/clips")
    for ext in (".mp4", ".mov"):
        convention_path = clips_dir / f"{scene.id}{ext}"
        if convention_path.exists() and convention_path.is_file():
            return convention_path.resolve()

    return None


def _pick_local_broll(scene: SceneSpec, local_broll_dir: Path) -> VisualAsset | None:
    if not local_broll_dir.exists() or not local_broll_dir.is_dir():
        return None
    candidates = sorted(
        p
        for p in local_broll_dir.iterdir()
        if p.is_file() and p.suffix.lower() in (VIDEO_EXTS | IMAGE_EXTS)
    )
    if not candidates:
        return None

    idx = int(scene.content_hash[:8], 16) % len(candidates)
    chosen = candidates[idx]
    kind = "video" if chosen.suffix.lower() in VIDEO_EXTS else "image"
    return VisualAsset(
        scene_id=scene.id,
        path=chosen.resolve(),
        kind=kind,
        source_id=f"local:{chosen.name}",
        cache_hit=True,
        is_fallback=True,
    )


def generate_gradient_background(
    scene: SceneSpec,
    output_path: Path,
    *,
    width: int = 1080,
    height: int = 1920,
    ffmpeg_bin: str | None = None,
) -> Path:
    """Generate a deterministic 1080x1920 diagonal gradient PNG with subtle vignette via FFmpeg."""
    if width <= 0 or height <= 0 or width % 2 != 0 or height % 2 != 0:
        raise ValueError(f"Gradient dimensions must be positive even integers, got {width}x{height}.")
    ffmpeg = ffmpeg_bin or resolve_media_binary("ffmpeg") or "ffmpeg"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.exists() and output_path.stat().st_size > 0:
        return output_path

    palette_idx = int(scene.content_hash[:4], 16) % len(GRADIENT_PALETTES)
    color_a, color_b = GRADIENT_PALETTES[palette_idx]
    r1, g1, b1 = _hex_to_rgb(color_a)
    r2, g2, b2 = _hex_to_rgb(color_b)

    # Diagonal gradient + soft radial vignette for clean contrast behind bold text.
    t_expr = "(0.65*Y/H+0.35*X/W)"
    vig_expr = "(1-0.28*((X-W/2)*(X-W/2)/((W/2)*(W/2))+(Y-H/2)*(Y-H/2)/((H/2)*(H/2)))/2)"
    r_expr = f"clip(({r1}+({r2}-{r1})*{t_expr})*{vig_expr},0,255)"
    g_expr = f"clip(({g1}+({g2}-{g1})*{t_expr})*{vig_expr},0,255)"
    b_expr = f"clip(({b1}+({b2}-{b1})*{t_expr})*{vig_expr},0,255)"

    vf = f"format=rgb24,geq=r='{r_expr}':g='{g_expr}':b='{b_expr}'"
    tmp_path = output_path.with_suffix(".tmp.png")

    cmd = [
        ffmpeg,
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"color=c=black:s={width}x{height}:d=1",
        "-vf",
        vf,
        "-frames:v",
        "1",
        str(tmp_path),
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True)
        tmp_path.replace(output_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)

    return output_path


def _pexels_request_json(
    url: str,
    *,
    api_key: str,
    params: dict[str, Any],
    timeout_s: int,
    max_retries: int = 2,
) -> dict[str, Any] | None:
    headers = {"Authorization": api_key, "User-Agent": "reel_factory/0.1"}

    for attempt in range(max_retries + 1):
        try:
            response = requests.get(url, headers=headers, params=params, timeout=timeout_s)
        except requests.RequestException as exc:
            logger.warning("Pexels request failed (attempt %d): %s", attempt + 1, exc)
            if attempt < max_retries:
                time.sleep(2 ** attempt)
                continue
            return None

        if response.status_code == 429:
            retry_after_raw = response.headers.get("Retry-After", "")
            try:
                wait_s = min(15.0, max(1.0, float(retry_after_raw)))
            except ValueError:
                wait_s = float(2 ** (attempt + 1))
            logger.warning("Pexels HTTP 429 rate-limited; backing off %.1fs.", wait_s)
            if attempt < max_retries:
                time.sleep(wait_s)
                continue
            return None

        if response.status_code >= 500 and attempt < max_retries:
            time.sleep(2 ** attempt)
            continue

        if response.status_code != 200:
            logger.warning("Pexels HTTP %d for %s", response.status_code, url)
            return None

        content_type = response.headers.get("Content-Type", "").lower()
        if "json" not in content_type:
            logger.warning("Pexels returned non-JSON response (%s); skipping.", content_type)
            return None

        try:
            data = response.json()
            return data if isinstance(data, dict) else None
        except json.JSONDecodeError:
            logger.warning("Failed to decode Pexels JSON response.")
            return None

    return None


def _search_pexels_cached(
    query: str,
    *,
    api_key: str,
    orientation: str,
    media_type: str,
    cache_dir: Path,
    timeout_s: int,
    ttl_hours: float,
    use_cache: bool,
) -> dict[str, Any] | None:
    search_dir = cache_dir / "pexels"
    search_dir.mkdir(parents=True, exist_ok=True)
    key = _compute_search_cache_key(query, orientation, media_type)
    cache_file = search_dir / f"{media_type}_{key}.json"

    if use_cache and cache_file.exists():
        age_hours = (time.time() - cache_file.stat().st_mtime) / 3600.0
        if age_hours <= ttl_hours:
            try:
                cached = json.loads(cache_file.read_text(encoding="utf-8"))
                if isinstance(cached, dict):
                    return cached
            except json.JSONDecodeError:
                pass

    url = PEXELS_VIDEO_SEARCH_URL if media_type == "video" else PEXELS_PHOTO_SEARCH_URL
    params: dict[str, Any] = {
        "query": query,
        "orientation": orientation,
        "per_page": 8,
    }
    if media_type == "video":
        params["size"] = "medium"

    data = _pexels_request_json(url, api_key=api_key, params=params, timeout_s=timeout_s)
    if data is not None:
        tmp_file = cache_file.with_suffix(".tmp.json")
        tmp_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp_file.replace(cache_file)
    return data


def _select_best_video(data: dict[str, Any]) -> tuple[str, str] | None:
    videos = data.get("videos")
    if not isinstance(videos, list) or not videos:
        return None

    best_score = -1.0
    best_pair: tuple[str, str] | None = None

    for item in videos:
        if not isinstance(item, dict):
            continue
        vid_id = str(item.get("id", "")).strip()
        files = item.get("video_files")
        if not vid_id or not isinstance(files, list):
            continue

        for f in files:
            if not isinstance(f, dict):
                continue
            link = str(f.get("link", "")).strip()
            file_type = str(f.get("file_type", "")).lower()
            w = int(f.get("width") or 0)
            h = int(f.get("height") or 0)
            if not link or "mp4" not in file_type or w <= 0 or h <= 0:
                continue

            # Strongly prefer portrait/vertical (h >= w) near 1080x1920 without huge 4K downloads.
            is_portrait = h >= w
            portrait_bonus = 1000.0 if is_portrait else 0.0
            aspect = h / max(1.0, float(w))
            aspect_penalty = abs(aspect - (16.0 / 9.0)) * 120.0
            res_penalty = abs(min(h, 1920) - 1280) * 0.1
            oversize_penalty = 300.0 if h > 2200 else 0.0
            score = portrait_bonus - aspect_penalty - res_penalty - oversize_penalty

            if score > best_score:
                best_score = score
                best_pair = (vid_id, link)

    return best_pair


def _select_best_photo(data: dict[str, Any]) -> tuple[str, str] | None:
    photos = data.get("photos")
    if not isinstance(photos, list) or not photos:
        return None

    for item in photos:
        if not isinstance(item, dict):
            continue
        photo_id = str(item.get("id", "")).strip()
        src = item.get("src")
        if not photo_id or not isinstance(src, dict):
            continue
        link = str(src.get("large2x") or src.get("portrait") or src.get("large") or "").strip()
        if link:
            return photo_id, link
    return None


def _download_asset(url: str, target_path: Path, timeout_s: int) -> bool:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    part_path = target_path.with_suffix(target_path.suffix + ".part")
    try:
        with requests.get(url, stream=True, timeout=timeout_s) as resp:
            if resp.status_code != 200:
                logger.warning("Download failed with HTTP %d: %s", resp.status_code, url)
                return False
            with part_path.open("wb") as handle:
                for chunk in resp.iter_content(chunk_size=65536):
                    if chunk:
                        handle.write(chunk)
        if not part_path.exists() or part_path.stat().st_size == 0:
            return False
        part_path.replace(target_path)
        return True
    except requests.RequestException as exc:
        logger.warning("Download failed for %s: %s", url, exc)
        return False
    finally:
        if part_path.exists():
            part_path.unlink(missing_ok=True)


def fetch_scene_visual(
    scene: SceneSpec,
    *,
    visuals_cfg: dict[str, Any],
    cache_dir: Path,
    local_broll_dir: Path,
    local_clips_dir: Path | None = None,
    script_dir: Path | None = None,
    width: int = 1080,
    height: int = 1920,
    use_cache: bool = True,
    ffmpeg_bin: str | None = None,
) -> VisualAsset:
    """Resolve a visual asset: local animated clip -> Pexels -> local B-roll -> gradient fallback."""
    # Highest priority: externally generated local animated clip (scene.video_path or assets/clips/{id}.mp4).
    local_clip = resolve_local_scene_clip(
        scene,
        local_clips_dir=local_clips_dir,
        script_dir=script_dir,
    )
    if local_clip is not None:
        logger.info("Using local animated clip for scene '%s': %s", scene.id, local_clip)
        return VisualAsset(
            scene_id=scene.id,
            path=local_clip,
            kind="video",
            source_id=f"local_clip:{local_clip.name}",
            cache_hit=True,
            is_fallback=False,
        )

    api_key = _resolve_pexels_key(visuals_cfg)
    orientation = str(visuals_cfg.get("orientation", "portrait"))
    timeout_s = int(visuals_cfg.get("request_timeout_s", 10))
    ttl_hours = float(visuals_cfg.get("search_cache_ttl_hours", 24))
    prefer_video = bool(visuals_cfg.get("prefer_video", True))

    clips_dir = cache_dir / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    kw_slug = _slugify(scene.keyword)

    if api_key:
        query_attempts = [scene.visual_query]
        if scene.keyword.strip().lower() != scene.visual_query.strip().lower():
            query_attempts.append(scene.keyword.strip())

        media_order = ("video", "photo") if prefer_video else ("photo", "video")
        for query in query_attempts:
            for media_type in media_order:
                data = _search_pexels_cached(
                    query,
                    api_key=api_key,
                    orientation=orientation,
                    media_type=media_type,
                    cache_dir=cache_dir,
                    timeout_s=timeout_s,
                    ttl_hours=ttl_hours,
                    use_cache=use_cache,
                )
                if data is None:
                    continue

                if media_type == "video":
                    selected = _select_best_video(data)
                    ext = ".mp4"
                    kind = "video"
                else:
                    selected = _select_best_photo(data)
                    ext = ".jpg"
                    kind = "image"

                if selected is None:
                    continue

                media_id, download_url = selected
                target = clips_dir / f"pexels_{kw_slug}_{media_id}{ext}"
                if use_cache and target.exists() and target.stat().st_size > 0:
                    logger.info("Visual cache hit for scene '%s' (%s)", scene.id, target.name)
                    return VisualAsset(
                        scene_id=scene.id,
                        path=target.resolve(),
                        kind=kind,
                        source_id=f"pexels:{media_id}",
                        cache_hit=True,
                        is_fallback=False,
                    )

                logger.info("Downloading Pexels %s %s for scene '%s'...", kind, media_id, scene.id)
                if _download_asset(download_url, target, timeout_s=max(timeout_s, 20)):
                    return VisualAsset(
                        scene_id=scene.id,
                        path=target.resolve(),
                        kind=kind,
                        source_id=f"pexels:{media_id}",
                        cache_hit=False,
                        is_fallback=False,
                    )

    # Local B-roll fallback.
    local_asset = _pick_local_broll(scene, local_broll_dir)
    if local_asset is not None:
        logger.info("Using local B-roll fallback for scene '%s': %s", scene.id, local_asset.path.name)
        return local_asset

    # Deterministic gradient card fallback.
    grad_path = clips_dir / f"gradient_{scene.id}_{scene.content_hash[:12]}.png"
    existed = grad_path.exists() and grad_path.stat().st_size > 0
    generate_gradient_background(
        scene,
        grad_path,
        width=width,
        height=height,
        ffmpeg_bin=ffmpeg_bin,
    )
    logger.info("Using deterministic gradient background for scene '%s'.", scene.id)
    return VisualAsset(
        scene_id=scene.id,
        path=grad_path.resolve(),
        kind="gradient",
        source_id=f"gradient:{scene.content_hash[:8]}",
        cache_hit=existed,
        is_fallback=True,
    )


def _log_visual_summary(visuals: list[VisualAsset]) -> None:
    local_clips = [v for v in visuals if v.source_id.startswith("local_clip:")]
    pexels_assets = [v for v in visuals if v.source_id.startswith("pexels:")]
    local_broll = [v for v in visuals if v.source_id.startswith("local:")]
    gradients = [v for v in visuals if v.source_id.startswith("gradient:")]

    print("-" * 64)
    print(
        f"Visual Sources Summary ({len(visuals)} scenes): "
        f"{len(local_clips)} local animated clip(s), "
        f"{len(pexels_assets)} Pexels, "
        f"{len(local_broll)} local B-roll, "
        f"{len(gradients)} gradient(s)"
    )
    for asset in visuals:
        if asset.source_id.startswith("local_clip:"):
            label = "LOCAL CLIP"
        elif asset.source_id.startswith("pexels:"):
            label = "PEXELS    "
        elif asset.source_id.startswith("local:"):
            label = "LOCAL BROL"
        else:
            label = "GRADIENT  "
        print(f"  - [{asset.scene_id}] {label} -> {asset.path.name}")
    print("-" * 64)


def fetch_all_visuals(
    scenes: list[SceneSpec],
    *,
    visuals_cfg: dict[str, Any],
    cache_dir: Path,
    local_broll_dir: Path,
    local_clips_dir: Path | None = None,
    script_dir: Path | None = None,
    width: int = 1080,
    height: int = 1920,
    use_cache: bool = True,
    ffmpeg_bin: str | None = None,
) -> list[VisualAsset]:
    """Fetch visuals for all scenes, prioritizing local animated clips and logging a summary."""
    api_key = _resolve_pexels_key(visuals_cfg)
    has_missing_local_clip = any(
        resolve_local_scene_clip(s, local_clips_dir=local_clips_dir, script_dir=script_dir) is None
        for s in scenes
    )
    if not api_key and has_missing_local_clip:
        logger.warning(
            "PEXELS_API_KEY is not set. Scenes without local clips will use local B-roll "
            "(if present) or deterministic 1080x1920 gradient fallbacks. Get a free API key at: %s",
            PEXELS_SIGNUP_URL,
        )

    visuals = [
        fetch_scene_visual(
            scene,
            visuals_cfg=visuals_cfg,
            cache_dir=cache_dir,
            local_broll_dir=local_broll_dir,
            local_clips_dir=local_clips_dir,
            script_dir=script_dir,
            width=width,
            height=height,
            use_cache=use_cache,
            ffmpeg_bin=ffmpeg_bin,
        )
        for scene in scenes
    ]
    _log_visual_summary(visuals)
    return visuals
