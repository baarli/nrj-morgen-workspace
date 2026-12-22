#!/usr/bin/env python3
"""Rank local podcast excerpts by measured sound and optional transcript boundaries."""

import argparse
import os
from pathlib import Path
import re

from podcast_media import write_json
from podcast_signal import ClipError, Signal, MIN_SECONDS, MAX_SECONDS


class PerfectClipFinder:
    """Compatibility interface for manual and scheduled analysis."""

    def __init__(self, audio_path):
        self.audio_path = Path(audio_path)
        self.signal = Signal(audio_path)
        self.duration = self.signal.duration
        self.segments = []
        self.transcript = None

    def score_segment(self, start, end):
        return self.signal.score(start, end, self.transcript)

    def find_perfect_clips(self, num_clips=3, min_duration=MIN_SECONDS,
                           max_duration=MAX_SECONDS):
        self.segments = self.signal.select(num_clips, min_duration, max_duration,
                                           transcript=self.transcript)
        return self.segments

    def transcribe(self, model_size="base"):
        # Never trigger a model download from the clipping job.
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", model_size):
            raise ClipError("Ugyldig modellnavn")
        cache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
        model_path = cache / "whisper" / (model_size + ".pt")
        if not model_path.is_file():
            raise ClipError("Ønsket lokal Whisper-modell mangler")
        try:
            import whisper
            model = whisper.load_model(str(model_path.resolve()))
            data = model.transcribe(str(self.audio_path), language="no")
        except (ImportError, OSError, RuntimeError) as exc:
            raise ClipError("Kunne ikke bruke den lokale talemodellen") from exc
        if not data.get("segments"):
            raise ClipError("Fant ingen tidsfestede tekstpartier")
        self.transcript = data
        write_json(self.audio_path.with_suffix(".json"), data, self.audio_path)
        return data

    def generate_report(self, clips):
        rows = [f"Lydanalyse · {self.duration:.1f} sekunder"]
        if not clips:
            rows.append("Ingen tydelige lydpartier innenfor valgt lengde. Lytt manuelt.")
        for index, clip in enumerate(clips, 1):
            rows.append(f"{index}. {clip['start']:.2f}–{clip['end']:.2f} s · "
                        f"lydpoeng {clip['total_score']:.0f}/100 · "
                        f"nivåvariasjon {clip['dynamic_range_db']:.1f} dB")
        rows.append("Kontroller sammenheng, latter, rettigheter og avslutning før bruk.")
        return "\n".join(rows)


def main():
    parser = argparse.ArgumentParser(description="Finn lydbaserte klippforslag")
    parser.add_argument("audio_file")
    parser.add_argument("--clips", type=int, default=3)
    parser.add_argument("--min-duration", type=float, default=MIN_SECONDS)
    parser.add_argument("--max-duration", type=float, default=MAX_SECONDS)
    parser.add_argument("--transcribe", action="store_true", help="Bruk lokal Whisper-modell")
    parser.add_argument("--output")
    args = parser.parse_args()
    try:
        finder = PerfectClipFinder(args.audio_file)
        if args.transcribe:
            if args.output and Path(args.output).resolve() == finder.audio_path.with_suffix(".json").resolve():
                raise ClipError("Velg ulike filer til transkripsjon og klippforslag")
            finder.transcribe()
        clips = finder.find_perfect_clips(args.clips, args.min_duration, args.max_duration)
        if args.output:
            write_json(args.output, clips, args.audio_file)
        print(finder.generate_report(clips))
        return clips
    except ClipError as exc:
        parser.error(str(exc))
    except (OSError, ValueError):
        parser.error("Kontroller den lokale filen og skrivetilgangen")


if __name__ == "__main__":
    main()
