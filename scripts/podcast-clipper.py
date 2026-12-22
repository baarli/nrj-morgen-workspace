#!/usr/bin/env python3
"""Fetch, inspect and cut local podcast material. Never publish media."""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import urllib.request
import xml.etree.ElementTree as ET

from podcast_media import (cut, digest, download, episode_key, job_lock,
                           staged, video, workspace, write_json)
from podcast_signal import ClipError, Signal, MAX_SECONDS, MIN_SECONDS, limits, probe

RSS_FEED = "https://rss.podplaystudio.com/4035.xml"
CACHE_DIR = Path(os.environ.get("PODCAST_CLIP_DIR", "/tmp/podcast-clips"))
CACHE_FILE = CACHE_DIR / "episodes.json"


def fetch_rss(allow_cache=True):
    try:
        with urllib.request.urlopen(RSS_FEED, timeout=30) as response:
            data = response.read(8 * 1024 * 1024 + 1)
        if len(data) > 8 * 1024 * 1024:
            raise ClipError("Episodelisten er for stor")
        episodes = []
        for item in ET.fromstring(data).findall(".//item"):
            enclosure = item.find("enclosure")
            episodes.append({
                "title": (item.findtext("title") or "Ukjent tittel").strip(),
                "description": item.findtext("description", ""),
                "pub_date": item.findtext("pubDate", ""),
                "guid": item.findtext("guid", "").strip(),
                "audio_url": enclosure.get("url", "") if enclosure is not None else "",
                "duration": item.findtext("{http://www.itunes.com/dtds/podcast-1.0.dtd}duration", "0"),
            })
        if not episodes:
            raise ClipError("Ingen episoder i dagens feed")
        workspace(CACHE_DIR)
        write_json(CACHE_FILE, episodes)
        return episodes
    except (OSError, ET.ParseError, ClipError) as exc:
        if allow_cache and CACHE_FILE.is_file() and not CACHE_FILE.is_symlink():
            print("Viser tidligere lagret liste", file=sys.stderr)
            return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        raise ClipError("Kunne ikke hente en aktuell episodeliste") from exc


def list_episodes(limit=10):
    episodes = fetch_rss()[:limit]
    for i, episode in enumerate(episodes, 1):
        print(f"{i}. {episode['title'][:80]}")
        print(f"   {episode['pub_date'][:16]}")
    return episodes


def save_episode(episode, directory):
    name = re.sub(r"[^\w-]+", "_", episode["title"]).strip("_")[:30] or "episode"
    path = workspace(directory) / f"{name}_{episode_key(episode)[:16]}.mp3"
    if path.is_file() and not path.is_symlink():
        try:
            probe(path)
            return path
        except ClipError:
            pass
    return download(episode["audio_url"], path)


def download_episode(episode_index=0, output_dir=None, quiet=False):
    episodes = fetch_rss(allow_cache=False)
    if not 0 <= episode_index < len(episodes):
        raise ClipError("Fant ikke episoden")
    return str(save_episode(episodes[episode_index], output_dir or CACHE_DIR))


def analyze_audio(filepath, count=3, minimum=MIN_SECONDS, maximum=MAX_SECONDS):
    limits(count, minimum, maximum)
    return Signal(filepath).select(count, minimum, maximum)


def create_clip(audio_path, start, end, output_path, text=None):
    return cut(audio_path, start, end, output_path)


def create_video(audio_path, text, output_path, template="default"):
    return video(audio_path, output_path, text, nrj=template == "nrj")


def get_latest_episode_info():
    episodes = fetch_rss(allow_cache=False)
    return episodes[0] if episodes else None


def completed(folder, identity):
    marker = folder / "episode.json"
    if not marker.is_file() or marker.is_symlink():
        return False
    try:
        row = json.loads(marker.read_text(encoding="utf-8"))
        if row["source"] != identity or not row["clips"]:
            return False
        proposal = folder / "moments.json"
        if proposal.is_symlink() or json.loads(proposal.read_text(encoding="utf-8")) != row["clips"]:
            return False
        for entry in row["clips"]:
            filename = entry["file"]
            if Path(filename).name != filename:
                return False
            path = folder / filename
            if path.is_symlink() or digest(path) != entry["sha256"]:
                return False
        return True
    except (ValueError, OSError, TypeError, KeyError):
        return False


