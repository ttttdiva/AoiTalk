"""Validate locally playable MP4 and extract a JPEG frame using local tools."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


class AlbumVideoError(ValueError):
    """MP4 cannot be safely inspected or played."""


MOBILE_TARGET_BYTES = 1024**3


@dataclass(frozen=True)
class AlbumVideo:
    width: int
    height: int
    thumbnail: bytes
    codec: str = "h264"
    captured_at: datetime | None = None
    average_bitrate: float | None = None
    size_bytes: int = 0
    duration_seconds: float | None = None
    audio_tracks: int = 0

    def fits_mobile_frame(self) -> bool:
        return max(self.width, self.height) <= 1920 and min(self.width, self.height) <= 1080

    def needs_mobile_transcode(self) -> bool:
        return (
            self.codec == "hevc"
            or not self.fits_mobile_frame()
            or (self.average_bitrate is not None and self.average_bitrate > 12_000_000)
            or self.size_bytes > MOBILE_TARGET_BYTES
        )

    def video_maxrate(self) -> int:
        """Aim below 1 GiB on large clips, without crushing very long footage."""
        if self.size_bytes <= MOBILE_TARGET_BYTES or not self.duration_seconds:
            return 8_000_000
        budget = int(MOBILE_TARGET_BYTES * 0.9 * 8 / self.duration_seconds)
        return max(500_000, min(8_000_000, budget - 128_000 * self.audio_tracks))


_MP4_BRANDS = {
    b"isom",
    b"iso2",
    b"iso3",
    b"iso4",
    b"iso5",
    b"iso6",
    b"mp41",
    b"mp42",
    b"avc1",
    b"M4V ",
    b"MSNV",
}
_FORBIDDEN_BRANDS = {
    b"qt  ",
    b"heic",
    b"heix",
    b"hevc",
    b"hevx",
    b"mif1",
    b"msf1",
    b"avif",
    b"avis",
}


def looks_like_mp4(data: bytes) -> bool:
    if len(data) < 16 or data[4:8] != b"ftyp":
        return False
    size = int.from_bytes(data[:4], "big")
    if size < 16 or size > len(data) or size > 4096 or (size - 16) % 4:
        return False
    brands = {data[8:12], *(data[i : i + 4] for i in range(16, size, 4))}
    return bool(brands & _MP4_BRANDS) and not bool(brands & _FORBIDDEN_BRANDS)


def inspect_album_mp4(data: bytes, staging_directory: Path) -> AlbumVideo:
    """Inspect a bounded upload under the supplied owned directory."""
    stage = Path(staging_directory) / ("album-video-" + uuid.uuid4().hex)
    input_path = stage / "input.mp4"
    try:
        stage.mkdir()
        input_path.write_bytes(data)
        return inspect_album_mp4_path(input_path)
    finally:
        input_path.unlink(missing_ok=True)
        if stage.exists():
            stage.rmdir()


def inspect_album_mp4_path(input_path: Path, *, allow_hevc: bool = False) -> AlbumVideo:
    """Inspect a trusted immutable local file without reading it into memory."""
    try:
        with Path(input_path).open("rb") as stream:
            header = stream.read(4096)
    except OSError as exc:
        raise AlbumVideoError("動画を読み取れませんでした。") from exc
    if not looks_like_mp4(header):
        raise AlbumVideoError("対応する MP4 動画ではありません。")
    ffprobe, ffmpeg = shutil.which("ffprobe"), shutil.which("ffmpeg")
    if not ffprobe or not ffmpeg:
        raise AlbumVideoError("動画の確認に必要な FFmpeg が利用できません。")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        probe = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-protocol_whitelist",
                "file,pipe",
                "-f",
                "mov",
                "-enable_drefs",
                "0",
                "-use_absolute_path",
                "0",
                "-show_entries",
                "stream=codec_type,codec_name,width,height:stream_tags=creation_time:stream_side_data=rotation:format=duration:format_tags=creation_time",
                "-of",
                "json",
                str(input_path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=15,
            creationflags=flags,
            check=True,
        )
        info = json.loads(probe.stdout)
        streams = info.get("streams", [])
        videos = [s for s in streams if s.get("codec_type") == "video"]
        audios = [s for s in streams if s.get("codec_type") == "audio"]
        if (
            len(videos) != 1
            or videos[0].get("codec_name")
            not in ({"h264", "hevc"} if allow_hevc else {"h264"})
            or (
                videos[0].get("codec_name") == "h264"
                and any(s.get("codec_name") != "aac" for s in audios)
            )
        ):
            raise AlbumVideoError("H.264 映像と AAC 音声の MP4 を選んでください。")
        width, height = int(videos[0]["width"]), int(videos[0]["height"])
        if (
            width <= 0
            or height <= 0
            or width > 7680
            or height > 7680
            or width * height > 33_177_600
        ):
            raise AlbumVideoError("動画の画面サイズが対応範囲を超えています。")
        for side in videos[0].get("side_data_list", []):
            if abs(int(side.get("rotation", 0))) % 180 == 90:
                width, height = height, width
                break
        frame = subprocess.run(
            [
                ffmpeg,
                "-v",
                "error",
                "-protocol_whitelist",
                "file,pipe",
                "-f",
                "mov",
                "-enable_drefs",
                "0",
                "-use_absolute_path",
                "0",
                "-i",
                str(input_path),
                "-map",
                "0:v:0",
                "-frames:v",
                "1",
                "-vf",
                "scale=320:320:force_original_aspect_ratio=decrease",
                "-f",
                "image2pipe",
                "-vcodec",
                "mjpeg",
                "pipe:1",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=20,
            creationflags=flags,
            check=True,
        ).stdout
        if not frame.startswith(b"\xff\xd8") or len(frame) > 2 * 1024 * 1024:
            raise AlbumVideoError("動画のサムネイルを作成できませんでした。")
        captured = None
        raw_date = info.get("format", {}).get("tags", {}).get(
            "creation_time"
        ) or videos[0].get("tags", {}).get("creation_time")
        if isinstance(raw_date, str) and len(raw_date) <= 40:
            try:
                parsed = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
                if parsed.tzinfo is not None and 1900 <= parsed.year <= 2100:
                    captured = parsed.astimezone(timezone.utc).replace(tzinfo=None)
            except ValueError:
                pass
        try:
            duration = float(info.get("format", {}).get("duration", 0))
            duration = duration if math.isfinite(duration) and duration > 0 else None
            size = Path(input_path).stat().st_size
            bitrate = (
                size * 8 / duration if duration else None
            )
        except (TypeError, ValueError, OverflowError):
            size = Path(input_path).stat().st_size
            duration = None
            bitrate = None
        return AlbumVideo(
            width, height, frame, videos[0]["codec_name"], captured, bitrate,
            size, duration, len(audios),
        )
    except AlbumVideoError:
        raise
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ) as exc:
        raise AlbumVideoError(
            "動画を読み取れませんでした。MP4 ファイルを確認してください。"
        ) from exc


_transcode_lock = threading.Lock()


def transcode_album_mp4(
    source: Path, destination: Path, *, encoder: str = "libx264",
    maxrate: int = 8_000_000,
) -> None:
    """Produce a broadly playable MP4, serializing conversions in this process."""
    if encoder not in {"libx264", "h264_nvenc"}:
        raise AlbumVideoError("対応していない動画エンコーダーです。")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise AlbumVideoError("動画の変換に必要な FFmpeg が利用できません。")

    # FFmpeg autorotates before scaling. Fit the displayed orientation without enlarging it.
    shrink = "min(1,min(if(gte(iw,ih),1920,1080)/iw,if(gte(iw,ih),1080,1920)/ih))"
    scale = f"scale=w='trunc(iw*{shrink}/2)*2':h='trunc(ih*{shrink}/2)*2'"

    def run(codec: str) -> None:
        command = [
            ffmpeg,
            "-v",
            "error",
            "-protocol_whitelist",
            "file,pipe",
            "-f",
            "mov",
            "-enable_drefs",
            "0",
            "-use_absolute_path",
            "0",
            "-i",
            str(source),
            "-map",
            "0:v:0",
            "-map",
            "0:a?",
            "-map_metadata",
            "-1",
            "-vf",
            scale,
            "-c:v",
            codec,
            "-preset",
            "fast" if codec == "libx264" else "p4",
            "-pix_fmt",
            "yuv420p",
            *(
                ["-crf", "23"]
                if codec == "libx264"
                else ["-rc", "vbr", "-cq", "23", "-b:v", "0"]
            ),
            "-maxrate",
            str(maxrate),
            "-bufsize",
            str(maxrate * 2),
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            "-y",
            str(destination),
        ]
        subprocess.run(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=86400,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=True,
        )

    try:
        with _transcode_lock:
            try:
                run(encoder)
            except subprocess.CalledProcessError:
                if encoder != "h264_nvenc":
                    raise
                destination.unlink(missing_ok=True)
                run("libx264")
    except (OSError, subprocess.SubprocessError) as exc:
        destination.unlink(missing_ok=True)
        raise AlbumVideoError("動画を変換できませんでした。") from exc
