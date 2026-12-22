#!/usr/bin/env python3
"""
🎬 BAARLICLAW VIDEO TOOLKIT
Video-redigering og -behandling med ffmpeg
"""

import os
import sys
import subprocess
import logging
import math
import shutil
import tempfile
import json
import re
from typing import Optional, List, Tuple, Dict
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger("VideoToolkit")

@dataclass
class VideoInfo:
    """Video metadata"""
    path: str
    duration: float
    width: int
    height: int
    fps: float
    codec: str
    bitrate: int
    audio_codec: Optional[str] = None
    audio_bitrate: Optional[int] = None

class VideoProcessor:
    """Handle video operations with ffmpeg"""
    
    def __init__(self):
        self.ffmpeg_path = self._find_ffmpeg()
        if not self.ffmpeg_path:
            logger.error("ffmpeg not found! Install with: apt-get install ffmpeg")
    
    def _find_ffmpeg(self) -> Optional[str]:
        """Find ffmpeg binary"""
        return shutil.which("ffmpeg")

    def _run_ffmpeg(self, args: List[str], timeout: int = 300, cwd=None) -> Tuple[bool, str]:
        """Run ffmpeg command"""
        if not self.ffmpeg_path:
            return False, "ffmpeg not found"
        
        target = Path(args[-1]).absolute()
        if not target.suffix or target.is_symlink():
            return False, "Invalid destination"
        inputs = [Path(args[i + 1]).resolve() for i, option in enumerate(args) if option == "-i"]
        if target.resolve() in inputs or not all(path.is_file() for path in inputs):
            return False, "Choose local files and a separate output path"
        try:
            with tempfile.TemporaryDirectory(prefix=".video-", dir=target.parent) as directory:
                temp = Path(directory) / ("video" + target.suffix)
                cmd = [self.ffmpeg_path, "-v", "error", "-xerror", "-nostdin",
                       "-threads", "1", "-filter_threads", "1",
                       "-protocol_whitelist", "file,pipe", *args[:-1],
                       "-threads", "2", str(temp)]
                result = subprocess.run(cmd, capture_output=True, text=True,
                                        timeout=timeout, cwd=cwd)
                if result.returncode or not temp.is_file() or not temp.stat().st_size:
                    return False, "FFmpeg did not produce a valid file"
                os.replace(temp, target)
                return True, result.stdout
        except subprocess.TimeoutExpired:
            return False, "Timeout"
        except OSError:
            return False, "Unable to process the requested files"

    def get_info(self, video_path: str) -> Optional[VideoInfo]:
        """Get video metadata using ffprobe"""
        ffprobe = shutil.which("ffprobe")
        if not ffprobe or not Path(video_path).is_file():
            return None
        
        cmd = [
            ffprobe,
            '-v', 'quiet',
            '-print_format', 'json',
            '-show_format',
            '-show_streams',
            '-protocol_whitelist', 'file,pipe',
            str(Path(video_path).resolve())
        ]
        
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if result.returncode != 0:
                return None
            
            data = json.loads(result.stdout)
            
            # Find video stream
            video_stream = None
            audio_stream = None
            for stream in data.get('streams', []):
                if (stream['codec_type'] == 'video' and not video_stream and
                        not stream.get('disposition', {}).get('attached_pic')):
                    video_stream = stream
                elif stream['codec_type'] == 'audio' and not audio_stream:
                    audio_stream = stream
            
            if not video_stream:
                return None
            
            # Parse fps
            fps_str = video_stream.get('avg_frame_rate')
            if not fps_str or fps_str == '0/0':
                fps_str = video_stream.get('r_frame_rate', '0/1')
            if '/' in fps_str:
                num, den = fps_str.split('/')
                fps = float(num) / float(den) if float(den) != 0 else 0
            else:
                fps = float(fps_str)
            
            return VideoInfo(
                path=video_path,
                duration=float(video_stream.get('duration') or data['format'].get('duration') or 0),
                width=video_stream.get('width', 0),
                height=video_stream.get('height', 0),
                fps=fps,
                codec=video_stream.get('codec_name', 'unknown'),
                bitrate=int(video_stream.get('bit_rate') or 0),
                audio_codec=audio_stream.get('codec_name') if audio_stream else None,
                audio_bitrate=int(audio_stream.get('bit_rate') or 0) if audio_stream else None
            )
            
        except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError):
            logger.error('Failed to get video info')
            return None
    
    def trim(self, input_path: str, output_path: str, 
             start: float, duration: float) -> bool:
        """
        Trim video segment
        
        Args:
            input_path: Source video
            output_path: Output video
            start: Start time in seconds
            duration: Duration in seconds
        """
        info = self.get_info(input_path)
        if (not info or not math.isfinite(start + duration) or start < 0 or duration <= 0
                or start + duration > info.duration + .001):
            return False
        # Decode at the requested timestamp, including between keyframes.
        args = [
            '-ss', str(start), '-i', str(Path(input_path).resolve()),
            '-t', str(duration), '-map', '0:v:0', '-map', '0:a:0?',
            '-map_metadata', '-1', output_path
        ]

        success, error = self._run_ffmpeg(args)
        if success:
            logger.info(f"Trimmed: {output_path}")
            return True
        else:
            logger.error(f"Trim failed: {error}")
            return False
    
    def resize(self, input_path: str, output_path: str,
               width: Optional[int] = None, height: Optional[int] = None,
               maintain_aspect: bool = True) -> bool:
        """
        Resize video
        
        Args:
            input_path: Source video
            output_path: Output video
            width: New width (optional)
            height: New height (optional)
            maintain_aspect: Keep aspect ratio
        """
        if (not width and not height) or any(v is not None and (type(v) is not int or v <= 0)
                                            for v in (width, height)):
            return False
        if maintain_aspect and width and height:
            scale = (f"{width}:{height}:force_original_aspect_ratio=decrease:"
                     "force_divisible_by=2,setsar=1")
        elif maintain_aspect:
            scale = f"{width or -2}:{height or -2}"
        else:
            scale = f"{width or 'iw'}:{height or 'ih'},setsar=1"

        args = [
            '-i', input_path,
            '-vf', f'scale={scale}',
            '-c:a', 'copy',
            '-y',
            output_path
        ]
        
        success, error = self._run_ffmpeg(args)
        if success:
            logger.info(f"Resized: {output_path}")
            return True
        else:
            logger.error(f"Resize failed: {error}")
            return False
    
    def extract_audio(self, input_path: str, output_path: str,
                      format: str = 'mp3', bitrate: str = '192k') -> bool:
        """Extract audio from video"""
        args = [
            '-i', input_path,
            '-vn',  # No video
            '-c:a', 'libmp3lame' if format == 'mp3' else 'aac',
            '-b:a', bitrate,
            '-y',
            output_path
        ]
        
        success, error = self._run_ffmpeg(args)
        if success:
            logger.info(f"Audio extracted: {output_path}")
            return True
        else:
            logger.error(f"Audio extraction failed: {error}")
            return False
    
    def create_thumbnail(self, input_path: str, output_path: str,
                        time: float = 0) -> bool:
        """Extract thumbnail at specific time"""
        args = [
            '-i', input_path,
            '-ss', str(time),
            '-vframes', '1',
            '-q:v', '2',
            '-y',
            output_path
        ]
        
        success, error = self._run_ffmpeg(args)
        if success:
            logger.info(f"Thumbnail created: {output_path}")
            return True
        else:
            logger.error(f"Thumbnail failed: {error}")
            return False
    
    def concatenate(self, input_paths: List[str], output_path: str) -> bool:
        """Concatenate multiple videos"""
        paths = [Path(path).resolve() for path in input_paths]
        if (not paths or Path(output_path).resolve() in paths or
                any(not p.is_file() or any(c in str(p) for c in "\r\n") for p in paths)):
            return False
        streams = [self.get_info(str(path)) for path in paths]
        if any(not stream for stream in streams):
            return False
        formats = {(i.width, i.height, i.codec, i.audio_codec, round(i.fps, 3)) for i in streams}
        if len(formats) != 1:
            logger.error("Normalize source formats before concatenation")
            return False
        # Split decoder contexts so priming samples in the next AAC file cannot
        # move timestamps backwards at the join. No shared concat file is needed.
        args, chain, pads = [], [], []
        audio = bool(streams[0].audio_codec)
        for index, (path, stream) in enumerate(zip(paths, streams)):
            if not math.isfinite(stream.duration) or stream.duration <= 0:
                return False
            if index:
                args += ["-threads", "1", "-protocol_whitelist", "file,pipe"]
            args += ["-i", str(path)]
            chain.append(f"[{index}:v:0]setpts=PTS-STARTPTS[v{index}]")
            pads.append(f"[v{index}]")
            if audio:
                chain.append(f"[{index}:a:0]aresample=48000,apad,atrim=duration={stream.duration},"
                             f"asetpts=N/SR/TB[a{index}]")
                pads.append(f"[a{index}]")
        output = "[video][sound]" if audio else "[video]"
        chain.append("".join(pads) + f"concat=n={len(paths)}:v=1:a={int(audio)}" + output)
        args += ["-filter_complex_threads", "1", "-filter_complex", ";".join(chain),
                 "-map", "[video]"]
        if audio:
            args += ["-map", "[sound]", "-b:a", "192k"]
        if Path(output_path).suffix.lower() in {".mp4", ".mov", ".m4v"}:
            args += ["-c:v", "libx264", "-crf", "17"]
        success, error = self._run_ffmpeg([*args, output_path])
        if success:
            logger.info(f"Concatenated: {output_path}")
            return True
        else:
            logger.error(f"Concatenation failed: {error}")
            return False
    
    def add_text_overlay(self, input_path: str, output_path: str,
                        text: str, x: int = 10, y: int = 10,
                        font_size: int = 24, color: str = 'white') -> bool:
        """Add text overlay to video"""
        if (not re.fullmatch(r"(?:[A-Za-z]+|#[0-9a-fA-F]{6,8})", color) or
                any(type(value) is not int for value in (x, y, font_size)) or font_size <= 0):
            return False
        with tempfile.TemporaryDirectory(prefix="overlay-") as folder:
            (Path(folder) / "title.txt").write_text(text, encoding="utf-8")
            drawtext = (f"drawtext=textfile=title.txt:expansion=none:x={x}:y={y}:"
                        f"fontsize={font_size}:fontcolor={color}")
            args = ['-i', str(Path(input_path).resolve()), '-vf', drawtext,
                    '-c:a', 'copy', str(Path(output_path).absolute())]
            success, error = self._run_ffmpeg(args, cwd=folder)

        if success:
            logger.info(f"Text overlay added: {output_path}")
            return True
        else:
            logger.error(f"Text overlay failed: {error}")
            return False
    
    def create_short(self, input_path: str, output_path: str,
                    start: float, duration: float = 60,
                    target_resolution: Tuple[int, int] = (1080, 1920)) -> bool:
        """
        Create vertical short (TikTok/Reels/Shorts format)
        
        Args:
            input_path: Source video
            output_path: Output video
            start: Start time
            duration: Clip duration (default 60s)
            target_resolution: Output resolution (default 1080x1920 vertical)
        """
        width, height = target_resolution
        
        info = self.get_info(input_path)
        if (not info or not math.isfinite(start + duration) or not 0 <= start < info.duration
                or duration <= 0 or any(type(v) is not int or v < 2 or v % 2
                                       for v in (width, height))):
            return False
        duration = min(duration, info.duration - start)
        # Cover the target without stretching or cropping beyond a portrait source.
        filter_complex = (
            f"scale={width}:{height}:force_original_aspect_ratio=increase:"
            f"force_divisible_by=2,crop={width}:{height},setsar=1"
        )

        args = [
            '-ss', str(start), '-i', str(Path(input_path).resolve()),
            '-t', str(duration),
            '-vf', filter_complex,
            '-c:a', 'aac',
            '-b:a', '192k',
            '-map_metadata', '-1',
            output_path
        ]

        success, error = self._run_ffmpeg(args)
        if success:
            logger.info(f"Short created: {output_path}")
            return True
        else:
            logger.error(f"Short creation failed: {error}")
            return False
    
    def compress(self, input_path: str, output_path: str,
                target_size_mb: Optional[float] = None,
                crf: int = 23) -> bool:
        """
        Compress video
        
        Args:
            input_path: Source video
            output_path: Output video
            target_size_mb: Target size in MB (optional)
            crf: Constant Rate Factor (lower = better quality, 18-28 range)
        """
        if target_size_mb:
            # Calculate bitrate for target size
            info = self.get_info(input_path)
            if info and info.duration > 0 and math.isfinite(target_size_mb) and target_size_mb > 0:
                target_bitrate = int((target_size_mb * 8 * 1024 * 1024) / info.duration)
                video_bitrate = int(target_bitrate * 0.9)  # 90% for video
                audio_bitrate = int(target_bitrate * 0.1)  # 10% for audio
                
                args = [
                    '-i', input_path,
                    '-b:v', str(video_bitrate),
                    '-b:a', str(audio_bitrate),
                    '-y',
                    output_path
                ]
            else:
                return False
        else:
            args = [
                '-i', input_path,
                '-crf', str(crf),
                '-preset', 'medium',
                '-y',
                output_path
            ]
        
        success, error = self._run_ffmpeg(args)
        if success:
            logger.info(f"Compressed: {output_path}")
            return True
        else:
            logger.error(f"Compression failed: {error}")
            return False

