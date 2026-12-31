# -*- coding: utf-8 -*-
"""
Anchor Aadhya — Documentary (10+ Min) & Companion Short Publisher
1. Reads next job from queue/pending_jobs.json.
2. Downloads 40-50+ Catbox images and removes Google Flow corner watermark via OpenCV inpainting (ZERO cropping).
3. Synthesizes natural female Hindi voiceover per segment (hi-IN-SwaraNeural + studio EQ).
4. Applies script-driven animations: varied camera motion (zoom-in, zoom-out, pan-left, pan-right),
   cinematic vignette, smooth fades, and animated documentary callout badges for key facts/numbers.
5. Uploads 10+ min 1080p documentary to YouTube, then renders & uploads a 9:16 companion Short
   with the main video URL in both description and pinned/author comment.
6. Auto-deletes all temporary video/audio/image files after upload.
"""

import os
import re
import sys
import json
import hashlib
import asyncio
import shutil
import subprocess
from datetime import datetime, timezone
import numpy as np
import cv2
import requests
import edge_tts
from PIL import Image, ImageDraw, ImageFont

from youtube_uploader import upload_direct_video

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
QUEUE_DIR = os.path.join(BASE_DIR, "queue")
PENDING_FILE = os.path.join(QUEUE_DIR, "pending_jobs.json")
COMPLETED_FILE = os.path.join(QUEUE_DIR, "completed_jobs.json")
WORK_DIR = os.path.join(BASE_DIR, "work")
BGM_PATH = os.path.join(BASE_DIR, "assets", "bgm.mp3")

VOICE_NAME = "hi-IN-SwaraNeural"


def run_cmd(cmd, desc=""):
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"{desc} failed:\n{res.stderr[-1500:]}")
    return res


def get_audio_duration(path):
    res = run_cmd(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            path,
        ],
        desc=f"ffprobe {path}",
    )
    return float(res.stdout.strip())


async def _edge_tts_save(text, out_mp3):
    communicate = edge_tts.Communicate(text, VOICE_NAME, rate="-4%", pitch="+0Hz")
    await communicate.save(out_mp3)


