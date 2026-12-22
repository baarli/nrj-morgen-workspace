"""Offline regression tests. All inputs are generated locally in private temp folders."""

from array import array
from contextlib import redirect_stdout
from datetime import datetime
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave

import podcast_media as media
from podcast_signal import ClipError, Signal, command, probe
from perfect_clip_finder import PerfectClipFinder
from video_toolkit import VideoProcessor


HERE = Path(__file__).resolve().parent


def module(name):
    spec = importlib.util.spec_from_file_location(name, HERE / name)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def generate(path, sections):
    """Use tagged sections with speech-like syllable envelopes, never real speech."""
    rate = 8000
    samples = array("h")
    for seconds, mode in sections:
        for i in range(round(seconds * rate)):
            t = i / rate
            level = {"quiet": 0, "tone": .28, "low": .0003, "clip": 6}.get(mode)
            if level is None:
                level = .10 + .33 * (math.sin(12.1 * t) ** 2)
            value = level * math.sin(2 * math.pi * 210 * t)
            samples.append(round(32767 * max(-1, min(1, value))))
    if sys.byteorder != "little":
        samples.byteswap()
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(rate)
        stream.writeframes(samples.tobytes())
    return path


class TestPodcasts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.clipper = module("podcast-clipper.py")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="podcast-review-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = generate(self.root / "ø ' prøve $(false).wav",
                               [(1.25, "quiet"), (2.1, "part"), (1.7, "quiet"),
                                (4.5, "part"), (.35, "quiet"), (2.5, "part"),
                                (1.5, "quiet"), (3.35, "part")])
        self.offline = patch("urllib.request.urlopen", side_effect=AssertionError("offline"))
        self.offline.start()
        self.addCleanup(self.offline.stop)

    def test_natural_boundaries(self):
        finder = PerfectClipFinder(self.source)
        clips = sorted(finder.find_perfect_clips(8), key=lambda row: row["start"])
        self.assertEqual(len(clips), 3)
        self.assertAlmostEqual(clips[0]["start"], 1.05, delta=.08)
        self.assertAlmostEqual(clips[-1]["end"], finder.duration, delta=.055)
        self.assertGreater(clips[1]["duration"], 7)
        self.assertEqual(len({clip["duration"] for clip in clips}), 3)
        for left, right in zip(clips, clips[1:]):
            self.assertLessEqual(left["end"], right["start"])
        for row in clips:
            self.assertTrue(row["requires_review"])
            self.assertIsNone(row["viral_potential"])
            self.assertIsNone(row["laughter_detection"])
            self.assertGreater(row["dynamic_range_db"], 3)
        self.assertEqual(finder.find_perfect_clips(3, 25, 35), [])
        self.assertEqual(len(finder.find_perfect_clips(1)), 1)

    def test_follows_signal_instead_of_the_clock(self):
        for offset in (0, .8, 5.3, 15.35):
            src = generate(self.root / "timing.wav", [(offset, "quiet"), (2, "part")])
            row, = self.clipper.analyze_audio(src)
            self.assertAlmostEqual(row["start"], max(0, offset - .2), delta=.075)
            self.assertAlmostEqual(row["end"], offset + 2, delta=.055)

    def test_empty_flat_short_loud_and_low_inputs(self):
        for mode in ("quiet", "tone", "low", "clip"):
            path = generate(self.root / "skip.wav", [(1, "quiet"), (3, mode), (1, "quiet")])
            self.assertEqual(self.clipper.analyze_audio(path), [], mode)
        path = generate(self.root / "skip.wav", [(.12, "part")])
        self.assertEqual(self.clipper.analyze_audio(path), [])
        uncertain = generate(self.root / "bed.wav", [(21, "tone")])
        self.assertEqual(self.clipper.analyze_audio(uncertain), [])

    def test_short_event_in_a_long_quiet_recording(self):
        source = generate(self.root / "event.wav", [(68, "quiet"), (1.8, "part"), (10, "quiet")])
        row, = Signal(source).select()
        self.assertGreater(row["start"], 67.7)
        self.assertLess(row["end"], 70.2)

    def test_transcript_rejects_interrupted_words(self):
        finder = PerfectClipFinder(self.source)
        finder.transcript = {"segments": [{"start": .1, "end": 2.7, "text": "Start"},
                                            {"start": 5.1, "end": 10, "text": "Hva? Her!"}]}
        rows = finder.find_perfect_clips()
        self.assertTrue(rows)
        self.assertFalse(any(r["start"] < 2.7 for r in rows))
        self.assertTrue(any(r["quote_quality"] == 100 for r in rows))

    def test_actual_audio_and_invalid_windows(self):
        dest = self.root / "clip ' æøå.mp3"
        original = media.digest(self.source)
        media.cut(self.source, 1.2, 3.35, dest)
        self.assertAlmostEqual(probe(dest), 2.15, delta=.14)
        self.assertEqual(media.digest(self.source), original)
        previous = media.digest(dest)
        for start, end in ((-1, 2), (1, 1), (3, 2), (1, 402), (math.nan, 4)):
            with self.assertRaises(ClipError):
                media.cut(self.source, start, end, dest)
        with self.assertRaises(ClipError):
            media.cut(self.source, 1, 2, self.source)
        self.assertEqual(media.digest(dest), previous)
        self.assertEqual(media.digest(self.source), original)

    def test_low_rate_frames_keep_duration(self):
        # The source is 8 kHz. Some FFmpeg releases include the full MP3
        # padding in the probed duration even after a successful encode.
        for extension in ("mp3", "m4a", "wav"):
            target = self.root / ("voice." + extension)
            media.cut(self.source, .45, 3.35, target)
            rate = command(["ffprobe", "-v", "error", "-select_streams", "a:0",
                            "-show_entries", "stream=sample_rate", "-of", "csv=p=0", target])
            self.assertEqual(int(rate), 8000 if extension == "wav" else 48000)
            self.assertAlmostEqual(probe(target), 2.9, delta=.08)

    def test_missing_decoder_or_invalid_source(self):
        with patch.dict(os.environ, PATH=""):
            with self.assertRaises(ClipError):
                Signal(self.source)
        bad = self.root / "bad.mp3"
        bad.write_bytes(b"invalid")
        with self.assertRaises(ClipError):
            Signal(bad)
        with self.assertRaises(ClipError):
            self.clipper.analyze_audio(self.source, 0)
        with self.assertRaises(ClipError):
            self.clipper.analyze_audio(self.source, 1, 60, 10)

    def test_no_rss_fallback_in_daily_mode(self):
        cache = self.root / "episodes.json"
        cache.write_text('[{"title":"stale"}]')
        with patch.object(self.clipper, "CACHE_FILE", cache), \
                patch("urllib.request.urlopen", side_effect=OSError("no feed")):
            with self.assertRaises(ClipError):
                self.clipper.daily(directory=self.root)
        self.assertFalse(list(self.root.rglob("episode.json")))

    def test_download_short_read_preserves_existing_copy(self):
        download = io.BytesIO(b"short")
        download.headers = {"Content-Length": "90"}
        saved = media.digest(self.source)
        with patch("urllib.request.urlopen", return_value=download), self.assertRaises(ClipError):
            media.download("https://example.invalid/audio", self.source)
        self.assertEqual(saved, media.digest(self.source))

    def test_daily_retry_lock_and_integrity(self):
        folder = self.root / datetime.now().strftime("%Y%m%d")
        with media.job_lock(folder), self.assertRaises(ClipError):
            self.clipper.daily(self.source, self.root)
        with patch.object(self.clipper, "cut", side_effect=ClipError("failure")):
            with self.assertRaises(ClipError):
                self.clipper.daily(self.source, self.root)
        self.assertFalse((folder / "episode.json").exists())
        self.assertFalse(list(folder.glob("clip*")))
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.clipper.daily(self.source, self.root), 3)
            self.assertEqual(self.clipper.daily(self.source, self.root), 0)
            rows = json.loads((folder / "moments.json").read_text())
            (folder / "clip_old.mp3").write_bytes(b"unrelated")
            self.assertTrue(self.clipper.review_status(self.root).startswith("3 "))
            (folder / rows[0]["file"]).write_bytes(b"broken")
            with self.assertRaises(ClipError):
                self.clipper.review_status(self.root)
            self.assertEqual(self.clipper.daily(self.source, self.root), 3)
        for row in json.loads((folder / "moments.json").read_text()):
            self.assertEqual(media.digest(folder / row["file"]), row["sha256"])

    def test_shell_and_json_cli(self):
        target = self.root / "output"
        outcome = subprocess.run(["bash", HERE / "daily-podcast-clips.sh", "--file", self.source,
                                  "--output-dir", target, "--clips", "1"],
                                 capture_output=True, timeout=90)
        self.assertEqual(outcome.returncode, 0, outcome.stderr)
        self.assertEqual(len(list(target.rglob("clip_*.mp3"))), 1)
        check = subprocess.run(["bash", HERE / "verify-podcast-system.sh", "--local"],
                               env=dict(os.environ, PODCAST_CLIP_DIR=str(target)),
                               capture_output=True, timeout=45)
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertIn(b"1 kontrollert klipp", check.stdout)
        stdout = command([sys.executable, "-B", HERE / "podcast-clipper.py", "analyze",
                          "--file", self.source, "--clips", "2"])
        self.assertEqual(len(json.loads(stdout)), 2)

    def test_no_marker_or_media_for_silence(self):
        silent = generate(self.root / "silent.wav", [(3.2, "quiet")])
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.clipper.daily(silent, self.root), 0)
        self.assertFalse(list(self.root.rglob("episode.json")))
        self.assertFalse(list(self.root.rglob("clip*")))
        self.assertTrue(self.clipper.review_status(self.root).startswith("0 "))
        self.assertEqual(media.review_videos(silent, self.root, "nrj"), [])

    def test_missing_rayo(self):
        with patch.dict(os.environ, NRJ_RAYO_ATLAS=str(self.source)):
            with self.assertRaises(ClipError):
                media.review_videos(self.source, self.root, "nrj")
        self.assertFalse(list(self.root.glob("*.mp4")))
        self.assertTrue((self.root / "moments.json").is_file())

    def test_wrapper_failures_do_not_mark_done(self):
        episode = {"title": "Test", "audio_url": "https://example.invalid/audio"}
        adapter = SimpleNamespace(get_latest_episode=lambda url: episode,
                                  download_episode=lambda *args, **kwargs: str(self.source))
        adapter_lib = SimpleNamespace(PodcastClipper=lambda **kwargs: adapter, EmailSender=None)
        saved_path = sys.path[:]
        self.addCleanup(sys.path.__setitem__, slice(None), saved_path)
        with patch.dict(sys.modules, skills_lib=adapter_lib), redirect_stdout(io.StringIO()):
            for name in ("daily-podcast-email.py", "daily-podcast-email-v2.py",
                         "daily-podcast-with-skills.py"):
                service = module(name)
                service.WORK_DIR = self.root
                service.CACHE_FILE = self.root / "processed.json"
                service.fetch_rss = lambda url: [episode]
                service.download = lambda *args: self.source
                service.review_videos = lambda *args, **kwargs: []
                state = {}
                self.assertIsNone(service.process_podcast("nrj", state))
                self.assertEqual(state, {})
                self.assertFalse(service.CACHE_FILE.exists())

    def test_distributions_use_the_same_logic(self):
        names = ["podcast_signal.py", "podcast_media.py", "podcast-clipper.py",
                 "perfect-clip-finder.py", "daily-podcast-clips.sh", "daily-podcast-email.py"]
        for subfolder in ("skills/podcast-manager/scripts", "dist/baarliclaw-agent-system/scripts"):
            mirror = HERE.parent / subfolder
            if subfolder.startswith("dist/"):
                names.extend(["daily-podcast-email-v2.py", "daily-podcast-with-skills.py"])
                self.assertEqual(os.readlink(mirror / "perfect_clip_finder.py"), "perfect-clip-finder.py")
            for filename in names:
                self.assertEqual((HERE / filename).read_bytes(), (mirror / filename).read_bytes())
        self.assertEqual(os.readlink(HERE / "perfect_clip_finder.py"), "perfect-clip-finder.py")

    def test_atomic_retry_and_title_collision(self):
        self.assertNotEqual(media.episode_key({"title": "A" * 35 + "a"}),
                            media.episode_key({"title": "A" * 35 + "b"}))
        original = media.digest(self.source)
        with self.assertRaises(ClipError):
            media.write_json(self.source, [], self.source)
        self.assertEqual(original, media.digest(self.source))
        result = self.root / "file.json"
        result.write_text("original")
        with self.assertRaises(OSError):
            with media.staged(result) as stage:
                stage.write_text("partial")
                raise OSError("interrupted")
        self.assertEqual(result.read_text(), "original")

    def test_review_retry_after_incomplete_video(self):
        with patch.object(media, "video", side_effect=ClipError("interrupted")):
            with self.assertRaises(ClipError):
                media.review_videos(self.source, self.root, "other")
        self.assertFalse(list(self.root.rglob("clip*.mp*")))

    def test_video_processing(self):
        source = self.root / "program ' æ.mp4"
        command(["ffmpeg", "-v", "error", "-threads", "1", "-filter_threads", "1",
                 "-f", "lavfi", "-i", "testsrc2=s=80x200:r=25:d=2.5",
                 "-i", self.source, "-t", "2.5", "-c:v", "libx264", "-threads", "1",
                 "-c:a", "aac", str(source)])
        processor = VideoProcessor()
        cut = self.root / "cut.mp4"
        self.assertFalse(processor.trim(str(source), str(source), .16, 1))
        self.assertFalse(processor.trim(str(source), str(cut), 1.8, 2))
        self.assertTrue(processor.trim(str(source), str(cut), .16, 1.2))
        self.assertAlmostEqual(processor.get_info(str(cut)).duration, 1.2, delta=.08)
        short = self.root / "short.mp4"
        self.assertTrue(processor.create_short(str(source), str(short), .1, 1, (90, 160)))
        info = processor.get_info(str(short))
        self.assertEqual((info.width, info.height), (90, 160))
        duo = self.root / "pair.mp4"
        self.assertTrue(processor.concatenate([str(source), str(source)], str(duo)))
        self.assertAlmostEqual(processor.get_info(str(duo)).duration, 5, delta=.18)
        self.assertFalse(processor.concatenate([str(source), str(short)], str(duo)))
        resized = self.root / "fit.mp4"
        self.assertTrue(processor.resize(str(source), str(resized), 100, 100))
        info = processor.get_info(str(resized))
        self.assertEqual((info.width, info.height), (40, 100))

    def test_review_video(self):
        clip = self.root / "audio.mp3"
        media.cut(self.source, 1.25, 2.45, clip)
        out = self.root / "review.mp4"
        media.video(clip, out, text="50% · 'æøå' [&]: prøve")
        self.assertAlmostEqual(probe(out, video=True), 1.2, delta=.15)


if __name__ == "__main__":
    unittest.main(verbosity=2)
