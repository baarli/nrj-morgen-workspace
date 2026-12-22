"""Local, review-only podcast selection. One bounded FFmpeg pass per source."""

from bisect import bisect_left
from dataclasses import dataclass
import json
import math
from pathlib import Path
import subprocess


STEP = 0.05
MIN_SECONDS = 1.6
MAX_SECONDS = 120.0
MAX_INPUT = 6 * 3600


class ClipError(ValueError):
    """A local failure that must never turn into a synthetic recommendation."""


def command(args, timeout=120, cwd=None):
    try:
        result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                                timeout=timeout, cwd=cwd, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ClipError(f"{Path(args[0]).name} kunne ikke behandle filen") from exc
    return result.stdout


def source_file(source):
    path = Path(source).resolve()
    if not path.is_file() or not path.stat().st_size:
        raise ClipError("Velg en lesbar, lokal mediefil")
    return path


def probe(source, video=False):
    path = source_file(source)
    raw = command(["ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
                   "-show_entries", "format=duration:stream=codec_type,duration,width,height",
                   "-of", "json", str(path)], 35)
    try:
        info = json.loads(raw)
        streams = info["streams"]
        audio = next(s for s in streams if s["codec_type"] == "audio")
        length = float(audio.get("duration", info["format"].get("duration", 0)))
        if video:
            picture = next(s for s in streams if s["codec_type"] == "video")
            video_length = float(picture.get("duration", info["format"].get("duration", 0)))
            if (picture.get("width"), picture.get("height")) != (1080, 1920):
                raise ClipError("Feil bildeformat i videoklippet")
            if not math.isfinite(video_length) or abs(video_length - length) > 0.15:
                raise ClipError("Lyd og bilde har ulik lengde")
    except (StopIteration, KeyError, ValueError, TypeError) as exc:
        raise ClipError("Lyd- eller bildesporet mangler eller er uleselig") from exc
    if not math.isfinite(length) or not 0 < length <= MAX_INPUT:
        raise ClipError("Ugyldig lengde. Bruk opptak på opptil seks timer")
    return length


def quantile(sorted_values, probability):
    return sorted_values[round((len(sorted_values) - 1) * probability)]


def limits(count, minimum, maximum):
    if (type(count) is not int or not 1 <= count <= 100 or
            not 0.4 <= minimum <= maximum <= MAX_INPUT):
        raise ClipError("Sjekk antall klipp og tidsgrensene")
    return count, minimum, maximum


def decode_levels(source):
    # Count decoded samples. Input PTS may start late or include encoder delay.
    filters = ("aresample=8000,aformat=channel_layouts=mono,asetnsamples=n=400:p=0,"
               "astats=metadata=1:reset=1:measure_perchannel=none:"
               "measure_overall=RMS_level+Peak_level,ametadata=mode=print:file=-")
    raw = command(["ffmpeg", "-v", "error", "-nostdin", "-xerror", "-threads", "1",
                   "-filter_threads", "1", "-protocol_whitelist", "file,pipe",
                   "-i", str(source), "-map", "0:a:0", "-vn", "-t", str(MAX_INPUT),
                   "-af", filters, "-f", "null", "-"], timeout=900)
    levels, peaks = [], []
    for line in raw.splitlines():
        key, _, value = line.partition(b"=")
        if key in (b"lavfi.astats.Overall.RMS_level", b"lavfi.astats.Overall.Peak_level"):
            number = float(value)
            if math.isnan(number) or number == math.inf:
                raise ClipError("Ugyldige lydmålinger")
            target = levels if key.endswith(b"RMS_level") else peaks
            target.append(max(-120.0, number))
    if not levels or len(levels) != len(peaks):
        raise ClipError("FFmpeg ga ingen gyldig nivåmåling")
    return levels, peaks


@dataclass(frozen=True)
class Phrase:
    start: int
    stop: int
    before: int
    after: int


