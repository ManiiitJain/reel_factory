"""Script loader, validator, hook-intensity checker, and scene hasher."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")

GENERIC_KEYWORDS = {
    "intro",
    "scene",
    "scene 1",
    "clip",
    "start",
    "beginning",
    "text",
    "title",
    "video",
    "reel",
}


class ScriptValidationError(ValueError):
    """Raised when an input script violates the required reel_factory schema."""


@dataclass(frozen=True)
class SceneSpec:
    """Validated representation of a single Reel scene."""

    index: int
    id: str
    keyword: str
    text: str
    visual_query: str
    content_hash: str
    word_count: int
    est_duration_s: float
    is_hook: bool = False
    video_path: str | None = None
    video_prompt: str | None = None


@dataclass(frozen=True)
class ReelScript:
    """Validated representation of an entire Reel script."""

    source_path: Path
    title: str
    cta: str
    scenes: list[SceneSpec]
    total_words: int
    est_total_duration_s: float
    warnings: list[str] = field(default_factory=list)


def _compute_scene_hash(scene_id: str, keyword: str, text: str, visual_query: str) -> str:
    payload = f"{scene_id}|{keyword.strip()}|{text.strip()}|{visual_query.strip()}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _sanitize_id(raw_id: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", raw_id.strip()).strip("_-")
    if not cleaned:
        raise ScriptValidationError(f"Scene id '{raw_id}' cannot be empty or purely symbolic.")
    return cleaned[:64]


def _load_raw_script(script_path: Path) -> dict[str, Any]:
    if not script_path.exists():
        raise ScriptValidationError(f"Script file not found: {script_path}")

    raw_text = script_path.read_text(encoding="utf-8")
    suffix = script_path.suffix.lower()

    try:
        if suffix == ".json":
            data = json.loads(raw_text)
        elif suffix in {".yaml", ".yml"}:
            data = yaml.safe_load(raw_text)
        else:
            # Attempt JSON first, then YAML for non-standard extensions.
            try:
                data = json.loads(raw_text)
            except json.JSONDecodeError:
                data = yaml.safe_load(raw_text)
    except (json.JSONDecodeError, yaml.YAMLError) as exc:
        raise ScriptValidationError(f"Failed to parse {script_path}: {exc}") from exc

    if not isinstance(data, dict):
        raise ScriptValidationError(
            f"Root of {script_path} must be a JSON/YAML object, got {type(data).__name__}."
        )
    return data


def _optional_str(container: dict[str, Any], key: str, context: str) -> str | None:
    if key not in container or container[key] is None:
        return None
    value = container[key]
    if not isinstance(value, str):
        raise ScriptValidationError(f"Optional field '{key}' in {context} must be a string.")
    cleaned = value.strip()
    return cleaned or None
def _require_non_empty_str(container: dict[str, Any], key: str, context: str) -> str:
    if key not in container:
        raise ScriptValidationError(f"Missing required field '{key}' in {context}.")
    value = container[key]
    if not isinstance(value, str) or not value.strip():
        raise ScriptValidationError(f"Field '{key}' in {context} must be a non-empty string.")
    return value.strip()


def parse_script(
    script_path: Path,
    *,
    hook_max_words: int = 12,
    retention_warn_seconds: float = 90.0,
    max_duration_seconds: float = 180.0,
    words_per_second: float = 2.6,
) -> ReelScript:
    """Load, validate, and hash a JSON or YAML Reel script.

    Raises ScriptValidationError for hard schema violations and populates
    non-fatal quality/pacing advisories in ``ReelScript.warnings``.
    """
    resolved_path = script_path.resolve()
    data = _load_raw_script(resolved_path)

    title = _require_non_empty_str(data, "title", "root")
    raw_cta = data.get("cta", "")
    if raw_cta is None:
        raw_cta = ""
    if not isinstance(raw_cta, str):
        raise ScriptValidationError("Optional field 'cta' in root must be a string.")
    cta = raw_cta.strip()

    raw_scenes = data.get("scenes")
    if not isinstance(raw_scenes, list) or not raw_scenes:
        raise ScriptValidationError("Root field 'scenes' must be a non-empty list.")

    wps = max(1.0, float(words_per_second))
    seen_ids: set[str] = set()
    scenes: list[SceneSpec] = []
    warnings: list[str] = []

    for idx, raw_scene in enumerate(raw_scenes):
        ctx = f"scenes[{idx}]"
        if not isinstance(raw_scene, dict):
            raise ScriptValidationError(f"{ctx} must be an object, got {type(raw_scene).__name__}.")

        raw_id = _require_non_empty_str(raw_scene, "id", ctx)
        scene_id = raw_id if SAFE_ID_RE.match(raw_id) else _sanitize_id(raw_id)
        if scene_id in seen_ids:
            raise ScriptValidationError(f"Duplicate scene id '{scene_id}' at {ctx}.")
        seen_ids.add(scene_id)

        keyword = _require_non_empty_str(raw_scene, "keyword", ctx)
        text = _require_non_empty_str(raw_scene, "text", ctx)

        raw_query = raw_scene.get("visual_query")
        if raw_query is None:
            visual_query = keyword
        elif isinstance(raw_query, str) and raw_query.strip():
            visual_query = raw_query.strip()
        else:
            raise ScriptValidationError(
                f"Optional field 'visual_query' in {ctx} must be a non-empty string if provided."
            )

        video_path = _optional_str(raw_scene, "video_path", ctx)
        video_prompt = _optional_str(raw_scene, "video_prompt", ctx)

        word_count = len(text.split())
        est_duration = max(1.2, word_count / wps)
        content_hash = _compute_scene_hash(scene_id, keyword, text, visual_query)

        scenes.append(
            SceneSpec(
                index=idx,
                id=scene_id,
                keyword=keyword,
                text=text,
                visual_query=visual_query,
                content_hash=content_hash,
                word_count=word_count,
                est_duration_s=round(est_duration, 2),
                is_hook=(idx == 0),
                video_path=video_path,
                video_prompt=video_prompt,
            )
        )

    # Hook-intensity advisories (Scene 1 drives 0-3s scroll-stop retention).
    hook_scene = scenes[0]
    if hook_scene.word_count > hook_max_words:
        warnings.append(
            f"Hook warning: Scene 1 ('{hook_scene.id}') has {hook_scene.word_count} words "
            f"(~{hook_scene.est_duration_s:.1f}s); aim for <= {hook_max_words} words for a punchier 0-3s hook."
        )
    if hook_scene.keyword.lower().strip() in GENERIC_KEYWORDS:
        warnings.append(
            f"Hook warning: Scene 1 keyword '{hook_scene.keyword}' looks generic; "
            "use a curiosity-driving or high-contrast headline."
        )
    if len(hook_scene.keyword.split()) > 4:
        warnings.append(
            f"Hook warning: Scene 1 keyword '{hook_scene.keyword}' is longer than 4 words; "
            "shorter headlines read faster inside Instagram's safe zone."
        )

    # Duration advisories.
    total_words = sum(s.word_count for s in scenes)
    est_total = round(sum(s.est_duration_s for s in scenes), 2)
    if est_total > max_duration_seconds:
        warnings.append(
            f"Duration warning: estimated runtime {est_total:.1f}s exceeds the "
            f"{max_duration_seconds:.0f}s (3-minute) Instagram Reels limit."
        )
    elif est_total > retention_warn_seconds:
        warnings.append(
            f"Retention warning: estimated runtime {est_total:.1f}s exceeds the "
            f"{retention_warn_seconds:.0f}s high-retention target."
        )

    return ReelScript(
        source_path=resolved_path,
        title=title,
        cta=cta,
        scenes=scenes,
        total_words=total_words,
        est_total_duration_s=est_total,
        warnings=warnings,
    )
