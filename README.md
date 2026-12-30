# Anchor Aadhya — Documentary & Companion Short Automation

Clean, automated GitHub Actions pipeline for **Anchor Aadhya**:

1. **Skill Phase (Antigravity Mobile / PC)**:
   - Finds 5 trending documentary/biography/knowledge topics.
   - User selects 1 topic.
   - Writes a 10+ min Hindi/Hinglish script (40–50+ segments) with a strong retention hook + a companion Short hook.
   - Generates 40–50+ 16:9 images via Browser MCP / Google Flow, uploads them to Catbox (`catbox.moe`), and pushes the job JSON to `queue/pending_jobs.json`.
2. **GitHub Actions Phase (Scheduled Daily at 06:00 PM IST / `12:30 UTC`)**:
   - Reads `queue/pending_jobs.json`.
   - Synthesizes natural female voiceover (`hi-IN-SwaraNeural`) synced segment-by-segment with the 40–50+ Catbox images + Ken Burns motion + `assets/bgm.mp3`.
   - Uploads the 10+ min 1080p documentary to YouTube (`youtube_uploader.py`).
   - Renders & uploads a 9:16 companion YouTube Short linking to the main documentary URL in both description and pinned/author comment.
