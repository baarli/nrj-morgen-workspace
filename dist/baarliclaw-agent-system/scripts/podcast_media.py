"""Safe local media operations shared by the daily job and manual CLI."""

from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
import textwrap
from urllib.parse import urlsplit
import urllib.request

from podcast_signal import ClipError, Signal, command, probe, source_file


RAYO_SHA256 = "6c2e4e79cac8d1feb296f08ee90e7370e9af34e1e8f35c0b05840a9c350c4521"
FFMPEG = ["ffmpeg", "-v", "error", "-xerror", "-nostdin", "-threads", "1",
          "-filter_complex_threads", "1", "-filter_threads", "1",
          "-protocol_whitelist", "file,pipe"]


def digest(path):
    hasher = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            hasher.update(block)
    return hasher.hexdigest()


def episode_key(episode):
    key = episode.get("guid") or (episode.get("audio_url", "") + "\n" +
                                  episode.get("pub_date", "") + "\n" + episode["title"])
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def workspace(directory):
    path = Path(directory)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise ClipError("Ugyldig arbeidsmappe")
    if hasattr(os, "geteuid") and path.stat().st_uid != os.geteuid():
        raise ClipError("Arbeidsmappen har en annen eier")
    return path


@contextmanager
def job_lock(directory):
    # The cron jobs run on POSIX. Lock the directory itself to avoid stale PID files.
    import fcntl
    folder = workspace(directory)
    handle = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ClipError("En annen klippejobb arbeider i samme mappe") from exc
        yield folder
    finally:
        os.close(handle)


@contextmanager
def staged(destination, source=None):
    target = Path(destination).absolute()
    if target.is_symlink() or (source and target.resolve() == Path(source).resolve()):
        raise ClipError("Velg en egen utfil. Originalen skal bevares")
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".clip-", dir=target.parent) as folder:
        path = Path(folder) / ("result" + target.suffix)
        yield path
        if not path.is_file() or not path.stat().st_size:
            raise ClipError("Ingen ferdig utfil")
        os.replace(path, target)


def write_json(destination, data, source=None):
    with staged(destination, source) as path:
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                        encoding="utf-8")


def download(url, target):
    if not url or urlsplit(url).scheme not in ("http", "https"):
        raise ClipError("Episoden mangler en gyldig lydadresse")
    try:
        with staged(target) as tmp:
            with urllib.request.urlopen(url, timeout=45) as response, tmp.open("wb") as stream:
                expected = response.headers.get("Content-Length")
                count = 0
                while True:
                    data = response.read(1024 * 1024)
                    if not data:
                        break
                    count += len(data)
                    if count > 2 * 1024**3:
                        raise ClipError("Nedlastingen er for stor")
                    stream.write(data)
                if expected and count != int(expected):
                    raise ClipError("Nedlastingen ble avbrutt")
            probe(tmp)
    except OSError as exc:
        raise ClipError("Kunne ikke laste ned episoden") from exc
    return Path(target)


def cut(source, start, end, target):
    source = source_file(source)
    length = probe(source)
    if not 0 <= start < end <= length + .001 or not math.isfinite(end):
        raise ClipError("Intervallet er utenfor lydfilen")
    # At 8 kHz, MP3 priming and frame padding can add nearly 200 ms to a
    # short excerpt. Use a common output clock without relaxing the duration check.
    codecs = {".mp3": ["libmp3lame", "-ar", "48000", "-b:a", "192k"],
              ".m4a": ["aac", "-ar", "48000", "-b:a", "192k"], ".wav": ["pcm_s16le"],
              ".flac": ["flac"]}
    codec = codecs.get(Path(target).suffix.lower())
    if not codec:
        raise ClipError("Velg MP3, M4A, FLAC eller WAV som utfil")
    with staged(target, source) as tmp:
        command(FFMPEG + ["-ss", f"{start:.6f}", "-i", str(source),
                          "-map", "0:a:0", "-t", f"{end-start:.6f}", "-vn",
                          "-map_metadata", "-1", "-c:a", *codec, "-threads", "1", str(tmp)])
        if abs(probe(tmp) - (end - start)) > .15:
            raise ClipError("Lydklippet fikk feil varighet")
    return str(target)