def daily(local=None, directory=None, count=3, minimum=MIN_SECONDS, maximum=MAX_SECONDS):
    """Use a single feed snapshot and commit success only after every clip passes."""
    limits(count, minimum, maximum)
    base = workspace(directory or CACHE_DIR)
    with job_lock(base / datetime.now().strftime("%Y%m%d")) as folder:
        if local:
            source = Path(local).resolve()
            if source.parent == folder.resolve() and source.name in {
                "moments.json", "episode.json", "latest_episode.txt"
            }:
                raise ClipError("Ikke bruk arbeidsmappens kontrollfiler som rålyd")
            title, identity = source.stem, digest(source)
        else:
            episode = get_latest_episode_info()
            if not episode:
                raise ClipError("Fant ingen episode")
            title, identity = episode["title"], episode_key(episode)
        request = [identity, count, minimum, maximum]
        if completed(folder, request):
            print("Dagens klipp er allerede kontrollert")
            return 0
        if not local:
            source = save_episode(episode, folder)
        moments = analyze_audio(source, count, minimum, maximum)
        if not moments:
            write_json(folder / "moments.json", [], source)
            print("Ingen tydelige lydpartier. Lytt gjennom opptaket manuelt")
            return 0
        output = []
        with tempfile.TemporaryDirectory(prefix=".batch-", dir=folder) as batch:
            for i, item in enumerate(moments):
                target = Path(batch) / f"clip_{i}_review_{identity[:16]}.mp3"
                if (folder / target.name).resolve() == source:
                    raise ClipError("Velg en arbeidsmappe uten originalen")
                cut(source, item["start"], item["end"], target)
                output.append(dict(item, file=target.name, sha256=digest(target)))
            for item in output:
                os.replace(Path(batch) / item["file"], folder / item["file"])
        write_json(folder / "moments.json", output, source)
        with staged(folder / "latest_episode.txt", source) as path:
            path.write_text(title.strip() + "\n", encoding="utf-8")
        write_json(folder / "episode.json", {"source": request, "clips": output}, source)
        print(f"{len(output)} klipp klare for gjennomlytting")
        return len(output)


def review_status(directory=None):
    folder = Path(directory or CACHE_DIR) / datetime.now().strftime("%Y%m%d")
    proposals = folder / "moments.json"
    if not folder.exists():
        return "Ingen registrert produksjon i dag"
    with job_lock(folder):
        if proposals.is_symlink():
            raise ClipError("Ugyldig kontrollfil")
        if not proposals.is_file():
            return "Ingen fullført analyse i dag"
        rows = json.loads(proposals.read_text(encoding="utf-8"))
        if rows == []:
            return "0 tydelige lydpartier. Lytt manuelt"
        marker = folder / "episode.json"
        if not marker.is_file() or marker.is_symlink():
            raise ClipError("Klippene mangler ferdigkontroll")
        job = json.loads(marker.read_text(encoding="utf-8"))
        if not isinstance(job, dict) or not isinstance(rows, list) or not job.get("source"):
            raise ClipError("Ugyldig kontrollfil")
        if not completed(folder, job["source"]):
            raise ClipError("Dagens filer er endret eller ufullstendige")
        for row in rows:
            if abs(probe(folder / row["file"]) - row["duration"]) > .15:
                raise ClipError("Feil lydlengde i dagens klipp")
        if len(rows) == 1:
            return "1 kontrollert klipp til gjennomlytting"
        return f"{len(rows)} kontrollerte klipp til gjennomlytting"


def selection_args(parser):
    parser.add_argument("--clips", type=int, default=3)
    parser.add_argument("--min-duration", type=float, default=MIN_SECONDS)
    parser.add_argument("--max-duration", type=float, default=MAX_SECONDS)


def main():
    parser = argparse.ArgumentParser(description="Finn og klipp lokale podkastutkast")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("fetch-latest")
    commands.add_parser("status").add_argument("--output-dir")
    listing = commands.add_parser("list")
    listing.add_argument("--limit", type=int, default=10)
    fetch = commands.add_parser("download")
    fetch.add_argument("--episode-index", type=int, default=0)
    fetch.add_argument("--output-dir")
    fetch.add_argument("--quiet", action="store_true")
    analyze = commands.add_parser("analyze")
    analyze.add_argument("--file", required=True)
    analyze.add_argument("--output")
    selection_args(analyze)
    job = commands.add_parser("daily")
    job.add_argument("--file", help="Bruk en lokal fil uten å hente RSS")
    job.add_argument("--output-dir")
    selection_args(job)
    clip = commands.add_parser("create-clip")
    clip.add_argument("--file", required=True)
    clip.add_argument("--start", type=float, required=True)
    clip.add_argument("--end", type=float, required=True)
    clip.add_argument("--text")
    clip.add_argument("--output")
    movie = commands.add_parser("to-video")
    movie.add_argument("--audio", required=True)
    movie.add_argument("--text", required=True)
    movie.add_argument("--output", required=True)
    movie.add_argument("--template", choices=("default", "nrj"), default="default")
    args = parser.parse_args()
    try:
        if args.command == "fetch-latest":
            print(f"Hentet {len(fetch_rss(allow_cache=False))} episoder")
        elif args.command == "status":
            print(review_status(args.output_dir))
        elif args.command == "list":
            list_episodes(args.limit)
        elif args.command == "download":
            print(download_episode(args.episode_index, args.output_dir, args.quiet))
        elif args.command == "analyze":
            rows = analyze_audio(args.file, args.clips, args.min_duration, args.max_duration)
            if args.output:
                write_json(args.output, rows, args.file)
            print(json.dumps(rows, ensure_ascii=False))
        elif args.command == "daily":
            daily(args.file, args.output_dir, args.clips, args.min_duration, args.max_duration)
        elif args.command == "create-clip":
            target = args.output or f"clip_{args.start:g}_{args.end:g}.mp3"
            print(create_clip(args.file, args.start, args.end, target, args.text))
        elif args.command == "to-video":
            print(create_video(args.audio, args.text, args.output, args.template))
    except ClipError as exc:
        parser.error(str(exc))
    except (OSError, ValueError):
        parser.error("Kontroller filene og skrivetilgangen")


if __name__ == "__main__":
    main()