class Signal:
    """Keep only 20 level observations per second, never a full PCM recording."""

    def __init__(self, source):
        self.path = source_file(source)
        self.duration = probe(self.path)
        self.levels, self.peaks = decode_levels(self.path)
        decoded = len(self.levels) * STEP
        if abs(decoded - self.duration) > max(0.25, self.duration * 0.005):
            raise ClipError("Dekodet lydlengde avviker fra filen. Kontroller originalen")
        self.duration = min(decoded, self.duration)
        self.phrases = self._phrases()
        self.starts = [p.start * STEP for p in self.phrases]

    def _phrases(self):
        audible = sorted(v for v in self.levels if v > -60)
        if len(audible) < 8:
            return []
        upper = quantile(audible, .90)
        floor = quantile(sorted(self.levels), .12)
        if upper < -51 or upper - floor < 4.5:
            return []
        self.threshold = max(-54, upper - 21, min(upper - 8, floor + 8))
        # Bridge syllable gaps but keep breaths as possible boundaries.
        runs = []
        for index, level in enumerate(self.levels):
            if level < self.threshold:
                continue
            if not runs or index - runs[-1][1] >= 6:
                runs.append([index, index + 1])
            else:
                runs[-1][1] = index + 1
        runs = [(a, b) for a, b in runs if b - a >= 3]
        return [Phrase(a, b, a - (runs[i - 1][1] if i else 0),
                       (runs[i + 1][0] if i + 1 < len(runs) else len(self.levels)) - b)
                for i, (a, b) in enumerate(runs)]

    def _rate(self, start, end, boundary, transcript):
        first, last = round(start / STEP), min(len(self.levels), round(end / STEP))
        values = self.levels[first:last]
        if not values:
            return None
        active = sorted(v for v in values if v >= self.threshold)
        coverage = len(active) / len(values)
        if len(active) < 8 or coverage < .32:
            return None
        spread = quantile(active, .9) - quantile(active, .1)
        clipping = sum(v > -.05 for v in self.peaks[first:last]) / len(values)
        # Reject tones, isolated clicks, flat background beds and overloaded sources.
        if spread < 3 or clipping > .18:
            return None
        edge = min(1.0, boundary)
        contrast = min(1.0, spread / 12)
        pace = max(0.0, 1 - abs(coverage - .75) * 1.7)
        text_score, cut_word = self._text_context(transcript, start, end)
        score = 100 * (.33 * edge + .32 * contrast + .23 * pace +
                       .12 * min(1.0, len(active) / 120) - clipping)
        if cut_word:
            return None
        if text_score is not None:
            score = .80 * score + .2 * text_score
        if score < 47:
            return None
        return {
            "start": round(start, 3), "end": round(end, 3),
            "duration": round(end - start, 3), "type": "review",
            "total_score": round(score, 2), "requires_review": True,
            "confidence": round(min(edge, contrast, pace), 3),
            "confidence_basis": "relative_audio_fit_only",
            "audio_energy": round(100 * contrast, 1),
            "conversation_pace": round(100 * pace, 1),
            "active_fraction": round(coverage, 3), "dynamic_range_db": round(spread, 2),
            "overload_fraction": round(clipping, 4), "quote_quality": text_score,
            "laughter_detection": None, "emotional_intensity": None, "viral_potential": None,
            "note": "Lydvariasjon og pauser. Lytt etter sammenheng og avslutning før bruk."
        }

    @staticmethod
    def _text_context(transcript, start, end):
        if not transcript:
            return None, False
        phrases = []
        for row in transcript.get("segments", []):
            a, b = row.get("start"), row.get("end")
            if not isinstance(a, (float, int)) or not isinstance(b, (float, int)):
                continue
            if b <= start or a >= end:
                continue
            if a < start - .10 or b > end + .10:
                return None, True
            phrases.append(str(row.get("text", "")).strip())
        if not phrases:
            return None, False
        words = " ".join(phrases).strip()
        opens = not words.lower().startswith(("og ", "men ", "at ", "som ", "sånn at "))
        closes = words.endswith((".", "!", "?", "…"))
        answered = "?" in words[:-1] and words.endswith((".", "!"))
        return 20 + 25 * opens + 35 * closes + 20 * answered, False

    def score(self, start, end, transcript=None):
        if not 0 <= start < end <= self.duration:
            raise ClipError("Ugyldig intervall")
        if not self.phrases:
            return None
        return self._rate(start, end, .5, transcript)

    def select(self, count=3, minimum=MIN_SECONDS, maximum=MAX_SECONDS,
               transcript=None, ranked=True):
        limits(count, minimum, maximum)
        candidates = []
        for i, left in enumerate(self.phrases):
            # Prefer the complete turn over fragments of a longer exchange.
            start = max(0, left.start - min(4, left.before // 2)) * STEP
            last = bisect_left(self.starts, start + maximum, lo=i)
            if i and left.before < 10 and self.starts[i] - self.starts[i - 1] < maximum:
                continue
            for j in range(i, last):
                right = self.phrases[j]
                if j > i and right.before > 44:
                    break
                end = min(self.duration, (right.stop + min(6, right.after // 2)) * STEP)
                if end - start > maximum + 1e-6:
                    break
                if end - start < minimum - 1e-6:
                    continue
                if j + 1 < len(self.phrases) and right.after < 10:
                    continue
                open_gap = 20 if left.start <= 4 else left.before
                close_gap = 20 if right.stop >= len(self.levels) - 4 else right.after
                edge = .5 * (min(1, open_gap / 20) + min(1, close_gap / 20))
                # Consider weak boundaries only when a hard limit would split a turn.
                if j + 1 < len(self.phrases) and right.after < 17:
                    following = self.phrases[j + 1]
                    if following.stop * STEP - start < maximum:
                        continue
                item = self._rate(start, end, edge, transcript)
                if item:
                    candidates.append(item)
                if right.after >= 17 and end - start >= minimum:
                    break
        if ranked:
            candidates.sort(key=lambda x: (-x["total_score"], x["start"]))
        selected = []
        for item in candidates:
            if any(item["start"] < old["end"] and old["start"] < item["end"]
                   for old in selected):
                continue
            selected.append(item)
            if len(selected) >= count:
                break
        return selected