def rayo():
    selected = os.environ.get("NRJ_RAYO_ATLAS")
    path = Path(selected) if selected else Path(__file__).with_name("nrj-rayo.webp")
    if not path.is_file() or digest(path) != RAYO_SHA256:
        raise ClipError("NRJ-video krever verifisert lokal Rayo-grafikk")
    return path.resolve()


def video(source, target, text="", nrj=False):
    source = source_file(source)
    length = probe(source)
    if Path(target).suffix.lower() != ".mp4":
        raise ClipError("Velg en MP4-fil")
    if len(text) > 140 or any(ord(c) < 32 for c in text):
        raise ClipError("Bruk opptil 140 synlige tegn")
    inputs = ["-i", str(source)]
    if nrj:
        inputs.extend(["-protocol_whitelist", "file,pipe", "-i", str(rayo())])
    with staged(target, source) as tmp:
        filters = ("[0:a:0]aformat=channel_layouts=mono,aresample=24000,"
                   "showwaves=s=960x300:mode=cline:colors=0xff4c65:rate=25,"
                   "fps=25,format=rgb24,lutrgb=r='max(val,23)':g='max(val,24)':b='max(val,33)',"
                   "pad=1080:1920:60:810:color=0x171821,"
                   "setsar=1,tpad=stop_mode=clone:stop_duration=0.12")
        if text:
            title = "\n".join(textwrap.wrap(text, width=20))
            (tmp.parent / "title.txt").write_text(title, encoding="utf-8")
            filters += (",drawtext=textfile=title.txt:expansion=none:fontcolor=white:"
                        "fontsize=47:line_spacing=14:x=(w-text_w)/2:y=1160")
        if nrj:
            # The original transition runs from frame zero. Hold the white logo
            # from 6.2 seconds; never restart when the waveform changes.
            filters += ("[base];[1:v]untile=13x12,trim=end_frame=155,"
                        "settb=1/25,setpts=N,format=yuva444p[bug];"
                        "[base][bug]overlay=52:290:eof_action=repeat:format=yuv444")
        filters += ",format=yuv420p[out]"
        command(FFMPEG + inputs + ["-filter_complex", filters, "-map", "[out]",
                                   "-map", "0:a:0", "-map_metadata", "-1",
                                   "-c:v", "libx264", "-preset", "veryfast", "-crf", "19",
                                   "-threads", "2", "-c:a", "aac", "-ar", "48000", "-b:a", "192k",
                                   "-t", f"{length:.6f}", "-movflags", "+faststart",
                                   str(tmp)], timeout=900, cwd=tmp.parent)
        if abs(probe(tmp, video=True) - length) > .15:
            raise ClipError("Videoklippet fikk feil varighet")
    return str(target)


def review_videos(source, directory, podcast, ranked=True, title=""):
    """Keep failed or incomplete batches out of the delivery queue."""
    candidates = Signal(source).select(ranked=ranked)
    if not candidates:
        write_json(workspace(directory) / "moments.json", [], source)
        return []
    folder = workspace(directory)
    write_json(folder / "moments.json", candidates, source)
    if podcast == "nrj":
        rayo()
    heading = textwrap.shorten(" ".join(str(title).split()), width=92, placeholder="…")
    ready = []
    with tempfile.TemporaryDirectory(prefix=".review-", dir=folder) as stage:
        for i, item in enumerate(candidates):
            audio = Path(stage) / f"clip_{i}_review.mp3"
            movie = audio.with_suffix(".mp4")
            cut(source, item["start"], item["end"], audio)
            video(audio, movie, text=heading, nrj=podcast == "nrj")
            ready.append(dict(item, score=item["total_score"],
                              audio_path=str(folder / audio.name),
                              video_path=str(folder / movie.name)))
        for item in ready:
            for name in ("audio_path", "video_path"):
                target = Path(item[name])
                os.replace(Path(stage) / target.name, target)
    return ready
