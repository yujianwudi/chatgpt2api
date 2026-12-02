from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import warnings
from pathlib import Path

from PIL import Image

from services.config import config
from utils.log import logger


_WORKERS = Path(__file__).resolve().parents[1] / "scripts" / "image_upscale"
_UPSCALE_SLOTS = threading.BoundedSemaphore(2)
_REALCUGAN_SLOT = threading.Lock()
_REALCUGAN_MODELS = {
    "realcugan": ("up2x-conservative", "-1"),
    "realcugan_no_denoise": ("up2x-no-denoise", "0"),
    "realcugan_denoise1": ("up2x-denoise1x", "1"),
    "realcugan_denoise2": ("up2x-denoise2x", "2"),
    "realcugan_denoise3": ("up2x-denoise3x", "3"),
}
_FALLBACK_ENGINES = {
    **dict.fromkeys(_REALCUGAN_MODELS, ("sharp_lanczos3", "pillow_lanczos")),
    "sharp_lanczos3": ("pillow_lanczos",),
}
_MAX_DIMENSION = 8192
_MAX_PIXELS = 32 * 1024 * 1024
_MAX_INPUT_BYTES = 32 * 1024 * 1024
_MAX_OUTPUT_BYTES = 64 * 1024 * 1024
_QUEUE_SECONDS = 5.0
_TOTAL_SECONDS = 60.0
_RETURN_RESERVE_SECONDS = 2.0

MAX_GIF_FRAMES = 60
MAX_GIF_DIMENSION = 2048
MAX_GIF_TOTAL_PIXELS = 32 * 1024 * 1024


class _UpscaleError(RuntimeError):
    pass


def normalize_gif_output(
    data: bytes, target: tuple[int, int] | None, frame_count: int | None,
    duration_ms: int | None, *, deadline_monotonic: float | None = None,
) -> tuple[bytes, dict[str, object]]:
    """Validate/adapt animation in a bounded worker; never substitute a still image."""
    if len(data) > _MAX_INPUT_BYTES:
        raise ValueError("gif_input_byte_limit")
    deadline = min(time.monotonic() + _TOTAL_SECONDS, deadline_monotonic - _RETURN_RESERVE_SECONDS) if deadline_monotonic else time.monotonic() + _TOTAL_SECONDS
    acquired = _UPSCALE_SLOTS.acquire(timeout=max(0, min(_QUEUE_SECONDS, deadline - time.monotonic())))
    if not acquired:
        raise ValueError("gif_processing_busy")
    try:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError("gif_processing_timeout")
        result = subprocess.run(
            [sys.executable, str(_WORKERS / "pillow_upscale.py"),
             str(target[0] if target else 0), str(target[1] if target else 0),
             "contain", "gif", str(frame_count or 0), str(duration_ms or 0)],
            input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=remaining,
            check=False,
        )
        if result.returncode or not result.stdout:
            try:
                reason = str(json.loads(result.stderr).get("error") or "invalid_animation")[:200]
            except (ValueError, TypeError, AttributeError):
                reason = "invalid_animation"
            raise ValueError(reason)
        if len(result.stdout) > _MAX_OUTPUT_BYTES or time.monotonic() > deadline:
            raise ValueError("gif_processing_limit")
        report = json.loads(result.stderr)
        with Image.open(io.BytesIO(result.stdout)) as image:
            if image.format != "GIF" or list(image.size) != report["output_size"] or image.n_frames != report["frame_count"]:
                raise ValueError("gif_worker_output_invalid")
        return result.stdout, report
    finally:
        _UPSCALE_SLOTS.release()


def _target_size(value: object) -> tuple[int, int] | None:
    match = re.fullmatch(r"(\d{2,5})\s*x\s*(\d{2,5})", str(value or "").strip().lower())
    if not match:
        return None
    width, height = int(match[1]), int(match[2])
    if not (0 < width <= _MAX_DIMENSION and 0 < height <= _MAX_DIMENSION):
        return None
    return width, height