def _gemini_tts_save(text, out_wav):
    """Generates warm, natural Indian female Hindi narration via Gemini TTS API."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return False
    import base64
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash-preview-tts:generateContent?key={api_key}"
    payload = {
        "contents": [{
            "parts": [{
                "text": (
                    "Read this Hindi documentary narration naturally as a warm, engaging, "
                    "expressive Indian woman anchor (no robotic monotone, natural pauses):\n\n"
                    + text
                )
            }]
        }],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "voiceConfig": {
                    "prebuiltVoiceConfig": {"voiceName": "Kore"}
                }
            }
        }
    }
    last_err = None
    for attempt in range(4):
        try:
            resp = requests.post(url, json=payload, timeout=60)
            if resp.status_code == 429:
                wait_s = 18 * (attempt + 1)
                print(f"  ⏳ Gemini TTS 429 rate limit, waiting {wait_s}s (retry {attempt+1}/4)...", flush=True)
                time.sleep(wait_s)
                continue
            resp.raise_for_status()
            data = resp.json()
            part = data["candidates"][0]["content"]["parts"][0]["inlineData"]
            pcm_bytes = base64.b64decode(part["data"])
            last_err = None
            break
        except Exception as e:
            last_err = e
            if attempt < 3:
                time.sleep(6 * (attempt + 1))
    if last_err is not None or not pcm_bytes:
        raise last_err or RuntimeError("Gemini TTS returned empty audio")
    time.sleep(6)  # stay under free-tier ~10 RPM limit
    raw_pcm = out_wav + ".pcm"
    with open(raw_pcm, "wb") as f:
        f.write(pcm_bytes)
    run_cmd(
        [
            "ffmpeg", "-y", "-f", "s16le", "-ar", "24000", "-ac", "1", "-i", raw_pcm,
            "-af", "bass=g=1.5:f=150,treble=g=1.2:f=3200,acompressor=threshold=-18dB:ratio=2.2,apad=pad_dur=0.22",
            "-ar", "44100", "-ac", "2", out_wav,
        ],
        desc="gemini voice mastering",
    )
    if os.path.exists(raw_pcm):
        os.remove(raw_pcm)
    return True


def synthesize_voice(text, out_wav):
    try:
        if _gemini_tts_save(text, out_wav):
            return
    except Exception as e:
        print(f"  ⚠️ Gemini TTS fallback to edge-tts: {e}", flush=True)
    raw_mp3 = out_wav.replace(".wav", "_raw.mp3")
    asyncio.run(_edge_tts_save(text, raw_mp3))
    run_cmd(
        [
            "ffmpeg", "-y", "-i", raw_mp3,
            "-af", "bass=g=2:f=150,treble=g=1.5:f=3200,acompressor=threshold=-18dB:ratio=2.5,apad=pad_dur=0.25",
            "-ar", "44100", "-ac", "2", out_wav,
        ],
        desc="voice mastering",
    )
    if os.path.exists(raw_mp3):
        os.remove(raw_mp3)


def remove_google_flow_watermark(bgr_img):
    """
    Removes Google Flow / Gemini star watermark in bottom-right corner using
    OpenCV Telea inpainting WITHOUT cropping any part of the image.
    """
    h, w = bgr_img.shape[:2]
    mask = np.zeros((h, w), dtype=np.uint8)

    # Expanded bottom-right corner zone (~14% width x ~13% height) covering Flow/Gemini star & badge
    x1 = max(0, int(w * 0.86))
    y1 = max(0, int(h * 0.87))
    roi = bgr_img[y1:h, x1:w]

    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 25, 90)
    bright = (gray > 155).astype(np.uint8) * 255
    combined = cv2.bitwise_or(edges, bright)
    kernel = np.ones((7, 7), np.uint8)
    combined = cv2.dilate(combined, kernel, iterations=2)

    if np.count_nonzero(combined) > 10:
        mask[y1:h, x1:w] = combined
        return cv2.inpaint(bgr_img, mask, inpaintRadius=7, flags=cv2.INPAINT_TELEA)
    return bgr_img


def extract_callout_text(seg):
    """Extracts an optional short callout/stat from segment metadata or script text."""
    if seg.get("highlight"):
        return str(seg["highlight"]).strip()[:48]
    text = seg.get("text", "")
    # Look for years or impactful numbers (e.g. 1947, 1000, 99%)
    m = re.search(r"\b(\d{4}|\d+[%+]|\d+\s?(?:करोड़|लाख|साल|हज़ार|million|billion))\b", text)
    if m:
        return m.group(0)
    return ""


def make_callout_overlay(callout_text, out_png, width=1280, height=720):
    """Creates a transparent RGBA PNG with a sleek documentary lower-third callout badge."""
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    font = None
    for fp in (
        "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ):
        if os.path.exists(fp):
            font = ImageFont.truetype(fp, 30)
            break
    if font is None:
        font = ImageFont.load_default()

    bbox = draw.textbbox((0, 0), callout_text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    pad_x, pad_y = 24, 14
    box_w = tw + pad_x * 2
    box_h = th + pad_y * 2
    x0, y0 = 42, height - box_h - 42

    # Glassmorphic dark pill with gold accent bar
    draw.rounded_rectangle([x0, y0, x0 + box_w, y0 + box_h], radius=14, fill=(15, 18, 28, 205))
    draw.rectangle([x0, y0 + 8, x0 + 7, y0 + box_h - 8], fill=(255, 200, 45, 255))
    draw.text((x0 + pad_x, y0 + pad_y - 2), callout_text, font=font, fill=(255, 255, 255, 255))
    img.save(out_png, "PNG")


def download_and_prepare_image(url, out_jpg, target_w=1280, target_h=720, clean_watermark=True):
    raw_path = out_jpg + ".download.jpg"
    if url and os.path.exists(url):
        shutil.copyfile(url, raw_path)
    else:
        headers = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"}
        last_err = None
        for attempt in range(4):
            try:
                resp = requests.get(url, headers=headers, timeout=45)
                resp.raise_for_status()
                with open(raw_path, "wb") as f:
                    f.write(resp.content)
                last_err = None
                break
            except Exception as e:
                last_err = e
                if attempt < 3:
                    time.sleep(2 * (attempt + 1))
        if last_err is not None:
            raise last_err

    # First remove Google Flow watermark on original uncropped image
    if clean_watermark:
        bgr = cv2.imread(raw_path)
        if bgr is not None:
            bgr = remove_google_flow_watermark(bgr)
            cv2.imwrite(raw_path, bgr)

    # Fit without cropping important content (letterbox-free cover only if aspect differs, else direct resize)
    with Image.open(raw_path) as im:
        im = im.convert("RGB")
        src_w, src_h = im.size
        target_ratio = target_w / target_h
        src_ratio = src_w / src_h
        if abs(src_ratio - target_ratio) < 0.05:
            im = im.resize((target_w, target_h), Image.Resampling.LANCZOS)
        else:
            # Pad with blurred version instead of cropping so 0% of the image is lost
            bg = im.resize((target_w, target_h), Image.Resampling.LANCZOS)
            scale = min(target_w / src_w, target_h / src_h)
            fg = im.resize((int(src_w * scale), int(src_h * scale)), Image.Resampling.LANCZOS)
            bg.paste(fg, ((target_w - fg.width) // 2, (target_h - fg.height) // 2))
            im = bg
        im.save(out_jpg, "JPEG", quality=93)

    if os.path.exists(raw_path):
        os.remove(raw_path)


def render_animated_segment(img_path, wav_path, out_mp4, idx, seg):
    dur = get_audio_duration(wav_path)
    frames = max(25, int(round(dur * 25)))
    fade_out_st = max(0.2, dur - 0.35)

    # 6 varied documentary camera motions
    mode = idx % 6
    if mode == 0:
        # Smooth Zoom-In
        zp = f"zoompan=z='min(zoom+0.0006,1.14)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s=1280x720:fps=25"
    elif mode == 1:
        # Smooth Zoom-Out
        zp = f"zoompan=z='if(lte(zoom,1.0),1.14,max(1.001,zoom-0.0006))':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s=1280x720:fps=25"
    elif mode == 2:
        # Pan Left -> Right
        zp = f"zoompan=z='1.10':x='(iw-iw/zoom)*min(1,on/{frames})':y='ih/2-(ih/zoom/2)':d={frames}:s=1280x720:fps=25"
    elif mode == 3:
        # Pan Right -> Left
        zp = f"zoompan=z='1.10':x='(iw-iw/zoom)*(1-min(1,on/{frames}))':y='ih/2-(ih/zoom/2)':d={frames}:s=1280x720:fps=25"
    elif mode == 4:
        # Slow Tilt Up + Zoom
        zp = f"zoompan=z='min(zoom+0.0005,1.12)':x='iw/2-(iw/zoom/2)':y='(ih-ih/zoom)*(1-min(1,on/{frames}))':d={frames}:s=1280x720:fps=25"
    else:
        # Slow Tilt Down + Zoom
        zp = f"zoompan=z='min(zoom+0.0005,1.12)':x='iw/2-(iw/zoom/2)':y='(ih-ih/zoom)*min(1,on/{frames})':d={frames}:s=1280x720:fps=25"

    callout = extract_callout_text(seg)
    callout_png = img_path.replace(".jpg", "_callout.png")

    if callout:
        make_callout_overlay(callout, callout_png)
        fc = (
            f"[0:v]scale=1280:720,{zp},fade=t=in:st=0:d=0.3,fade=t=out:st={fade_out_st:.2f}:d=0.3[base];"
            f"[2:v]format=rgba,fade=t=in:st=0.35:d=0.35:alpha=1,fade=t=out:st={max(0.5, dur-0.55):.2f}:d=0.35:alpha=1[ov];"
            f"[base][ov]overlay=x='if(lt(t,0.75),-180*(1-t/0.75),0)':y=0,format=yuv420p[vout]"
        )
        cmd = [
            "ffmpeg", "-y",
            "-loop", "1", "-i", img_path,
            "-i", wav_path,
            "-loop", "1", "-t", f"{dur:.3f}", "-i", callout_png,
            "-filter_complex", fc,
            "-map", "[vout]", "-map", "1:a",
            "-c:v", "libx264", "-preset", "ultrafast", "-threads", "0", "-crf", "24",
            "-c:a", "aac", "-b:a", "192k",
            "-shortest", out_mp4,
        ]
    else:
        vf = f"scale=1280:720,{zp},fade=t=in:st=0:d=0.3,fade=t=out:st={fade_out_st:.2f}:d=0.3,format=yuv420p"
        cmd = [
            "ffmpeg", "-y",
            "-loop", "1", "-i", img_path,
            "-i", wav_path,
            "-vf", vf,
            "-c:v", "libx264", "-preset", "ultrafast", "-threads", "0", "-crf", "24",
            "-c:a", "aac", "-b:a", "192k",
            "-shortest", out_mp4,
        ]

    run_cmd(cmd, desc=f"render segment {idx}")
    if os.path.exists(callout_png):
        os.remove(callout_png)
    return dur


def render_companion_short(short_cfg, image_paths, out_mp4):
    hook_text = short_cfg.get("hook_text", "").strip()
    if not hook_text:
        hook_text = "क्या आप इस हैरान कर देने वाले सच के बारे में जानते हैं? पूरा वीडियो देखने के लिए कमेंट में लिंक चेक करें!"

    short_wav = os.path.join(WORK_DIR, "short_voice.wav")
    synthesize_voice(hook_text, short_wav)
    total_dur = get_audio_duration(short_wav)

    chosen_imgs = image_paths[: min(6, len(image_paths))]
    per_img_dur = max(3.0, total_dur / len(chosen_imgs))

    clip_list = []
    for i, img in enumerate(chosen_imgs):
        seg_mp4 = os.path.join(WORK_DIR, f"short_seg_{i:02d}.mp4")
        frames = max(25, int(round(per_img_dur * 25)))
        vf = (
            "split[bg][fg];"
            "[bg]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=25:5,eq=brightness=-0.08:saturation=1.15[b];"
            f"[fg]scale=1040:1750:force_original_aspect_ratio=decrease,zoompan=z='min(zoom+0.0007,1.10)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s=1040x585:fps=25,pad=1044:ih+4:2:2:black@0.4[f];"
            "[b][f]overlay=(W-w)/2:(H-h)/2,format=yuv420p"
        )
        run_cmd(
            [
                "ffmpeg", "-y", "-loop", "1", "-t", f"{per_img_dur:.3f}", "-i", img,
                "-vf", vf, "-r", "25", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23",
                seg_mp4,
            ],
            desc=f"short segment {i}",
        )
        clip_list.append(seg_mp4)

    concat_txt = os.path.join(WORK_DIR, "short_concat.txt")
    with open(concat_txt, "w", encoding="utf-8") as f:
        for c in clip_list:
            f.write(f"file '{c.replace(chr(92), '/')}'\n")

    raw_short_vid = os.path.join(WORK_DIR, "short_video_only.mp4")
    run_cmd(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", concat_txt, "-c", "copy", raw_short_vid],
        desc="concat short video",
    )

    if os.path.exists(BGM_PATH):
        run_cmd(
            [
                "ffmpeg", "-y",
                "-i", raw_short_vid,
                "-i", short_wav,
                "-stream_loop", "-1", "-i", BGM_PATH,
                "-filter_complex", "[2:a]volume=0.10[bgm];[1:a][bgm]amix=inputs=2:duration=first:dropout_transition=2[aout]",
                "-map", "0:v", "-map", "[aout]",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", out_mp4,
            ],
            desc="mux short with bgm",
        )
    else:
        run_cmd(
            [
                "ffmpeg", "-y", "-i", raw_short_vid, "-i", short_wav,
                "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", out_mp4,
            ],
            desc="mux short",
        )


def cleanup_work_dir():
    if os.path.exists(WORK_DIR):
        shutil.rmtree(WORK_DIR, ignore_errors=True)
    print("🧹 Auto-cleaned all temporary video, audio, and image files.", flush=True)


def process_job(job):
    cleanup_work_dir()
    os.makedirs(os.path.join(WORK_DIR, "images"), exist_ok=True)
    os.makedirs(os.path.join(WORK_DIR, "audio"), exist_ok=True)
    os.makedirs(os.path.join(WORK_DIR, "clips"), exist_ok=True)

    segments = job.get("script_segments", [])
    if not segments:
        raise ValueError("Job has no script_segments!")

    print(f"🎬 Processing Job: {job.get('id')} | {job.get('title')} ({len(segments)} segments)", flush=True)

    prepared_images = []
    segment_clips = []
    total_duration = 0.0

    for idx, seg in enumerate(segments):
        text = seg.get("text", "").strip()
        img_url = (seg.get("image_path") or seg.get("image_url") or "").strip()
        if not text or not img_url:
            raise ValueError(f"Segment {idx} missing text or image_path/image_url!")

        img_path = os.path.join(WORK_DIR, "images", f"seg_{idx:03d}.jpg")
        wav_path = os.path.join(WORK_DIR, "audio", f"seg_{idx:03d}.wav")
        clip_path = os.path.join(WORK_DIR, "clips", f"seg_{idx:03d}.mp4")

        print(f"  [{idx+1}/{len(segments)}] Downloading, removing watermark, synthesizing voice & animating...", flush=True)
        download_and_prepare_image(img_url, img_path, clean_watermark=True)
        prepared_images.append(img_path)

        audio_url = seg.get("audio_url", "").strip()
        if audio_url:
            raw_dl = wav_path + ".dl"
            r = requests.get(audio_url, timeout=45)
            r.raise_for_status()
            with open(raw_dl, "wb") as f:
                f.write(r.content)
            run_cmd(["ffmpeg", "-y", "-i", raw_dl, "-ar", "44100", "-ac", "2", wav_path], desc="convert audio_url")
            os.remove(raw_dl)
        else:
            synthesize_voice(text, wav_path)

        dur = render_animated_segment(img_path, wav_path, clip_path, idx, seg)
        total_duration += dur
        segment_clips.append(clip_path)

    print(f"⏱️ Total Documentary Duration: {total_duration/60:.2f} minutes", flush=True)

    concat_txt = os.path.join(WORK_DIR, "concat.txt")
    with open(concat_txt, "w", encoding="utf-8") as f:
        for c in segment_clips:
            f.write(f"file '{c.replace(chr(92), '/')}'\n")

    raw_doc = os.path.join(WORK_DIR, "doc_raw.mp4")
    run_cmd(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", concat_txt, "-c", "copy", raw_doc], desc="concat doc")

    final_doc = os.path.join(WORK_DIR, "documentary_1080p.mp4")
    if os.path.exists(BGM_PATH):
        run_cmd(
            [
                "ffmpeg", "-y",
                "-i", raw_doc,
                "-stream_loop", "-1", "-i", BGM_PATH,
                "-filter_complex", "[1:a]volume=0.08[bgm];[0:a][bgm]amix=inputs=2:duration=first:dropout_transition=3[aout]",
                "-map", "0:v", "-map", "[aout]",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", final_doc,
            ],
            desc="mix documentary bgm",
        )
    else:
        shutil.move(raw_doc, final_doc)

    # Thumbnail (1280x720) with watermark removed & zero cropping
    thumb_path = os.path.join(WORK_DIR, "thumbnail.jpg")
    thumb_url = job.get("thumbnail_path") or job.get("thumbnail_url") or (segments[0].get("image_path") or segments[0].get("image_url"))
    download_and_prepare_image(thumb_url, thumb_path, target_w=1280, target_h=720, clean_watermark=True)

    main_meta_path = os.path.join(WORK_DIR, "main_meta.json")
    with open(main_meta_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "title": job.get("title"),
                "description": job.get("description", ""),
                "tags": job.get("tags", []),
                "category_id": job.get("category_id", "27"),
                "privacy_status": job.get("privacy_status", "public"),
                "custom_comment": job.get("custom_comment", ""),
            },
            f,
            ensure_ascii=False,
            indent=2,
        )

    dry_run = os.environ.get("DRY_RUN", "").strip().lower() in ("true", "1", "yes")
    if dry_run:
        print("🧪 DRY_RUN enabled — skipping YouTube upload.", flush=True)
        return None, None

    print("\n📤 Uploading Main Documentary to YouTube...", flush=True)
    ok, _, main_url = upload_direct_video(final_doc, main_meta_path, thumb_path=thumb_path)
    if not ok or not main_url:
        raise RuntimeError("Main documentary upload failed!")

    # Companion YouTube Short with Main Video URL
    short_cfg = job.get("short", {})
    short_mp4 = os.path.join(WORK_DIR, "companion_short.mp4")
    render_companion_short(short_cfg, prepared_images, short_mp4)

    short_desc = (
        f"{short_cfg.get('description', '')}\n\n"
        f"🎬 पूरा वीडियो यहाँ देखें (Full Documentary): {main_url}\n\n"
        f"#Shorts #AnchorAadhya #Documentary"
    ).strip()
    short_meta_path = os.path.join(WORK_DIR, "short_meta.json")
    with open(short_meta_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "title": short_cfg.get("title", f"{job.get('title', 'Documentary')[:75]} #Shorts"),
                "description": short_desc,
                "tags": short_cfg.get("tags", job.get("tags", [])) + ["Shorts"],
                "category_id": job.get("category_id", "27"),
                "privacy_status": job.get("privacy_status", "public"),
                "custom_comment": f"🔥 पूरा 10+ मिनट का वीडियो यहाँ देखें 👉 {main_url}",
            },
            f,
            ensure_ascii=False,
            indent=2,
        )

    print("\n📤 Uploading Companion YouTube Short...", flush=True)
    ok_s, _, short_url = upload_direct_video(short_mp4, short_meta_path)
    if not ok_s:
        print("⚠️ Companion Short upload failed, but main documentary succeeded.", flush=True)

    return main_url, short_url


def normalize_text(s):
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", "", str(s or "").lower())).strip()


def compute_script_hash(job):
    joined = " ".join(normalize_text(seg.get("text", "")) for seg in job.get("script_segments", []))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def check_duplicates(job, completed):
    """Hard guardrail: blocks any duplicate topic, image URL, or script/voiceover."""
    job_id = str(job.get("id", "")).strip().lower()
    title_norm = normalize_text(job.get("title", ""))
    script_hash = compute_script_hash(job)
    new_imgs = {seg.get("image_url", "").strip() for seg in job.get("script_segments", []) if seg.get("image_url")}
    if job.get("thumbnail_url"):
        new_imgs.add(job["thumbnail_url"].strip())

    for prev in completed:
        if job_id and job_id == str(prev.get("id", "")).strip().lower():
            return f"Duplicate topic ID blocked: {job_id}"
        if title_norm and title_norm == normalize_text(prev.get("title", "")):
            return f"Duplicate topic title blocked: {job.get('title')}"
        if script_hash and script_hash == prev.get("script_hash"):
            return "Duplicate script/voiceover blocked (already used in a previous video)!"
        prev_imgs = set(prev.get("image_urls", []))
        reused = new_imgs.intersection(prev_imgs)
        if reused:
            return f"Duplicate image URL(s) blocked ({len(reused)} reused images found)!"
    return None


def main():
    if not os.path.exists(PENDING_FILE):
        print("No queue/pending_jobs.json found. Exiting cleanly.")
        return

    with open(PENDING_FILE, "r", encoding="utf-8") as f:
        pending = json.load(f)

    if not pending:
        print("📭 Queue is empty (0 pending jobs). Nothing to render today.")
        return

    completed = []
    if os.path.exists(COMPLETED_FILE):
        with open(COMPLETED_FILE, "r", encoding="utf-8") as f:
            completed = json.load(f)

    job = pending[0]
    dup_reason = check_duplicates(job, completed)
    if dup_reason:
        print(f"🛑 [DUPLICATE BLOCKED] {dup_reason}", flush=True)
        pending.pop(0)
        with open(PENDING_FILE, "w", encoding="utf-8") as f:
            json.dump(pending, f, ensure_ascii=False, indent=2)
        return

    try:
        main_url, short_url = process_job(job)

        if os.environ.get("DRY_RUN", "").strip().lower() not in ("true", "1", "yes"):
            pending.pop(0)
            with open(PENDING_FILE, "w", encoding="utf-8") as f:
                json.dump(pending, f, ensure_ascii=False, indent=2)

            used_imgs = [seg.get("image_url", "").strip() for seg in job.get("script_segments", []) if seg.get("image_url")]
            if job.get("thumbnail_url"):
                used_imgs.append(job["thumbnail_url"].strip())

            completed.append(
                {
                    "id": job.get("id"),
                    "title": job.get("title"),
                    "script_hash": compute_script_hash(job),
                    "image_urls": list(dict.fromkeys(used_imgs)),
                    "main_video_url": main_url,
                    "short_url": short_url,
                    "uploaded_at": datetime.now(timezone.utc).isoformat(),
                }
            )
            with open(COMPLETED_FILE, "w", encoding="utf-8") as f:
                json.dump(completed, f, ensure_ascii=False, indent=2)
    finally:
        cleanup_work_dir()

    print("✅ Done!", flush=True)


if __name__ == "__main__":
    main()
