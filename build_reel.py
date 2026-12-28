#!/usr/bin/env python3
"""
reel-factory v3 / build_reel.py
Build a vertical 9:16 (1080x1920) authentic stop-motion Instagram Reel:
- External audio priority: detects `audio_file` in job.json or audio.wav/mp3/m4a (or voice.*)
  in jobs/<slug>/, skips TTS completely, probes exact duration with ffprobe, and syncs slides/SRT.
- Authentic 12fps tactile stop-motion cadence exported inside a 30fps H.264/AAC MP4:
  * Handcrafted stepped paper-cut position/rotation jitter (±1–2.5px, ±0.4–0.9°)
  * Distinct per-slide camera patterns (stepped push-in, pull-back, tilt-pan, punch-zoom)
  * Tactile paper-cut wipe/slide-in transitions with shadow seam between slides
  * Animated stepped caption entrance (pill slides up & fades in gently)
  * Subtle paper grain / film texture overlay flickering at stop-motion cadence
- Clean Persian RTL text via Pillow HarfBuzz/raqm (zero double-bidi reversal!) with
  arabic-reshaper/python-bidi fallback only when raqm is absent.
- Separate Latin font fallback for domain tags (e.g. jonoobyar.ir) so glyphs never turn into boxes.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import pathlib
import random
import shutil
import subprocess
import tempfile
from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps, features

# Detect native HarfBuzz/FriBidi shaping in Pillow
HAS_RAQM = bool(features.check("raqm"))

# Fallback RTL shaping libraries (used ONLY when HAS_RAQM is False)
try:
    import arabic_reshaper  # type: ignore
    from bidi.algorithm import get_display  # type: ignore

    HAS_RTL_FALLBACK_LIBS = True
except ImportError:
    arabic_reshaper = None
    get_display = None
    HAS_RTL_FALLBACK_LIBS = False


WIDTH = 1080
HEIGHT = 1920
DEFAULT_FPS = 30
DEFAULT_STOP_MOTION_FPS = 12
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".jfif", ".webp")
AUDIO_CANDIDATES = (
    "audio.wav",
    "audio.mp3",
    "audio.m4a",
    "voice.wav",
    "voice.mp3",
    "voice.m4a",
)

DEFAULT_PALETTE = {
    "navy": "#13293D",
    "gold": "#F4A226",
    "teal": "#00A896",
    "palm": "#0F5C4D",
    "cream": "#FAF6EE",
}

CAMERA_PATTERNS = ("push_in", "pull_back", "tilt_pan", "punch_in")


def hex_to_rgb(value: str, fallback: Tuple[int, int, int] = (19, 41, 61)) -> Tuple[int, int, int]:
    s = (value or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    if len(s) != 6:
        return fallback
    try:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    except ValueError:
        return fallback


def prepare_text(text: str, is_rtl: bool = True) -> Tuple[str, Dict[str, str]]:
    """
    Prepare text for Pillow rendering WITHOUT double-bidi reversal.
    - When Pillow has raqm (HarfBuzz/FriBidi), pass raw UTF-8 text directly with
      direction='rtl', language='fa'.
    - Otherwise fall back to arabic_reshaper + python-bidi (get_display).
    """
    if not text:
        return "", {}
    if not is_rtl:
        return text, ({"direction": "ltr"} if HAS_RAQM else {})
    if HAS_RAQM:
        return text, {"direction": "rtl", "language": "fa"}
    if HAS_RTL_FALLBACK_LIBS and arabic_reshaper and get_display:
        return get_display(arabic_reshaper.reshape(text)), {}
    return text, {}


def measure_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    is_rtl: bool = True,
) -> Tuple[int, int]:
    prepared, kwargs = prepare_text(text, is_rtl=is_rtl)
    bbox = draw.textbbox((0, 0), prepared, font=font, **kwargs)
    return bbox[2] - bbox[0], bbox[3] - bbox[1]


def draw_text_line(
    draw: ImageDraw.ImageDraw,
    xy: Tuple[int, int],
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    fill: Tuple[int, ...],
    is_rtl: bool = True,
    anchor: Optional[str] = None,
) -> None:
    prepared, kwargs = prepare_text(text, is_rtl=is_rtl)
    if anchor:
        kwargs["anchor"] = anchor
    draw.text(xy, prepared, font=font, fill=fill, **kwargs)


def find_font(root: pathlib.Path, bold: bool = True, latin: bool = False) -> Optional[pathlib.Path]:
    candidates: List[pathlib.Path] = []
    if latin:
        candidates.extend([
            root / "fonts" / "Vazirmatn-Bold.ttf",
            root / "fonts" / "Vazirmatn-Regular.ttf",
            pathlib.Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
            pathlib.Path("/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf"),
        ])
    elif bold:
        candidates.extend([
            root / "fonts" / "Vazirmatn-Bold.ttf",
            root / "fonts" / "Vazirmatn-Regular.ttf",
            pathlib.Path("/usr/share/fonts/truetype/noto/NotoSansArabic-Bold.ttf"),
            pathlib.Path("/usr/share/fonts/truetype/noto/NotoNaskhArabic-Bold.ttf"),
            pathlib.Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        ])
    else:
        candidates.extend([
            root / "fonts" / "Vazirmatn-Regular.ttf",
            root / "fonts" / "Vazirmatn-Bold.ttf",
            pathlib.Path("/usr/share/fonts/truetype/noto/NotoKufiArabic-Regular.ttf"),
            pathlib.Path("/usr/share/fonts/truetype/noto/NotoSansArabic-Bold.ttf"),
            pathlib.Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        ])
    for path in candidates:
        if path.exists():
            return path
    return None


def load_font(root: pathlib.Path, size: int, bold: bool = True, latin: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    font_path = find_font(root, bold=bold, latin=latin)
    if font_path:
        try:
            return ImageFont.truetype(str(font_path), size=size)
        except OSError:
            pass
    return ImageFont.load_default()


def wrap_persian_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
) -> List[str]:
    """Wrap logical-order Persian words cleanly before rendering each line."""
    words = text.strip().split()
    if not words:
        return []
    lines: List[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        w, _ = measure_text(draw, candidate, font, is_rtl=True)
        if w <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def format_srt_time(seconds: float) -> str:
    ms = max(0, int(round(seconds * 1000)))
    hrs, rem = divmod(ms, 3_600_000)
    mins, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{millis:03d}"


def write_srt(segments: List[Tuple[float, float, str]], out_path: pathlib.Path) -> None:
    lines: List[str] = []
    for idx, (start, end, text) in enumerate(segments, start=1):
        lines.append(str(idx))
        lines.append(f"{format_srt_time(start)} --> {format_srt_time(end)}")
        lines.append(text.strip())
        lines.append("")
    out_path.write_text("\n".join(lines), encoding="utf-8")


def run_cmd(cmd: List[str]) -> None:
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(
            f"Command failed ({result.returncode}): {' '.join(cmd)}\nSTDERR:\n{result.stderr[-2000:]}"
        )


def ffprobe_duration(path: pathlib.Path) -> float:
    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        return 0.0
    try:
        return max(0.0, float(result.stdout.strip()))
    except ValueError:
        return 0.0


def find_job_name(root: pathlib.Path, requested: Optional[str]) -> str:
    if requested and requested.strip():
        return requested.strip()
    env_job = os.environ.get("JOB_NAME", "").strip()
    if env_job:
        return env_job
    jobs_dir = root / "jobs"
    if (jobs_dir / "daryayar-shamal" / "job.json").exists():
        return "daryayar-shamal"
    if jobs_dir.is_dir():
        for child in sorted(jobs_dir.iterdir()):
            if child.is_dir() and (child / "job.json").exists():
                return child.name
    raise FileNotFoundError("No valid job.json found inside jobs/.")


def resolve_external_audio(root: pathlib.Path, job_dir: pathlib.Path, config: Dict) -> Optional[pathlib.Path]:
    """Check job.json 'audio_file' first, then standard audio/voice filenames in job_dir."""
    explicit = (config.get("audio_file") or "").strip()
    if explicit:
        for base in (job_dir, root):
            cand = (base / explicit).resolve()
            if cand.is_file():
                return cand
        print(f"[warn] Configured audio_file '{explicit}' not found; checking defaults.")
    for cand_name in AUDIO_CANDIDATES:
        cand = job_dir / cand_name
        if cand.is_file():
            return cand
    return None


def collect_slides(job_dir: pathlib.Path) -> List[pathlib.Path]:
    slides_dir = job_dir / "slides"
    if not slides_dir.is_dir():
        return []
    files = [
        p for p in slides_dir.iterdir()
        if p.is_file() and p.suffix.lower() in IMAGE_EXTS
    ]
    return sorted(files, key=lambda p: p.name.lower())


def resolve_scene_image(job_dir: pathlib.Path, scene: Dict, idx: int, slide_pool: List[pathlib.Path]) -> Optional[pathlib.Path]:
    explicit = scene.get("image")
    if explicit:
        for base in (job_dir / "slides", job_dir):
            cand = base / str(explicit)
            if cand.is_file():
                return cand
    if idx < len(slide_pool):
        return slide_pool[idx]
    return None


def make_gradient_bg(
    width: int,
    height: int,
    top_rgb: Tuple[int, int, int],
    bottom_rgb: Tuple[int, int, int],
) -> Image.Image:
    base = Image.new("RGB", (width, height), top_rgb)
    draw = ImageDraw.Draw(base)
    for y in range(height):
        t = y / max(1, height - 1)
        r = int(top_rgb[0] + (bottom_rgb[0] - top_rgb[0]) * t)
        g = int(top_rgb[1] + (bottom_rgb[1] - top_rgb[1]) * t)
        b = int(top_rgb[2] + (bottom_rgb[2] - top_rgb[2]) * t)
        draw.line([(0, y), (width, y)], fill=(r, g, b))
    return base


def build_vertical_scrim(navy: Tuple[int, int, int]) -> Image.Image:
    """Translucent dark navy gradient at top & bottom, transparent center for artwork."""
    alpha_mask = Image.new("L", (1, HEIGHT), 0)
    for y in range(HEIGHT):
        a = 0
        if y < 260:
            t = 1.0 - (y / 260.0)
            a = int(105 * (t ** 1.6))
        elif y > 1120:
            t = (y - 1120) / float(HEIGHT - 1120)
            a = int(218 * (t ** 1.35))
        alpha_mask.putpixel((0, y), a)
    alpha_full = alpha_mask.resize((WIDTH, HEIGHT), Image.Resampling.NEAREST)
    scrim = Image.new("RGBA", (WIDTH, HEIGHT), (*navy, 0))
    scrim.putalpha(alpha_full)
    return scrim


def build_grain_bank(count: int = 6, tile_w: int = 270, tile_h: int = 480) -> List[Image.Image]:
    """Generate lightweight grayscale paper/film grain overlays to flicker gently at stop-motion cadence."""
    bank: List[Image.Image] = []
    for k in range(count):
        rng = random.Random(700 + k * 53)
        noise = Image.new("L", (tile_w, tile_h))
        noise.putdata([rng.randint(108, 148) for _ in range(tile_w * tile_h)])
        full = noise.resize((WIDTH, HEIGHT), Image.Resampling.BILINEAR)
        # Convert to subtle translucent RGBA speckle overlay
        rgba = Image.new("RGBA", (WIDTH, HEIGHT), (250, 246, 238, 0))
        alpha = full.point(lambda p: max(0, min(22, abs(p - 128) // 2)))
        rgba.putalpha(alpha)
        bank.append(rgba)
    return bank


def build_art_card(
    palette: Dict[str, Tuple[int, int, int]],
    scene_idx: int,
) -> Image.Image:
    """Fallback full-bleed atmospheric gradient + Gulf wave silhouettes if no slide photo exists."""
    navy = palette["navy"]
    gold = palette["gold"]
    teal = palette["teal"]
    palm = palette["palm"]
    cream = palette["cream"]

    themes = [
        (navy, (14, 58, 72), gold, teal),
        ((12, 46, 58), palm, gold, cream),
        ((18, 38, 56), (12, 74, 68), teal, gold),
        (palm, navy, gold, teal),
    ]
    top_c, bot_c, accent1, accent2 = themes[scene_idx % len(themes)]

    bw, bh = int(WIDTH * 1.12), int(HEIGHT * 1.12)
    img = make_gradient_bg(bw, bh, top_c, bot_c).convert("RGBA")
    orb = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    orb_draw = ImageDraw.Draw(orb)
    cx = bw // 2 + (scene_idx % 2 * 140 - 70)
    cy = int(bh * 0.38)
    orb_draw.ellipse((cx - 360, cy - 360, cx + 360, cy + 360), fill=(*accent1, 68))
    orb_draw.ellipse((bw - 380, 260, bw + 120, 760), fill=(*accent2, 50))
    orb = orb.filter(ImageFilter.GaussianBlur(75))
    img = Image.alpha_composite(img, orb)

    overlay = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    wave_layers = [
        (int(bh * 0.65), 48, (*teal, 75)),
        (int(bh * 0.71), 38, (*palm, 110)),
        (int(bh * 0.77), 30, (*navy, 175)),
    ]
    for base_y, amp, color in wave_layers:
        pts = [(0, bh)]
        phase = scene_idx * 0.9
        for x in range(0, bw + 40, 30):
            y = base_y + math.sin(x / 160.0 + phase) * amp
            pts.append((x, int(y)))
        pts.append((bw, bh))
        draw.polygon(pts, fill=color)

    return Image.alpha_composite(img, overlay).convert("RGB")


def trim_uniform_border(img: Image.Image, max_pct: float = 0.06) -> Image.Image:
    """Trim thin cream/white outer frame borders if present so artwork renders truly full-bleed."""
    w, h = img.size
    corner = img.getpixel((4, 4))
    if sum(corner[:3]) < 600:
        return img
    left, right, top, bottom = 0, w, 0, h
    max_x = int(w * max_pct)
    max_y = int(h * max_pct)

    def differs(px: Tuple[int, ...]) -> bool:
        return abs(px[0] - corner[0]) + abs(px[1] - corner[1]) + abs(px[2] - corner[2]) > 55

    for x in range(max_x):
        if differs(img.getpixel((x, h // 2))) and differs(img.getpixel((x, h // 3))):
            left = max(0, x + 2)
            break
    for x in range(w - 1, w - max_x, -1):
        if differs(img.getpixel((x, h // 2))) and differs(img.getpixel((x, h // 3))):
            right = min(w, x - 2)
            break
    for y in range(max_y):
        if differs(img.getpixel((w // 2, y))) and differs(img.getpixel((w // 3, y))):
            top = max(0, y + 2)
            break
    for y in range(h - 1, h - max_y, -1):
        if differs(img.getpixel((w // 2, y))) and differs(img.getpixel((w // 3, y))):
            bottom = min(h, y - 2)
            break

    if (right - left) > w * 0.82 and (bottom - top) > h * 0.82:
        return img.crop((left, top, right, bottom))
    return img


def build_photo_slide(photo_path: pathlib.Path) -> Image.Image:
    """Render artwork full-bleed with 1.12x overscan so zoom/pan/rotation jitter never shows black edges."""
    with Image.open(photo_path) as raw:
        raw = ImageOps.exif_transpose(raw).convert("RGB")
        trimmed = trim_uniform_border(raw)
        base_w = int(WIDTH * 1.12)
        base_h = int(HEIGHT * 1.12)
        return ImageOps.fit(trimmed, (base_w, base_h), method=Image.Resampling.LANCZOS)


def build_static_chrome(
    root: pathlib.Path,
    palette: Dict[str, Tuple[int, int, int]],
    scrim: Image.Image,
    badge_text: str,
    footer: str,
    accent_is_gold: bool = True,
) -> Image.Image:
    """Pre-render static top topic pill + bottom scrim + footer domain for fast compositing."""
    navy = palette["navy"]
    gold = palette["gold"]
    teal = palette["teal"]
    cream = palette["cream"]
    accent = gold if accent_is_gold else teal

    layer = scrim.copy()
    draw = ImageDraw.Draw(layer)

    # Minimal top topic pill
    if badge_text.strip():
        font_badge = load_font(root, 30, bold=True)
        bw, bh = measure_text(draw, badge_text, font_badge, is_rtl=True)
        pad_x, pad_y = 34, 16
        pill_w = bw + pad_x * 2
        pill_h = bh + pad_y * 2 + 4
        px1 = (WIDTH - pill_w) // 2
        py1 = 104
        draw.rounded_rectangle(
            (px1, py1, px1 + pill_w, py1 + pill_h),
            radius=pill_h // 2,
            fill=(*navy, 178),
            outline=(*accent, 215),
            width=2,
        )
        draw_text_line(
            draw,
            (WIDTH // 2, py1 + pill_h // 2),
            badge_text,
            font=font_badge,
            fill=cream,
            is_rtl=True,
            anchor="mm",
        )

    # Minimal brand domain signature (always LTR)
    if footer.strip():
        font_foot = load_font(root, 28, bold=True, latin=True)
        draw_text_line(
            draw,
            (WIDTH // 2, 1742),
            footer.strip(),
            font=font_foot,
            fill=(*cream, 210),
            is_rtl=False,
            anchor="mm",
        )

    return layer


def build_subtitle_card_sprite(
    root: pathlib.Path,
    palette: Dict[str, Tuple[int, int, int]],
    subtitle_text: str,
    accent_is_gold: bool = True,
) -> Tuple[Optional[Image.Image], int, int]:
    """Pre-render crisp subtitle pill sprite so it can animate smoothly on entrance."""
    if not subtitle_text.strip():
        return None, 0, 0

    navy = palette["navy"]
    gold = palette["gold"]
    teal = palette["teal"]
    cream = palette["cream"]
    accent = gold if accent_is_gold else teal

    font_sub = load_font(root, 44, bold=True)
    probe = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    lines = wrap_persian_text(probe, subtitle_text, font_sub, max_width=820)[:3]
    line_h = 66
    pad_x = 58
    pad_y = 28
    line_widths = [measure_text(probe, ln, font_sub, is_rtl=True)[0] for ln in lines]
    max_lw = max(line_widths) if line_widths else 0

    box_w = min(990, max(560, max_lw + pad_x * 2 + 24))
    box_h = len(lines) * line_h + pad_y * 2
    shadow_pad = 12
    sprite = Image.new("RGBA", (box_w + shadow_pad, box_h + shadow_pad), (0, 0, 0, 0))
    draw = ImageDraw.Draw(sprite)

    # Soft shadow
    draw.rounded_rectangle(
        (2, 8, box_w + 2, box_h + 8),
        radius=28,
        fill=(0, 0, 0, 115),
    )
    # Translucent dark navy pill
    draw.rounded_rectangle(
        (0, 0, box_w, box_h),
        radius=28,
        fill=(*navy, 214),
        outline=(*cream, 68),
        width=2,
    )
    # Warm amber / turquoise RTL right-side accent bar
    bar_w = 8
    draw.rounded_rectangle(
        (box_w - 20, 26, box_w - 20 + bar_w, box_h - 26),
        radius=4,
        fill=(*accent, 255),
    )

    ty = pad_y + line_h // 2 - 2
    for ln in lines:
        draw_text_line(
            draw,
            (box_w // 2, ty),
            ln,
            font=font_sub,
            fill=cream,
            is_rtl=True,
            anchor="mm",
        )
        ty += line_h

    return sprite, box_w, box_h


def apply_alpha_multiplier(sprite: Image.Image, factor: float) -> Image.Image:
    if factor >= 0.999:
        return sprite
    out = sprite.copy()
    a = out.getchannel("A").point(lambda p: int(p * max(0.0, factor)))
    out.putalpha(a)
    return out


def render_camera_frame(
    base_slide: Image.Image,
    pattern: str,
    t: float,
    step_idx: int,
    motion_style: str,
    scene_idx: int,
) -> Image.Image:
    """
    Apply distinct camera motion + authentic handcrafted stop-motion wobble.
    - 'stop_motion': stepped zoom/pan, subtle ±1–2.5px & ±0.4–0.9° jitter changing every 2 frames
    - 'smooth': clean Ken Burns without paper-cut jitter
    """
    bw, bh = base_slide.size
    is_sm = (motion_style != "smooth")

    # Quantize progress slightly in stop-motion mode so it feels tactile & stepped
    if is_sm:
        jitter_bucket = step_idx // 2
        rng = random.Random(1000 * (scene_idx + 1) + jitter_bucket * 31)
        jx = rng.choice([-2.5, -1.5, 1.5, 2.5])
        jy = rng.choice([-2.0, -1.0, 1.0, 2.0])
        rot_deg = rng.choice([-0.85, -0.45, 0.45, 0.85])
    else:
        jx = jy = rot_deg = 0.0

    # Distinct camera patterns per slide
    if pattern == "push_in":
        zoom = 1.00 + 0.085 * t
        pan_u = 0.50
        pan_v = 0.50 - 0.10 * t
    elif pattern == "pull_back":
        zoom = 1.09 - 0.085 * t
        pan_u = 0.45 + 0.10 * t
        pan_v = 0.48
    elif pattern == "tilt_pan":
        zoom = 1.04 + 0.045 * math.sin(t * math.pi)
        pan_u = 0.25 + 0.50 * t
        pan_v = 0.52 - 0.06 * t
    else:  # punch_in
        # Quick tactile punch zoom in first 30%, then hold with breathing drift
        p = min(1.0, t / 0.30)
        eased = 1.0 - (1.0 - p) ** 2
        zoom = 1.00 + 0.095 * eased + 0.015 * math.sin(t * math.pi * 2.0)
        pan_u = 0.50 + 0.05 * math.sin(t * math.pi)
        pan_v = 0.48

    crop_w = max(int(WIDTH * 0.82), min(bw, int(bw / zoom)))
    crop_h = max(int(HEIGHT * 0.82), min(bh, int(bh / zoom)))
    max_dx = max(0, bw - crop_w)
    max_dy = max(0, bh - crop_h)

    x0 = int(max_dx * max(0.0, min(1.0, pan_u)) + jx)
    y0 = int(max_dy * max(0.0, min(1.0, pan_v)) + jy)
    x0 = max(0, min(max_dx, x0))
    y0 = max(0, min(max_dy, y0))

    cropped = base_slide.crop((x0, y0, x0 + crop_w, y0 + crop_h))
    frame = cropped.resize((WIDTH, HEIGHT), Image.Resampling.BILINEAR)

    if abs(rot_deg) > 0.05:
        # Rotate slightly on an overscaled frame then center-crop back so corners stay clean
        pad_scale = 1.035
        big = frame.resize((int(WIDTH * pad_scale), int(HEIGHT * pad_scale)), Image.Resampling.BILINEAR)
        rot = big.rotate(rot_deg, resample=Image.Resampling.BILINEAR, expand=False)
        left = (rot.width - WIDTH) // 2
        top = (rot.height - HEIGHT) // 2
        frame = rot.crop((left, top, left + WIDTH, top + HEIGHT))

    return frame


def apply_paper_transition(
    prev_frame: Image.Image,
    curr_frame: Image.Image,
    trans_step: int,
    trans_total: int,
) -> Image.Image:
    """Crisp tactile paper-cut slide-in wipe with dark shadow seam."""
    frac = (trans_step + 1) / float(trans_total + 1)
    # Ease-out cubic for snappy paper slap
    eased = 1.0 - (1.0 - frac) ** 3
    offset_x = int(WIDTH * (1.0 - eased))

    canvas = prev_frame.copy().convert("RGBA")
    shadow_w = 42
    shadow = Image.new("RGBA", (shadow_w, HEIGHT), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    for x in range(shadow_w):
        alpha = int(165 * (x / float(shadow_w)) ** 1.7)
        sd.line([(x, 0), (x, HEIGHT)], fill=(12, 22, 34, alpha))
    canvas.alpha_composite(shadow, (max(0, offset_x - shadow_w), 0))
    canvas.paste(curr_frame, (offset_x, 0))

    # Subtle paper flash on very first transition frame
    if trans_step == 0:
        flash = Image.new("RGBA", (WIDTH, HEIGHT), (250, 246, 238, 34))
        canvas = Image.alpha_composite(canvas, flash)

    return canvas.convert("RGB")


def draw_progress_bar(
    canvas_rgba: Image.Image,
    palette: Dict[str, Tuple[int, int, int]],
    progress: float,
) -> None:
    draw = ImageDraw.Draw(canvas_rgba)
    gold = palette["gold"]
    teal = palette["teal"]
    cream = palette["cream"]
    bar_x1, bar_x2 = 110, WIDTH - 110
    bar_y1, bar_y2 = 1698, 1708
    draw.rounded_rectangle((bar_x1, bar_y1, bar_x2, bar_y2), radius=5, fill=(*cream, 82))
    prog = max(0.03, min(1.0, progress))
    fill_x2 = int(bar_x1 + (bar_x2 - bar_x1) * prog)
    fill_color = gold if prog < 0.55 else teal
    draw.rounded_rectangle((bar_x1, bar_y1, fill_x2, bar_y2), radius=5, fill=(*fill_color, 255))


async def _tts_edge_save(text: str, voice: str, out_mp3: pathlib.Path, rate: str = "+0%") -> None:
    import edge_tts  # type: ignore

    communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate)
    await communicate.save(str(out_mp3))


def generate_scene_audio(
    scenes: List[Dict],
    voice: str,
    rate: str,
    tmp_dir: pathlib.Path,
) -> Tuple[Optional[pathlib.Path], List[float]]:
    """Fallback per-scene Persian voiceover via edge-tts when no external audio is supplied."""
    durations: List[float] = []
    seg_files: List[pathlib.Path] = []
    pause_wav = tmp_dir / "pause.wav"
    run_cmd([
        "ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
        "-t", "0.22", "-q:a", "9", str(pause_wav),
    ])

    try:
        for i, sc in enumerate(scenes):
            text = (sc.get("text") or "").strip()
            raw_mp3 = tmp_dir / f"tts_{i:02d}.mp3"
            seg_wav = tmp_dir / f"tts_{i:02d}.wav"
            if text:
                asyncio.run(_tts_edge_save(text, voice=voice, out_mp3=raw_mp3, rate=rate))
                run_cmd([
                    "ffmpeg", "-y", "-i", str(raw_mp3),
                    "-ar", "44100", "-ac", "1", str(seg_wav),
                ])
                dur = ffprobe_duration(seg_wav)
                if dur < 1.2:
                    dur = max(dur, float(sc.get("duration") or 3.5))
            else:
                dur = float(sc.get("duration") or 3.5)
                run_cmd([
                    "ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
                    "-t", f"{dur:.3f}", str(seg_wav),
                ])
            seg_files.append(seg_wav)
            if i < len(scenes) - 1:
                seg_files.append(pause_wav)
                durations.append(dur + 0.22)
            else:
                durations.append(dur)

        concat_txt = tmp_dir / "audio_concat.txt"
        concat_txt.write_text("\n".join(f"file '{p.as_posix()}'" for p in seg_files), encoding="utf-8")
        full_voice = tmp_dir / "voice_combined.wav"
        run_cmd([
            "ffmpeg", "-y", "-f", "concat", "-safe", "0",
            "-i", str(concat_txt), "-c:a", "pcm_s16le", str(full_voice),
        ])
        return full_voice, durations
    except Exception as exc:
        print(f"[warn] edge-tts unavailable ({exc}); falling back to timed silent audio.")
        fallback_durs = [float(sc.get("duration") or max(3.0, len((sc.get("text") or "").split()) * 0.45)) for sc in scenes]
        total = sum(fallback_durs)
        silent_wav = tmp_dir / "voice_silent.wav"
        run_cmd([
            "ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
            "-t", f"{total:.3f}", str(silent_wav),
        ])
        return silent_wav, fallback_durs


def mix_bgm(voice_path: pathlib.Path, bgm_path: pathlib.Path, out_path: pathlib.Path, volume: float = 0.12) -> pathlib.Path:
    dur = ffprobe_duration(voice_path)
    fade_out_start = max(0.0, dur - 1.5)
    filter_complex = (
        f"[1:a]aresample=44100,volume={volume:.3f},"
        f"afade=t=in:st=0:d=0.8,afade=t=out:st={fade_out_start:.2f}:d=1.5[bgm];"
        f"[0:a]aresample=44100[vox];"
        f"[vox][bgm]amix=inputs=2:duration=first:dropout_transition=2[out]"
    )
    run_cmd([
        "ffmpeg", "-y",
        "-i", str(voice_path),
        "-stream_loop", "-1", "-i", str(bgm_path),
        "-filter_complex", filter_complex,
        "-map", "[out]",
        "-ar", "44100", "-ac", "2",
        str(out_path),
    ])
    return out_path


def allocate_durations_for_external_audio(scenes: List[Dict], total_dur: float) -> List[float]:
    """
    Sync scene durations proportionally to the real external audio duration.
    Honors explicit per-slide 'duration' as relative weights (scaled to match total_dur),
    or falls back to word-count weights if omitted.
    """
    weights: List[float] = []
    for sc in scenes:
        if sc.get("duration") is not None:
            try:
                weights.append(max(0.5, float(sc["duration"])))
                continue
            except (TypeError, ValueError):
                pass
        words = len((sc.get("text") or sc.get("headline") or "").split())
        weights.append(max(2.0, float(words)))
    total_w = sum(weights) or 1.0
    return [(w / total_w) * total_dur for w in weights]


def try_whisper_segments(voice_path: pathlib.Path) -> Optional[List[Tuple[float, float, str]]]:
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except ImportError:
        print("[warn] faster-whisper not installed; using scene-proportional timing.")
        return None
    print("Running faster-whisper (small) for external audio timestamps...")
    model = WhisperModel("small", device="cpu", compute_type="int8")
    segments, _ = model.transcribe(str(voice_path), language="fa")
    out = [(float(s.start), float(s.end), s.text.strip()) for s in segments if s.text.strip()]
    return out or None


def build_reel(job_name: str, use_whisper: bool = False, save_preview_dir: Optional[pathlib.Path] = None) -> pathlib.Path:
    root = pathlib.Path(__file__).resolve().parent
    job_dir = root / "jobs" / job_name
    job_json = job_dir / "job.json"
    if not job_json.is_file():
        raise FileNotFoundError(f"Job config not found: {job_json}")

    print(f"RTL engine: {'Pillow raqm (HarfBuzz/FriBidi native)' if HAS_RAQM else 'arabic-reshaper + python-bidi fallback'}")
    print(f"Font selected: {find_font(root, bold=True)} | Latin fallback: {find_font(root, bold=True, latin=True)}")

    config = json.loads(job_json.read_text(encoding="utf-8"))
    voice = config.get("voice") or "fa-IR-FaridNeural"
    voice_rate = config.get("voice_rate") or "+0%"
    footer = config.get("footer") or "jonoobyar.ir"
    fps = int(config.get("fps") or DEFAULT_FPS)
    stop_fps = max(4, min(fps, int(config.get("stop_motion_fps") or DEFAULT_STOP_MOTION_FPS)))
    motion_style = str(config.get("motion_style") or "stop_motion").strip().lower()
    scenes: List[Dict] = config.get("scenes") or []
    if not scenes:
        raise ValueError("job.json must contain a non-empty 'scenes' list.")

    print(f"Motion style: {motion_style} ({stop_fps} fps stepped cadence -> {fps} fps MP4)")

    raw_palette = config.get("palette") or {}
    palette = {k: hex_to_rgb(raw_palette.get(k, v), hex_to_rgb(v)) for k, v in DEFAULT_PALETTE.items()}
    scrim = build_vertical_scrim(palette["navy"])
    grain_bank = build_grain_bank(count=6) if motion_style != "smooth" else []

    dist_dir = root / "dist"
    dist_dir.mkdir(parents=True, exist_ok=True)
    out_mp4 = dist_dir / f"{job_name}.mp4"
    out_srt = dist_dir / f"{job_name}.srt"
    job_srt = job_dir / "subtitles.srt"

    slide_pool = collect_slides(job_dir)
    if slide_pool:
        print(f"Found {len(slide_pool)} user slide image(s) in {job_dir / 'slides'}.")
    else:
        print("No user slide images found; using full-bleed atmospheric Gulf gradient fallback.")

    if save_preview_dir:
        save_preview_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix=f"reel_{job_name}_") as td:
        tmp_dir = pathlib.Path(td)

        # 1. External audio priority (skip TTS completely if present!)
        ext_audio = resolve_external_audio(root, job_dir, config)
        srt_segments: List[Tuple[float, float, str]] = []

        if ext_audio:
            total_audio_dur = max(2.0, ffprobe_duration(ext_audio))
            print(f"Using external narration audio: {ext_audio.name} ({total_audio_dur:.2f}s) — skipping TTS.")
            voice_audio = ext_audio
            scene_durs = allocate_durations_for_external_audio(scenes, total_audio_dur)
            if use_whisper:
                w_segs = try_whisper_segments(ext_audio)
                if w_segs:
                    srt_segments = w_segs
        else:
            print(f"No external audio file found; generating Persian fallback voiceover via edge-tts ({voice})...")
            voice_audio, scene_durs = generate_scene_audio(scenes, voice=voice, rate=voice_rate, tmp_dir=tmp_dir)

        if not srt_segments:
            cursor = 0.0
            for sc, dur in zip(scenes, scene_durs):
                txt = (sc.get("text") or sc.get("headline") or "").strip()
                if txt:
                    srt_segments.append((cursor, cursor + dur, txt))
                cursor += dur

        write_srt(srt_segments, job_srt)
        shutil.copy2(job_srt, out_srt)
        print(f"Subtitles written to: {out_srt.relative_to(root)}")

        # Optional BGM mixing
        bgm_file = None
        for bgm_name in ("bgm.mp3", "bgm.wav"):
            cand = job_dir / bgm_name
            if cand.is_file():
                bgm_file = cand
                break
        final_audio = voice_audio
        if bgm_file and voice_audio:
            print(f"Mixing soft background music: {bgm_file.name}")
            mixed = tmp_dir / "audio_mixed.wav"
            final_audio = mix_bgm(voice_audio, bgm_file, mixed, volume=float(config.get("bgm_volume") or 0.12))

        # 2. Render tactile 12fps stop-motion frames + transitions
        frames_dir = tmp_dir / "frames"
        frames_dir.mkdir(parents=True, exist_ok=True)
        total_dur = sum(scene_durs)
        global_time = 0.0
        frame_counter = 0
        prev_scene_last_frame: Optional[Image.Image] = None
        trans_frames = 4 if motion_style != "smooth" else 0

        for idx, (sc, dur) in enumerate(zip(scenes, scene_durs)):
            photo = resolve_scene_image(job_dir, sc, idx, slide_pool)
            base_slide = build_photo_slide(photo) if photo else build_art_card(palette, idx)

            badge_text = (sc.get("badge") or f"صحنه {idx + 1} از {len(scenes)}").strip()
            sub_text = (sc.get("text") or sc.get("headline") or "").strip()
            accent_is_gold = (idx % 2 == 0)
            pattern = sc.get("camera") or CAMERA_PATTERNS[idx % len(CAMERA_PATTERNS)]

            static_chrome = build_static_chrome(root, palette, scrim, badge_text, footer, accent_is_gold)
            sub_sprite, sub_w, _ = build_subtitle_card_sprite(root, palette, sub_text, accent_is_gold)

            steps = max(8, int(round(dur * stop_fps)))
            step_dur = dur / steps
            last_raw_frame: Optional[Image.Image] = None

            for s in range(steps):
                t = s / max(1, steps - 1)
                progress = (global_time + (s + 0.5) * step_dur) / max(0.1, total_dur)

                cam_frame = render_camera_frame(base_slide, pattern, t, s, motion_style, idx)

                # Tactile paper-cut slide-in wipe between scenes
                if idx > 0 and prev_scene_last_frame is not None and s < trans_frames:
                    cam_frame = apply_paper_transition(prev_scene_last_frame, cam_frame, s, trans_frames)

                last_raw_frame = cam_frame
                composed = cam_frame.convert("RGBA")

                # Subtle flickering paper grain overlay
                if grain_bank:
                    composed = Image.alpha_composite(composed, grain_bank[(frame_counter // 2) % len(grain_bank)])

                # Top badge + bottom scrim + footer domain
                composed = Image.alpha_composite(composed, static_chrome)

                # Animated stepped caption entrance (pops/slides up cleanly over first 4 steps)
                if sub_sprite is not None:
                    ent = min(1.0, (s + 1) / 4.0) if motion_style != "smooth" else min(1.0, (s + 1) / 6.0)
                    eased_ent = 1.0 - (1.0 - ent) ** 2
                    slide_offset_y = int((1.0 - eased_ent) * 38)
                    spr = apply_alpha_multiplier(sub_sprite, eased_ent)
                    sx = (WIDTH - sub_w) // 2
                    sy = 1640 - (sub_sprite.height - 12) + slide_offset_y
                    composed.alpha_composite(spr, (sx, sy))

                # Smoothly advancing progress bar
                draw_progress_bar(composed, palette, progress)

                final_rgb = composed.convert("RGB")
                frame_path = frames_dir / f"f_{frame_counter:05d}.jpg"
                final_rgb.save(frame_path, format="JPEG", quality=92)
                if save_preview_dir and s == steps // 2:
                    final_rgb.save(save_preview_dir / f"preview_slide_{idx + 1:02d}.png", format="PNG")
                frame_counter += 1

            prev_scene_last_frame = last_raw_frame
            global_time += dur

        # 3. Export stepped 12fps frames inside a 30fps H.264/AAC Instagram-compatible MP4
        print(f"Encoding {frame_counter} stop-motion frames ({stop_fps} fps -> {fps} fps) to {out_mp4.name}...")
        cmd = [
            "ffmpeg", "-y",
            "-framerate", str(stop_fps),
            "-i", str(frames_dir / "f_%05d.jpg"),
            "-i", str(final_audio),
            "-c:v", "libx264",
            "-preset", "medium",
            "-crf", "20",
            "-r", str(fps),
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-b:a", "128k",
            "-ar", "44100",
            "-shortest",
            "-movflags", "+faststart",
            str(out_mp4),
        ]
        run_cmd(cmd)

    print(f"Done! Output ready: {out_mp4.relative_to(root)}")
    return out_mp4


def main() -> None:
    parser = argparse.ArgumentParser(description="Build 9:16 Persian stop-motion Instagram Reel (v3).")
    parser.add_argument("--job", default=None, help="Job folder name inside jobs/")
    parser.add_argument("--use-whisper", action="store_true", help="Use faster-whisper for external audio SRT timing")
    parser.add_argument("--save-previews", default=None, help="Optional directory to save mid-scene PNG preview frames")
    args = parser.parse_args()

    root = pathlib.Path(__file__).resolve().parent
    job_name = find_job_name(root, args.job)
    preview_dir = pathlib.Path(args.save_previews) if args.save_previews else None
    build_reel(job_name=job_name, use_whisper=args.use_whisper, save_preview_dir=preview_dir)


if __name__ == "__main__":
    main()