# === CONVENIENCE FUNCTIONS ===
def quick_trim(input_path: str, output_path: str, start: float, duration: float) -> bool:
    """Quick video trim"""
    processor = VideoProcessor()
    return processor.trim(input_path, output_path, start, duration)

def quick_resize(input_path: str, output_path: str, width: int, height: int) -> bool:
    """Quick video resize"""
    processor = VideoProcessor()
    return processor.resize(input_path, output_path, width, height)

def extract_thumbnail(input_path: str, output_path: str, time: float = 0) -> bool:
    """Quick thumbnail extraction"""
    processor = VideoProcessor()
    return processor.create_thumbnail(input_path, output_path, time)

def create_vertical_short(input_path: str, output_path: str, start: float) -> bool:
    """Quick vertical short creation"""
    processor = VideoProcessor()
    return processor.create_short(input_path, output_path, start)

# === TESTING ===
if __name__ == "__main__":
    print("🎬 BaarliClaw Video Toolkit - Testing")
    print("=" * 50)
    
    processor = VideoProcessor()
    
    if not processor.ffmpeg_path:
        print("❌ ffmpeg not found - install with: apt-get install ffmpeg")
        sys.exit(1)
    
    print(f"✅ ffmpeg found: {processor.ffmpeg_path}")
    
    if len(sys.argv) > 1:
        info = processor.get_info(sys.argv[1])
        if not info:
            sys.exit("Kan ikke lese videofilen")
        print(f"{info.width} × {info.height} · {info.duration:.2f} s · {info.fps:.2f} fps")
