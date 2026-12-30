# -*- coding: utf-8 -*-
"""
Anchor Aadhya — Documentary (10+ Min) & Companion Short Publisher
Reads the next queued job from queue/pending_jobs.json:
1. Synthesizes natural female Hindi voiceover per segment (40-50+ segments).
2. Downloads all Catbox images and syncs each image to its exact segment duration with Ken Burns motion.
3. Mixes subtle ducked BGM (assets/bgm.mp3) and renders 1080p 16:9 documentary MP4.
4. Uploads the main documentary to YouTube and captures its URL.
5. Renders a 9:16 companion YouTube Short with hook + main video URL in description & comment, and uploads it.
6. Updates queue/pending_jobs.json & queue/completed_jobs.json and cleans up temp files.
"""

import os
import sys
import json
import asyncio
import shutil
import subprocess
from datetime import datetime, timezone
import requests
import edge_tts
from PIL import Image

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


def synthesize_voice(text, out_wav):
    raw_mp3 = out_wav.replace(".wav", "_raw.mp3")
    asyncio.run(_edge_tts_save(text, raw_mp3))
    # Warm studio EQ + gentle compression for natural female documentary delivery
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


def download_and_prepare_image(url, out_jpg, target_w=1920, target_h=1080):
    raw_path = out_jpg + ".download"
    resp = requests.get(url, timeout=45)
    resp.raise_for_status()
    with open(raw_path, "wb") as f:
        f.write(resp.content)

    with Image.open(raw_path) as im:
        im = im.convert("RGB")
        # Scale & center-crop to exact 16:9 (or target aspect) cleanly
        src_w, src_h = im.size
        target_ratio = target_w / target_h
        src_ratio = src_w / src_h
        if src_ratio > target_ratio:
            new_h = target_h
            new_w = int(target_h * src_ratio)
        else:
            new_w = target_w
            new_h = int(target_w / src_ratio)
        im = im.resize((new_w, new_h), Image.Resampling.LANCZOS)
        left = (new_w - target_w) // 2
        top = (new_h - target_h) // 2
        im = im.crop((left, top, left + target_w, top + target_h))
        im.save(out_jpg, "JPEG", quality=93)

    if os.path.exists(raw_path):
        os.remove(raw_path)


def render_kenburns_segment(img_path, wav_path, out_mp4, idx):
    dur = get_audio_duration(wav_path)
    frames = max(25, int(round(dur * 25)))
    # Alternate subtle zoom-in and zoom-out for cinematic documentary feel
    if idx % 2 == 0:
        z_expr = "min(zoom+0.0005,1.12)"
    else:
        z_expr = "if(lte(zoom,1.0),1.12,max(1.001,zoom-0.0005))"

    vf = (
        f"scale=2240:1260,"
        f"zoompan=z='{z_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s=1920x1080:fps=25,"
        f"format=yuv420p"
    )
    run_cmd(
        [
            "ffmpeg", "-y",
            "-loop", "1", "-i", img_path,
            "-i", wav_path,
            "-vf", vf,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            "-c:a", "aac", "-b:a", "192k",
            "-shortest", out_mp4,
        ],
        desc=f"render segment {idx}",
    )
    return dur


def render_companion_short(short_cfg, image_paths, main_video_url, out_mp4):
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
        vf = (
            "split[bg][fg];"
            "[bg]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=25:5,eq=brightness=-0.08:saturation=1.15[b];"
            "[fg]scale=1040:1750:force_original_aspect_ratio=decrease,pad=1044:ih+4:2:2:black@0.4[f];"
            "[b][f]overlay=(W-w)/2:(H-h)/2,format=yuv420p"
        )
        run_cmd(
            [
                "ffmpeg", "-y", "-loop", "1", "-t", f"{per_img_dur:.3f}", "-i", img,
                "-vf", vf, "-r", "25", "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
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


def process_job(job):
    if os.path.exists(WORK_DIR):
        shutil.rmtree(WORK_DIR)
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
        img_url = seg.get("image_url", "").strip()
        if not text or not img_url:
            raise ValueError(f"Segment {idx} missing text or image_url!")

        img_path = os.path.join(WORK_DIR, "images", f"seg_{idx:03d}.jpg")
        wav_path = os.path.join(WORK_DIR, "audio", f"seg_{idx:03d}.wav")
        clip_path = os.path.join(WORK_DIR, "clips", f"seg_{idx:03d}.mp4")

        print(f"  [{idx+1}/{len(segments)}] Downloading image & synthesizing voice...", flush=True)
        download_and_prepare_image(img_url, img_path)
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

        dur = render_kenburns_segment(img_path, wav_path, clip_path, idx)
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

    # Thumbnail (1280x720)
    thumb_path = os.path.join(WORK_DIR, "thumbnail.jpg")
    thumb_url = job.get("thumbnail_url")
    if thumb_url:
        download_and_prepare_image(thumb_url, thumb_path, target_w=1280, target_h=720)
    else:
        download_and_prepare_image(segments[0]["image_url"], thumb_path, target_w=1280, target_h=720)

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
    ok, main_id, main_url = upload_direct_video(final_doc, main_meta_path, thumb_path=thumb_path)
    if not ok or not main_url:
        raise RuntimeError("Main documentary upload failed!")

    # Companion YouTube Short with Main Video URL
    short_cfg = job.get("short", {})
    short_mp4 = os.path.join(WORK_DIR, "companion_short.mp4")
    render_companion_short(short_cfg, prepared_images, main_url, short_mp4)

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
    ok_s, short_id, short_url = upload_direct_video(short_mp4, short_meta_path)
    if not ok_s:
        print("⚠️ Companion Short upload failed, but main documentary succeeded.", flush=True)

    return main_url, short_url


def main():
    if not os.path.exists(PENDING_FILE):
        print("No queue/pending_jobs.json found. Exiting cleanly.")
        return

    with open(PENDING_FILE, "r", encoding="utf-8") as f:
        pending = json.load(f)

    if not pending:
        print("📭 Queue is empty (0 pending jobs). Nothing to render today.")
        return

    job = pending[0]
    main_url, short_url = process_job(job)

    if os.environ.get("DRY_RUN", "").strip().lower() not in ("true", "1", "yes"):
        pending.pop(0)
        with open(PENDING_FILE, "w", encoding="utf-8") as f:
            json.dump(pending, f, ensure_ascii=False, indent=2)

        completed = []
        if os.path.exists(COMPLETED_FILE):
            with open(COMPLETED_FILE, "r", encoding="utf-8") as f:
                completed = json.load(f)
        completed.append(
            {
                "id": job.get("id"),
                "title": job.get("title"),
                "main_video_url": main_url,
                "short_url": short_url,
                "uploaded_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        with open(COMPLETED_FILE, "w", encoding="utf-8") as f:
            json.dump(completed, f, ensure_ascii=False, indent=2)

    if os.path.exists(WORK_DIR):
        shutil.rmtree(WORK_DIR)
    print("✅ Done!", flush=True)


if __name__ == "__main__":
    main()
