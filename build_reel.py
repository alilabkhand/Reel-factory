#!/usr/bin/env python3
"""
reel-factory / build_reel.py
Build a vertical 9:16 (1080x1920) stop-motion Instagram Reel with:
- Clean Persian subtitles rendered via Pillow + arabic-reshaper + python-bidi (never raw FFmpeg drawtext)
- Auto-generated artistic cards in the Jonoob-Yar palette when no slide photos are uploaded
- Voiceover via custom voice.wav/voice.mp3 or automatic Persian edge-tts (+ optional soft bgm.mp3 mix)
- Stop-motion cadence (default 8 fps motion steps inside 24 fps H.264/AAC MP4)
- Bottom progress bar and clean jonoobyar.ir signature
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
import sys
import tempfile
from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

# Optional RTL shaping libraries (installed in GitHub Actions)
try:
    import arabic_reshaper  # type: ignore
    from bidi.algorithm import get_display  # type: ignore

    HAS_RTL_LIBS = True
except ImportError:
    arabic_reshaper = None
    get_display = None
    HAS_RTL_LIBS = False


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


def shape_fa(text: str) -> str:
    """Shape Persian/Arabic glyphs and apply BiDi ordering for Pillow rendering."""
    if not text:
        return ""
    if HAS_RTL_LIBS and arabic_reshaper and get_display:
        reshaped = arabic_reshaper.reshape(text)
        return get_display(reshaped)
    return text


def find_font(root: pathlib.Path, bold: bool = True) -> Optional[pathlib.Path]:
    candidates: List[pathlib.Path] = []
    if bold:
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


def load_font(root: pathlib.Path, size: int, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    font_path = find_font(root, bold=bold)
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
    """Wrap logical-order Persian text before reshaping each line."""
    words = text.strip().split()
    if not words:
        return []
    lines: List[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        shaped = shape_fa(candidate)
        bbox = draw.textbbox((0, 0), shaped, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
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


def build_art_card(
    root: pathlib.Path,
    palette: Dict[str, Tuple[int, int, int]],
    scene: Dict,
    job_title: str,
    scene_idx: int,
    total_scenes: int,
) -> Image.Image:
    """Create a rich, paper-cut editorial slide card in the Jonoob-Yar palette."""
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
    overlay = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # Subtle glowing orb behind headline
    orb = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    orb_draw = ImageDraw.Draw(orb)
    cx = WIDTH // 2 + (scene_idx % 2 * 140 - 70)
    cy = 680
    orb_draw.ellipse((cx - 340, cy - 340, cx + 340, cy + 340), fill=(*accent1, 52))
    orb_draw.ellipse((WIDTH - 360, 260, WIDTH + 120, 740), fill=(*accent2, 42))
    orb = orb.filter(ImageFilter.GaussianBlur(70))
    img = Image.alpha_composite(img, orb)

    # Subtle paper-cut Persian Gulf wave silhouettes
    rng = random.Random(101 + scene_idx * 17)
    for _ in range(28):
        dx = rng.randint(40, WIDTH - 40)
        dy = rng.randint(80, HEIGHT - 320)
        rad = rng.randint(2, 5)
        draw.ellipse((dx - rad, dy - rad, dx + rad, dy + rad), fill=(*cream, rng.randint(18, 45)))

    wave_layers = [
        (1320, 42, (*teal, 55)),
        (1400, 34, (*palm, 85)),
        (1485, 28, (*navy, 145)),
    ]
    for base_y, amp, color in wave_layers:
        pts = [(0, HEIGHT)]
        phase = scene_idx * 0.9
        for x in range(0, WIDTH + 40, 30):
            y = base_y + math.sin(x / 160.0 + phase) * amp
            pts.append((x, int(y)))
        pts.append((WIDTH, HEIGHT))
        draw.polygon(pts, fill=color)

    img = Image.alpha_composite(img, overlay)
    draw = ImageDraw.Draw(img)

    # Top safe badge (scene counter + brand tag)
    badge_text = scene.get("badge") or f"صحنه {scene_idx + 1} از {total_scenes}"
    font_badge = load_font(root, 34, bold=True)
    shaped_badge = shape_fa(badge_text)
    bb = draw.textbbox((0, 0), shaped_badge, font=font_badge)
    bw, bh = bb[2] - bb[0], bb[3] - bb[1]
    bx1 = (WIDTH - (bw + 68)) // 2
    by1 = 210
    bx2 = bx1 + bw + 68
    by2 = by1 + bh + 34
    draw.rounded_rectangle((bx1, by1, bx2, by2), radius=36, fill=(*accent2, 230), outline=(*cream, 180), width=2)
    draw.text((bx1 + 34, by1 + 14), shaped_badge, font=font_badge, fill=navy)

    # Central framed cream editorial card (paper-cut style)
    card_x1, card_y1, card_x2, card_y2 = 96, 360, WIDTH - 96, 1140
    # Hard offset gold shadow
    draw.rounded_rectangle(
        (card_x1 + 16, card_y1 + 18, card_x2 + 16, card_y2 + 18),
        radius=44,
        fill=(*gold, 215),
    )
    draw.rounded_rectangle(
        (card_x1, card_y1, card_x2, card_y2),
        radius=44,
        fill=(*cream, 248),
        outline=(*navy, 255),
        width=5,
    )

    # Decorative top accent strip inside card
    draw.rounded_rectangle(
        (card_x1 + 60, card_y1 + 54, card_x2 - 60, card_y1 + 70),
        radius=8,
        fill=(*teal, 255),
    )

    # Project eyebrow
    font_eyebrow = load_font(root, 36, bold=False)
    eyebrow = shape_fa(job_title)
    eb = draw.textbbox((0, 0), eyebrow, font=font_eyebrow)
    draw.text(((WIDTH - (eb[2] - eb[0])) // 2, card_y1 + 115), eyebrow, font=font_eyebrow, fill=palm)

    # Big headline
    headline = (scene.get("headline") or scene.get("title") or job_title).strip()
    font_head = load_font(root, 78, bold=True)
    head_lines = wrap_persian_text(draw, headline, font_head, max_width=(card_x2 - card_x1 - 110))
    line_gap = 28
    total_h = len(head_lines) * 96 + max(0, len(head_lines) - 1) * line_gap
    start_y = card_y1 + 250 + max(0, (360 - total_h) // 2)
    for line in head_lines[:3]:
        sline = shape_fa(line)
        lb = draw.textbbox((0, 0), sline, font=font_head)
        draw.text(((WIDTH - (lb[2] - lb[0])) // 2, start_y), sline, font=font_head, fill=navy)
        start_y += 96 + line_gap

    # Bottom mini accent label
    chip = (scene.get("tag") or "دریایار جنوب‌یار").strip()
    font_chip = load_font(root, 30, bold=True)
    schip = shape_fa(chip)
    cb = draw.textbbox((0, 0), schip, font=font_chip)
    cw, ch = cb[2] - cb[0], cb[3] - cb[1]
    cx1 = (WIDTH - (cw + 54)) // 2
    cy1 = card_y2 - 112
    draw.rounded_rectangle((cx1, cy1, cx1 + cw + 54, cy1 + ch + 28), radius=24, fill=navy)
    draw.text((cx1 + 27, cy1 + 12), schip, font=font_chip, fill=gold)

    return img.convert("RGB")


def build_photo_slide(
    root: pathlib.Path,
    photo_path: pathlib.Path,
    palette: Dict[str, Tuple[int, int, int]],
    scene: Dict,
    scene_idx: int,
    total_scenes: int,
) -> Image.Image:
    """Place a user-uploaded photo cleanly into a 9:16 Jonoob-Yar frame."""
    navy = palette["navy"]
    gold = palette["gold"]
    teal = palette["teal"]
    cream = palette["cream"]

    with Image.open(photo_path) as raw:
        raw = ImageOps.exif_transpose(raw).convert("RGB")
        # Full blurred background for seamless 9:16 fill
        bg = ImageOps.fit(raw, (WIDTH, HEIGHT), method=Image.Resampling.LANCZOS)
        bg = bg.filter(ImageFilter.GaussianBlur(26)).convert("RGBA")
        dark_tint = Image.new("RGBA", (WIDTH, HEIGHT), (*navy, 125))
        canvas = Image.alpha_composite(bg, dark_tint)

        # Sharp framed foreground
        frame_w, frame_h = 920, 1080
        fx1 = (WIDTH - frame_w) // 2
        fy1 = 220
        draw = ImageDraw.Draw(canvas)
        draw.rounded_rectangle((fx1 + 14, fy1 + 16, fx1 + frame_w + 14, fy1 + frame_h + 16), radius=38, fill=(*gold, 210))
        draw.rounded_rectangle((fx1 - 6, fy1 - 6, fx1 + frame_w + 6, fy1 + frame_h + 6), radius=38, fill=cream)

        fg = ImageOps.fit(raw, (frame_w, frame_h), method=Image.Resampling.LANCZOS)
        mask = Image.new("L", (frame_w, frame_h), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, frame_w, frame_h), radius=34, fill=255)
        canvas.paste(fg, (fx1, fy1), mask)

        # Scene counter pill
        badge_text = scene.get("badge") or f"{scene_idx + 1} / {total_scenes}"
        font_badge = load_font(root, 32, bold=True)
        sbadge = shape_fa(badge_text)
        bb = draw.textbbox((0, 0), sbadge, font=font_badge)
        bw, bh = bb[2] - bb[0], bb[3] - bb[1]
        bx1 = (WIDTH - (bw + 54)) // 2
        by1 = 128
        draw.rounded_rectangle((bx1, by1, bx1 + bw + 54, by1 + bh + 26), radius=30, fill=(*teal, 235))
        draw.text((bx1 + 27, by1 + 11), sbadge, font=font_badge, fill=navy)

    return canvas.convert("RGB")


def render_overlay_frame(
    root: pathlib.Path,
    palette: Dict[str, Tuple[int, int, int]],
    subtitle_text: str,
    progress: float,
    footer: str,
) -> Image.Image:
    """Create a transparent 1080x1920 overlay with crisp Persian subtitles, progress bar & footer."""
    navy = palette["navy"]
    gold = palette["gold"]
    teal = palette["teal"]
    cream = palette["cream"]

    overlay = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # Subtitle card safely above Instagram bottom UI
    if subtitle_text.strip():
        font_sub = load_font(root, 46, bold=True)
        lines = wrap_persian_text(draw, subtitle_text, font_sub, max_width=860)
        line_h = 68
        pad_x = 46
        pad_y = 32
        max_lw = 0
        shaped_lines = []
        for ln in lines[:3]:
            sln = shape_fa(ln)
            bbox = draw.textbbox((0, 0), sln, font=font_sub)
            max_lw = max(max_lw, bbox[2] - bbox[0])
            shaped_lines.append((sln, bbox[2] - bbox[0]))

        box_w = min(960, max_lw + pad_x * 2)
        box_h = len(shaped_lines) * line_h + pad_y * 2
        bx1 = (WIDTH - box_w) // 2
        by2 = 1560
        by1 = by2 - box_h
        bx2 = bx1 + box_w

        # Soft shadow
        draw.rounded_rectangle((bx1 + 6, by1 + 8, bx2 + 6, by2 + 8), radius=30, fill=(0, 0, 0, 120))
        # High-contrast navy card with gold border
        draw.rounded_rectangle((bx1, by1, bx2, by2), radius=30, fill=(*navy, 232), outline=(*gold, 240), width=4)

        ty = by1 + pad_y - 4
        for sln, lw in shaped_lines:
            draw.text(((WIDTH - lw) // 2, ty), sln, font=font_sub, fill=cream)
            ty += line_h

    # Bottom progress bar (gold -> teal)
    bar_x1, bar_x2 = 90, WIDTH - 90
    bar_y1, bar_y2 = 1660, 1676
    draw.rounded_rectangle((bar_x1, bar_y1, bar_x2, bar_y2), radius=8, fill=(*cream, 85))
    prog = max(0.02, min(1.0, progress))
    fill_x2 = int(bar_x1 + (bar_x2 - bar_x1) * prog)
    fill_color = gold if prog < 0.5 else teal
    draw.rounded_rectangle((bar_x1, bar_y1, fill_x2, bar_y2), radius=8, fill=(*fill_color, 255))

    # Brand signature
    if footer.strip():
        font_foot = load_font(root, 32, bold=True)
        sf = footer.strip()
        fb = draw.textbbox((0, 0), sf, font=font_foot)
        fw = fb[2] - fb[0]
        draw.text(((WIDTH - fw) // 2, 1696), sf, font=font_foot, fill=(*cream, 225))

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
    """Apply subtle stop-motion zoom/drift quantized to ~8 fps for a tactile look."""
    t = step_idx / max(1, total_steps - 1)
    # Soft zoom (1.0 -> 1.055 or reverse)
    scale = (1.0 + 0.055 * t) if zoom_in else (1.055 - 0.055 * t)
    # Slight organic stop-motion micro-tilt/jitter on first steps
    tilt = math.sin(step_idx * 1.35) * 0.45 if step_idx < total_steps else 0.0

    nw, nh = int(WIDTH * scale), int(HEIGHT * scale)
    zoomed = base_slide.resize((nw, nh), Image.Resampling.BILINEAR)
    left = (nw - WIDTH) // 2 + int(math.sin(t * math.pi) * (8 if zoom_in else -8))
    top = (nh - HEIGHT) // 2
    left = max(0, min(nw - WIDTH, left))
    top = max(0, min(nh - HEIGHT, top))
    cropped = zoomed.crop((left, top, left + WIDTH, top + HEIGHT))

    if abs(tilt) > 0.15:
        cropped = cropped.rotate(tilt, resample=Image.Resampling.BILINEAR, expand=False)

    return Image.alpha_composite(cropped.convert("RGBA"), overlay).convert("RGB")


def build_reel(job_name: str, use_whisper: bool = False) -> pathlib.Path:
    root = pathlib.Path(__file__).resolve().parent
    job_dir = root / "jobs" / job_name
    job_json = job_dir / "job.json"
    if not job_json.is_file():
        raise FileNotFoundError(f"Job config not found: {job_json}")

    config = json.loads(job_json.read_text(encoding="utf-8"))
    title = config.get("title") or job_name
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

    dist_dir = root / "dist"
    dist_dir.mkdir(parents=True, exist_ok=True)
    out_mp4 = dist_dir / f"{job_name}.mp4"
    out_srt = dist_dir / f"{job_name}.srt"
    job_srt = job_dir / "subtitles.srt"

    slide_pool = collect_slides(job_dir)
    if slide_pool:
        print(f"Found {len(slide_pool)} user slide image(s) in {job_dir / 'slides'}.")
    else:
        print("No user slide images found; auto-generating Jonoob-Yar editorial cards.")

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
                base_slide = build_photo_slide(root, photo, palette, sc, idx, len(scenes))
            else:
                base_slide = build_art_card(root, palette, sc, title, idx, len(scenes))

            sub_text = (sc.get("text") or "").strip()
            steps = max(4, int(round(dur * stop_fps)))
            step_dur = dur / steps
            zoom_in = (idx % 2 == 0)

            for s in range(steps):
                progress = (global_time + (s + 0.5) * step_dur) / max(0.1, total_dur)
                overlay = render_overlay_frame(root, palette, sub_text, progress, footer)
                frame = make_stop_motion_frame(base_slide, overlay, s, steps, zoom_in=zoom_in)
                frame_path = frames_dir / f"f_{frame_counter:05d}.jpg"
                frame.save(frame_path, format="JPEG", quality=92)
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
    args = parser.parse_args()

    root = pathlib.Path(__file__).resolve().parent
    job_name = find_job_name(root, args.job)
    build_reel(job_name=job_name, use_whisper=args.use_whisper)


if __name__ == "__main__":
    main()