def _inspect_image(data: bytes) -> tuple[tuple[int, int], bool, str, bool]:
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(data)) as image:
            width, height = image.size
            if width * height > _MAX_PIXELS:
                raise _UpscaleError("source_pixel_limit")
            if image.getexif().get(274) in {5, 6, 7, 8}:
                width, height = height, width
            animated = bool(getattr(image, "is_animated", False))
            has_alpha = "A" in image.getbands() or "transparency" in image.info
            return (width, height), animated, (image.format or "png").lower(), has_alpha


def _remaining_time(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise _UpscaleError("processing_timeout")
    return remaining


def _render(
    engine: str, data: bytes, target: tuple[int, int], fit: str, deadline: float,
    *, output_format: str | None = None,
) -> bytes:
    if engine == "sharp_lanczos3":
        node = shutil.which("node")
        if not node:
            raise _UpscaleError("runtime_unavailable")
        command = [node, str(_WORKERS / "upscale.mjs")]
    else:
        command = [sys.executable, str(_WORKERS / "pillow_upscale.py")]
    command += [str(target[0]), str(target[1]), fit]
    if output_format is not None:
        command.append(output_format)
    completed = subprocess.run(
        command,
        input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        timeout=_remaining_time(deadline), check=False,
    )
    if completed.returncode or not completed.stdout:
        raise _UpscaleError("engine_failed")
    result = completed.stdout
    if len(result) > _MAX_OUTPUT_BYTES:
        raise _UpscaleError("output_byte_limit")
    # Workers normalize orientation. Verify the encoded file without decoding
    # the same output pixels a second time in the application process.
    with Image.open(io.BytesIO(result)) as image:
        if image.size != target or getattr(image, "is_animated", False):
            raise _UpscaleError("invalid_output")
        image.verify()
    _remaining_time(deadline)
    return result


def _render_realcugan(
    engine: str, data: bytes, source: tuple[int, int], target: tuple[int, int], fit: str, deadline: float,
    *, source_format: str, has_alpha: bool,
) -> bytes:
    native_size = (source[0] * 2, source[1] * 2)
    if max(native_size) > _MAX_DIMENSION or native_size[0] * native_size[1] > _MAX_PIXELS:
        raise _UpscaleError("realcugan_intermediate_limit")
    if not _REALCUGAN_SLOT.acquire(blocking=False):
        raise _UpscaleError("realcugan_busy")
    try:
        executable = shutil.which(os.environ.get("REALCUGAN_EXECUTABLE") or "realcugan-ncnn-vulkan")
        if not executable:
            raise _UpscaleError("runtime_unavailable")
        binary = Path(executable).resolve()
        model_dir = binary.parent / "models-se"
        model_stem, noise = _REALCUGAN_MODELS[engine]
        if not all((model_dir / f"{model_stem}.{suffix}").is_file() for suffix in ("param", "bin")):
            raise _UpscaleError("realcugan_model_unavailable")
        device = os.environ.get("REALCUGAN_GPU_ID", "-1").strip()
        if not re.fullmatch(r"-1|[0-9]{1,3}", device):
            raise _UpscaleError("realcugan_device_invalid")

        with tempfile.TemporaryDirectory(prefix="chatgpt2api-realcugan-") as directory:
            input_file = Path(directory) / "input.png"
            output_file = Path(directory) / "output.png"
            # Normalize EXIF orientation and the PNG input before invoking NCNN.
            input_file.write_bytes(_render("sharp_lanczos3", data, source, "contain", deadline, output_format="png"))
            completed = subprocess.run(
                [str(binary), "-i", str(input_file), "-o", str(output_file), "-m", "models-se",
                 "-s", "2", "-n", noise, "-g", device, "-j", "1:6:1", "-t", "256", "-f", "png"],
                cwd=binary.parent, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=_remaining_time(deadline), check=False,
            )
            if completed.returncode or not output_file.is_file():
                raise _UpscaleError("engine_failed")
            if output_file.stat().st_size > _MAX_INPUT_BYTES:
                raise _UpscaleError("realcugan_intermediate_limit")
            enlarged = output_file.read_bytes()
            try:
                with Image.open(io.BytesIO(enlarged)) as image:
                    alpha = "A" in image.getbands() or "transparency" in image.info
                    if image.format != "PNG" or image.size != native_size or alpha != has_alpha:
                        raise _UpscaleError("invalid_output")
                    image.verify()
            except (OSError, ValueError, SyntaxError) as exc:
                raise _UpscaleError("invalid_output") from exc

        delivery_format = source_format if source_format in {"jpeg", "webp"} else "png"
        return _render("sharp_lanczos3", enlarged, target, fit, deadline, output_format=delivery_format)
    finally:
        _REALCUGAN_SLOT.release()


def upscale_image_if_needed(
    image_data: bytes,
    requested_size: object,
    *,
    deadline_monotonic: float | None = None,
    call_id: str | None = None,
    report: dict[str, object] | None = None,
) -> bytes:
    """Enlarge within the request budget and keep the input on failure."""
    if not image_data or not config.image_upscale_enabled:
        return image_data
    # GIF output must remain byte-for-byte unchanged; Pillow/Sharp would
    # otherwise collapse an animated image into a single raster frame.
    if image_data.startswith((b"GIF87a", b"GIF89a")):
        return image_data
    target = _target_size(requested_size)
    if not target:
        return image_data
    started = time.monotonic()
    deadline = min(started + _TOTAL_SECONDS, deadline_monotonic - _RETURN_RESERVE_SECONDS) if deadline_monotonic else started + _TOTAL_SECONDS
    engine, fit = config.image_upscale_engine, config.image_upscale_fit
    info: dict[str, object] = {
        "configured_engine": engine, "fit": fit,
        "target_size": list(target), "source_bytes": len(image_data),
        "queue_ms": 0, "processing_ms": 0,
    }

    def finish(status: str, reason: str, result: bytes = image_data) -> bytes:
        info.update(status=status, reason=reason, total_ms=round((time.monotonic() - started) * 1000), result_bytes=len(result))
        if report is not None:
            report.update(info)
        log = logger.info if status == "done" or reason == "already_sufficient" else logger.warning
        log({"event": "image_upscale_" + status, "call_id": call_id or "", **info})
        return result

    if len(image_data) > _MAX_INPUT_BYTES:
        return finish("skipped", "input_byte_limit")
    if target[0] * target[1] > _MAX_PIXELS:
        return finish("skipped", "target_pixel_limit")
    if time.monotonic() >= deadline:
        return finish("skipped", "deadline_exhausted")
    try:
        source, animated, source_format, has_alpha = _inspect_image(image_data)
    except Exception as exc:
        return finish("skipped", str(exc) if isinstance(exc, _UpscaleError) else "invalid_source")
    info["source_size"] = list(source)
    info["output_size"] = list(source)
    if animated:
        return finish("skipped", "animated_source")
    if source[0] >= target[0] and source[1] >= target[1]:
        return finish("skipped", "already_sufficient")
    queued = time.monotonic()
    acquired = _UPSCALE_SLOTS.acquire(timeout=max(0.0, min(_QUEUE_SECONDS, deadline - queued)))
    info["queue_ms"] = round((time.monotonic() - queued) * 1000)
    if not acquired:
        return finish("skipped", "deadline_exhausted" if time.monotonic() >= deadline else "queue_busy")
    processing = time.monotonic()
    candidates = (engine, *_FALLBACK_ENGINES.get(engine, ()))
    result = image_data
    status, reason = "failed", "engine_failed"
    try:
        for candidate in candidates:
            info["engine"] = candidate
            try:
                if candidate in _REALCUGAN_MODELS:
                    result = _render_realcugan(
                        candidate, image_data, source, target, fit, deadline,
                        source_format=source_format, has_alpha=has_alpha,
                    )
                else:
                    result = _render(candidate, image_data, target, fit, deadline)
            except subprocess.TimeoutExpired:
                reason = "processing_timeout"
                break
            except Exception as exc:
                reason = str(exc) if isinstance(exc, _UpscaleError) else "engine_failed"
                if reason == "processing_timeout" or time.monotonic() >= deadline:
                    break
                if candidate != candidates[-1]:
                    info.setdefault("fallback_reason", reason)
            else:
                info["output_size"] = list(target)
                status, reason = "done", "enlarged"
                break
    finally:
        info["processing_ms"] = round((time.monotonic() - processing) * 1000)
        _UPSCALE_SLOTS.release()
    return finish(status, reason, result)
