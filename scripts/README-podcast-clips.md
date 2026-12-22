# Reviewing podcast excerpts

The workspace, podcast manager and standalone distribution use the same local analysis. The daily clip script prepares drafts. Existing feed configuration, job schedule and access settings are unchanged.

## Local run

Use the existing Python 3 installation and FFmpeg and FFprobe on PATH. FFmpeg needs astats, ametadata and MP3 encoding. Video drafts also need the video and drawtext filters. The selection code uses the Python standard library.

```sh
python3 scripts/podcast-clipper.py analyze --file input.wav --output moments.json
python3 scripts/perfect-clip-finder.py input.wav --clips 5 --min-duration 2 --max-duration 90
bash scripts/daily-podcast-clips.sh --file input.wav --output-dir review
PODCAST_CLIP_DIR=review bash scripts/verify-podcast-system.sh --local
python3 scripts/podcast-clipper.py create-clip --file input.wav --start 0.5 --end 3.25 --output cut.mp3
python3 scripts/podcast-clipper.py to-video --audio cut.mp3 --text "Preview" --output draft.mp4
```

Without a file argument the daily script reads the current RSS feed once. A missing feed, broken decoder, partial download or invalid interval results in an error. Silence, isolated clicks and steady tones yield no suggestions. A silent episode receives no success marker. The day directory stays locked during work. A later run rebuilds missing or altered outputs. Keep original recordings outside the output directory.

## Interpreting results

The selector uses 50 ms RMS and peak measurements to identify activity, variation, overload and pauses. It keeps a brief lead and tail where possible. Defaults allow up to three non-overlapping suggestions of 1.6–120 seconds. A short event can outrank a longer one. Optional transcription uses a previously installed local Whisper model only on explicit request.

Audio scores measure variation and boundary fit. They cannot identify laughter, emotional intent or publishing potential. Listen for the setup, answer, reaction, names, privacy, rights, overload and sync. Manual selection remains available when automatic analysis returns nothing.

## Deployment and recovery

NRJ video drafts require the approved local atlas. Set `NRJ_RAYO_ATLAS` or keep the approved `nrj-rayo.webp` beside the scripts. The renderer checks the atlas digest, plays the original transition from frame zero and holds the white NRJ mark. An absent or different atlas leaves local review points and blocks that NRJ video. Keep artwork and recordings outside the repository.

Keep `podcast_media.py`, `podcast_signal.py` and each command together. Deploy one tested revision to an idle installation. Preserve the work directory, job settings and credentials. Verify the file-based local run before the next scheduled job. To roll back, restore the previous scripts without replacing the processing ledger or reviewed media.

Run `python3 -B scripts/test_podcast_clips.py` from the repository root. The tests generate temporary files locally without network access or sending messages.
