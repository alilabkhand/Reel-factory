#!/usr/bin/env python3
"""
reel-factory / build_reel.py
Build a vertical 9:16 (1080x1920) stop-motion Instagram Reel with:
- Clean, properly shaped Persian RTL text via Pillow + HarfBuzz/raqm when available
  (falling back to arabic-reshaper + python-bidi ONLY when raqm is absent — zero double-bidi!)
- Full-bleed 9:16 artwork slides with subtle Ken Burns zoom/pan & stop-motion cadence
- Sleek dark navy (#13293D) bottom scrim, translucent subtitle pill with amber/teal accent,
  thin progress bar, minimal top topic pill, and clean jonoobyar.ir signature
- Voiceover via custom voice.wav/voice.mp3 or automatic Persian edge-tts (+ optional soft bgm.mp3 mix)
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

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps, features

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
DEFAULT_FPS = 24
DEFAULT_STOP_MOTION_FPS = 8
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".jfif", ".webp")

DEFAULT_PALETTE = {
    "navy": "#13293D",
    "gold": "#F4A226",
    "teal": "#00A896",
    "palm": "#0F5C4D",
    "cream": "#FAF6EE",
}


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
    - If Pillow has raqm (HarfBuzz/FriBidi), pass raw UTF-8 text directly with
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
    """
    Create a sleek translucent dark navy gradient scrim:
    - Very light vignette at the top (so a tiny pill badge stays crisp)
    - Smooth rich navy gradient at the bottom (behind subtitle bar & progress bar)
    - Completely transparent center so the paper-cut illustration shines!
    """
    alpha_mask = Image.new("L", (1, HEIGHT), 0)
    for y in range(HEIGHT):
        a = 0
        # Top gentle vignette (y: 0 -> 260)
        if y < 260:
            t = 1.0 - (y / 260.0)
            a = int(105 * (t ** 1.6))
        # Bottom sleek scrim (y: 1120 -> 1920)
        elif y > 1120:
            t = (y - 1120) / float(HEIGHT - 1120)
            a = int(218 * (t ** 1.35))
        alpha_mask.putpixel((0, y), a)
    alpha_full = alpha_mask.resize((WIDTH, HEIGHT), Image.Resampling.NEAREST)
    scrim = Image.new("RGBA", (WIDTH, HEIGHT), (*navy, 0))
    scrim.putalpha(alpha_full)
    return scrim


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

    img = make_gradient_bg(WIDTH, HEIGHT, top_c, bot_c).convert("RGBA")
    orb = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    orb_draw = ImageDraw.Draw(orb)
    cx = WIDTH // 2 + (scene_idx % 2 * 140 - 70)
    cy = 720
    orb_draw.ellipse((cx - 340, cy - 340, cx + 340, cy + 340), fill=(*accent1, 68))
    orb_draw.ellipse((WIDTH - 360, 260, WIDTH + 120, 740), fill=(*accent2, 50))
    orb = orb.filter(ImageFilter.GaussianBlur(75))
    img = Image.alpha_composite(img, orb)

    overlay = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    rng = random.Random(101 + scene_idx * 17)
    for _ in range(32):
        dx = rng.randint(40, WIDTH - 40)
        dy = rng.randint(80, HEIGHT - 320)
        rad = rng.randint(2, 5)
        draw.ellipse((dx - rad, dy - rad, dx + rad, dy + rad), fill=(*cream, rng.randint(22, 55)))

    wave_layers = [
        (1240, 48, (*teal, 75)),
        (1350, 38, (*palm, 110)),
        (1465, 30, (*navy, 175)),
    ]
    for base_y, amp, color in wave_layers:
        pts = [(0, HEIGHT)]
        phase = scene_idx * 0.9
        for x in range(0, WIDTH + 40, 30):
            y = base_y + math.sin(x / 155.0 + phase) * amp
            pts.append((x, int(y)))
        pts.append((WIDTH, HEIGHT))
        draw.polygon(pts, fill=color)

    return Image.alpha_composite(img, overlay).convert("RGB")


def trim_uniform_border(img: Image.Image, max_pct: float = 0.06) -> Image.Image:
    """Trim thin cream/white outer frame borders if present so artwork renders truly full-bleed."""
    w, h = img.size
    corner = img.getpixel((4, 4))
    # Only auto-trim when the outer corners look like a light paper border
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
    """Render user-supplied artwork full-bleed at 1080x1920 with smooth cover crop."""
    with Image.open(photo_path) as raw:
        raw = ImageOps.exif_transpose(raw).convert("RGB")
        trimmed = trim_uniform_border(raw)
        # Slightly oversized canvas (1.06x) gives Ken Burns zoom/pan headroom with zero black edges
        base_w = int(WIDTH * 1.06)
        base_h = int(HEIGHT * 1.06)
        full_bleed = ImageOps.fit(trimmed, (base_w, base_h), method=Image.Resampling.LANCZOS)
        return full_bleed


def render_overlay_frame(
    root: pathlib.Path,
    palette: Dict[str, Tuple[int, int, int]],
    scrim: Image.Image,
    badge_text: str,
    subtitle_text: str,
    progress: float,
    footer: str,
    accent_is_gold: bool = True,
) -> Image.Image:
    """Create a sleek transparent 1080x1920 overlay:
    - Minimal top topic pill (keeps artwork wide open)
    - Translucent dark navy scrim at bottom
    - Clean subtitle pill with gold/teal accent line
    - Subtle thin progress bar & minimal jonoobyar.ir tag
    """
    navy = palette["navy"]
    gold = palette["gold"]
    teal = palette["teal"]
    cream = palette["cream"]
    accent = gold if accent_is_gold else teal

    overlay = scrim.copy()
    draw = ImageDraw.Draw(overlay)

    # 1. Minimal top topic pill (clean, small, leaves paper-cut art unobstructed)
    if badge_text.strip():
        font_badge = load_font(root, 30, bold=True)
        bw, bh = measure_text(draw, badge_text, font_badge, is_rtl=True)
        pad_x, pad_y = 34, 16
        pill_w = bw + pad_x * 2
        pill_h = bh + pad_y * 2 + 4
        px1 = (WIDTH - pill_w) // 2
        py1 = 104
        px2 = px1 + pill_w
        py2 = py1 + pill_h
        draw.rounded_rectangle(
            (px1, py1, px2, py2),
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

    # 2. Clean dark translucent bottom subtitle pill/bar
    if subtitle_text.strip():
        font_sub = load_font(root, 44, bold=True)
        lines = wrap_persian_text(draw, subtitle_text, font_sub, max_width=820)[:3]
        line_h = 66
        pad_x = 58
        pad_y = 28
        line_widths = [measure_text(draw, ln, font_sub, is_rtl=True)[0] for ln in lines]
        max_lw = max(line_widths) if line_widths else 0

        box_w = min(990, max(560, max_lw + pad_x * 2 + 24))
        box_h = len(lines) * line_h + pad_y * 2
        bx1 = (WIDTH - box_w) // 2
        by2 = 1640
        by1 = by2 - box_h
        bx2 = bx1 + box_w

        # Soft drop shadow
        draw.rounded_rectangle(
            (bx1 + 2, by1 + 8, bx2 + 2, by2 + 8),
            radius=28,
            fill=(0, 0, 0, 110),
        )
        # Sleek translucent dark navy pill
        draw.rounded_rectangle(
            (bx1, by1, bx2, by2),
            radius=28,
            fill=(*navy, 212),
            outline=(*cream, 68),
            width=2,
        )
        # Warm amber or turquoise right-side accent bar (RTL reading start)
        bar_w = 8
        draw.rounded_rectangle(
            (bx2 - 20, by1 + 26, bx2 - 20 + bar_w, by2 - 26),
            radius=4,
            fill=(*accent, 255),
        )

        # Render each Persian line centered cleanly inside pill
        ty = by1 + pad_y + line_h // 2 - 2
        for ln in lines:
            draw_text_line(
                draw,
                (WIDTH // 2, ty),
                ln,
                font=font_sub,
                fill=cream,
                is_rtl=True,
                anchor="mm",
            )
            ty += line_h

    # 3. Thin progress bar (gold -> teal)
    bar_x1, bar_x2 = 110, WIDTH - 110
    bar_y1, bar_y2 = 1698, 1708
    draw.rounded_rectangle((bar_x1, bar_y1, bar_x2, bar_y2), radius=5, fill=(*cream, 78))
    prog = max(0.03, min(1.0, progress))
    fill_x2 = int(bar_x1 + (bar_x2 - bar_x1) * prog)
    fill_color = gold if prog < 0.55 else teal
    draw.rounded_rectangle((bar_x1, bar_y1, fill_x2, bar_y2), radius=5, fill=(*fill_color, 255))

    # 4. Minimal brand domain signature (always LTR so dots never jump)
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

    return overlay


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
    """Generate per-scene Persian voiceover via edge-tts and concatenate with short pauses."""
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


def allocate_durations_for_custom_voice(scenes: List[Dict], total_dur: float) -> List[float]:
    weights = []
    for sc in scenes:
        if sc.get("duration"):
            weights.append(max(0.5, float(sc["duration"])))
        else:
            words = len((sc.get("text") or "").split())
            weights.append(max(2.0, float(words)))
    total_w = sum(weights) or 1.0
    return [(w / total_w) * total_dur for w in weights]


def try_whisper_segments(voice_path: pathlib.Path) -> Optional[List[Tuple[float, float, str]]]:
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except ImportError:
        print("[warn] faster-whisper not installed; using scene-proportional timing.")
        return None
    print("Running faster-whisper (small) for custom voice timestamps...")
    model = WhisperModel("small", device="cpu", compute_type="int8")
    segments, _ = model.transcribe(str(voice_path), language="fa")
    out = [(float(s.start), float(s.end), s.text.strip()) for s in segments if s.text.strip()]
    return out or None


def make_stop_motion_frame(
    base_slide: Image.Image,
    overlay: Image.Image,
    step_idx: int,
    total_steps: int,
    zoom_in: bool = True,
) -> Image.Image:
    """Apply smooth Ken Burns zoom/pan quantized to ~8 fps for a tactile stop-motion cadence."""
    t = step_idx / max(1, total_steps - 1)
    # Keep full-bleed cover scale >= 1.0 at all times
    bw, bh = base_slide.size
    zoom_factor = (1.0 + 0.05 * t) if zoom_in else (1.05 - 0.05 * t)
    nw = max(WIDTH, int(WIDTH * zoom_factor))
    nh = max(HEIGHT, int(HEIGHT * zoom_factor))

    if bw >= nw and bh >= nh:
        # Smooth crop window inside oversized base slide
        crop_w = int(bw / zoom_factor)
        crop_h = int(bh / zoom_factor)
        crop_w = max(WIDTH // 2, min(bw, crop_w))
        crop_h = max(HEIGHT // 2, min(bh, crop_h))
        max_dx = max(0, bw - crop_w)
        max_dy = max(0, bh - crop_h)
        pan_x = int(max_dx * (0.25 + 0.5 * (t if zoom_in else 1.0 - t)))
        pan_y = int(max_dy * (0.5 + 0.25 * math.sin(t * math.pi)))
        cropped = base_slide.crop((pan_x, pan_y, pan_x + crop_w, pan_y + crop_h))
        frame_rgb = cropped.resize((WIDTH, HEIGHT), Image.Resampling.BILINEAR)
    else:
        zoomed = base_slide.resize((nw, nh), Image.Resampling.BILINEAR)
        left = (nw - WIDTH) // 2 + int(math.sin(t * math.pi) * (8 if zoom_in else -8))
        top = (nh - HEIGHT) // 2
        left = max(0, min(nw - WIDTH, left))
        top = max(0, min(nh - HEIGHT, top))
        frame_rgb = zoomed.crop((left, top, left + WIDTH, top + HEIGHT))

    return Image.alpha_composite(frame_rgb.convert("RGBA"), overlay).convert("RGB")


def build_reel(job_name: str, use_whisper: bool = False, save_preview_dir: Optional[pathlib.Path] = None) -> pathlib.Path:
    root = pathlib.Path(__file__).resolve().parent
    job_dir = root / "jobs" / job_name
    job_json = job_dir / "job.json"
    if not job_json.is_file():
        raise FileNotFoundError(f"Job config not found: {job_json}")

    print(f"RTL engine: {'Pillow raqm (HarfBuzz/FriBidi native)' if HAS_RAQM else 'arabic-reshaper + python-bidi fallback'}")
    font_path = find_font(root, bold=True)
    print(f"Font selected: {font_path}")

    config = json.loads(job_json.read_text(encoding="utf-8"))
    voice = config.get("voice") or "fa-IR-FaridNeural"
    voice_rate = config.get("voice_rate") or "+0%"
    footer = config.get("footer") or "jonoobyar.ir"
    fps = int(config.get("fps") or DEFAULT_FPS)
    stop_fps = max(2, min(fps, int(config.get("stop_motion_fps") or DEFAULT_STOP_MOTION_FPS)))
    scenes: List[Dict] = config.get("scenes") or []
    if not scenes:
        raise ValueError("job.json must contain a non-empty 'scenes' list.")

    raw_palette = config.get("palette") or {}
    palette = {k: hex_to_rgb(raw_palette.get(k, v), hex_to_rgb(v)) for k, v in DEFAULT_PALETTE.items()}
    scrim = build_vertical_scrim(palette["navy"])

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

        # 1. Voiceover resolution
        custom_voice = None
        for cand_name in ("voice.wav", "voice.mp3", "voice.m4a"):
            cand = job_dir / cand_name
            if cand.is_file():
                custom_voice = cand
                break

        srt_segments: List[Tuple[float, float, str]] = []
        if custom_voice:
            print(f"Using custom voiceover: {custom_voice.name}")
            voice_audio = custom_voice
            total_audio_dur = max(2.0, ffprobe_duration(custom_voice))
            scene_durs = allocate_durations_for_custom_voice(scenes, total_audio_dur)
            if use_whisper:
                w_segs = try_whisper_segments(custom_voice)
                if w_segs:
                    srt_segments = w_segs
        else:
            print(f"Generating Persian voiceover via edge-tts ({voice})...")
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

        # 2. Generate stop-motion frames (quantized at stop_fps)
        frames_dir = tmp_dir / "frames"
        frames_dir.mkdir(parents=True, exist_ok=True)
        total_dur = sum(scene_durs)
        global_time = 0.0
        frame_counter = 0

        for idx, (sc, dur) in enumerate(zip(scenes, scene_durs)):
            photo = resolve_scene_image(job_dir, sc, idx, slide_pool)
            if photo:
                base_slide = build_photo_slide(photo)
            else:
                base_slide = build_art_card(palette, idx)

            badge_text = (sc.get("badge") or f"صحنه {idx + 1} از {len(scenes)}").strip()
            sub_text = (sc.get("text") or sc.get("headline") or "").strip()
            steps = max(4, int(round(dur * stop_fps)))
            step_dur = dur / steps
            zoom_in = (idx % 2 == 0)
            accent_is_gold = (idx % 2 == 0)

            for s in range(steps):
                progress = (global_time + (s + 0.5) * step_dur) / max(0.1, total_dur)
                overlay = render_overlay_frame(
                    root=root,
                    palette=palette,
                    scrim=scrim,
                    badge_text=badge_text,
                    subtitle_text=sub_text,
                    progress=progress,
                    footer=footer,
                    accent_is_gold=accent_is_gold,
                )
                frame = make_stop_motion_frame(base_slide, overlay, s, steps, zoom_in=zoom_in)
                frame_path = frames_dir / f"f_{frame_counter:05d}.jpg"
                frame.save(frame_path, format="JPEG", quality=92)
                if save_preview_dir and s == steps // 2:
                    frame.save(save_preview_dir / f"preview_slide_{idx + 1:02d}.png", format="PNG")
                frame_counter += 1

            global_time += dur

        # 3. Encode final 9:16 H.264/AAC MP4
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
    parser = argparse.ArgumentParser(description="Build 9:16 Persian stop-motion Instagram Reel.")
    parser.add_argument("--job", default=None, help="Job folder name inside jobs/")
    parser.add_argument("--use-whisper", action="store_true", help="Use faster-whisper for custom voiceover SRT timing")
    parser.add_argument("--save-previews", default=None, help="Optional directory to save mid-scene PNG preview frames")
    args = parser.parse_args()

    root = pathlib.Path(__file__).resolve().parent
    job_name = find_job_name(root, args.job)
    preview_dir = pathlib.Path(args.save_previews) if args.save_previews else None
    build_reel(job_name=job_name, use_whisper=args.use_whisper, save_preview_dir=preview_dir)


if __name__ == "__main__":
    main()
