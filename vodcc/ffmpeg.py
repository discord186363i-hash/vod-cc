"""FFmpeg/FFprobe 찾기, 실행, 진행률, 취소."""

from __future__ import annotations

import functools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class VodccError(Exception):
    """사용자에게 그대로 보여줄 수 있는 오류."""


class Cancelled(Exception):
    pass


class CancelToken:
    """다른 스레드에서 cancel()을 부르면 실행 중인 FFmpeg를 바로 멈춘다."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancelled = False
        self._process: subprocess.Popen | None = None

    def cancel(self) -> None:
        with self._lock:
            self._cancelled = True
            if self._process and self._process.poll() is None:
                self._process.kill()

    @property
    def cancelled(self) -> bool:
        return self._cancelled

    def check(self) -> None:
        if self._cancelled:
            raise Cancelled()

    def attach(self, process: subprocess.Popen | None) -> None:
        with self._lock:
            self._process = process
            if process and self._cancelled:
                process.kill()


@functools.lru_cache(maxsize=None)
def tool(name: str) -> str:
    """ffmpeg 또는 ffprobe의 경로. 지정 폴더, 함께 배포된 파일, PATH 순으로 찾는다."""
    filename = name + (".exe" if os.name == "nt" else "")
    folders = []
    if custom := os.environ.get("VODCC_FFMPEG_DIR"):
        folders.append(Path(custom))
    if getattr(sys, "frozen", False):
        folders.append(Path(getattr(sys, "_MEIPASS", ".")) / "ffmpeg")
        folders.append(Path(sys.executable).parent)
    folders.append(Path(__file__).resolve().parent.parent / "ffmpeg")
    for folder in folders:
        if (folder / filename).is_file():
            return str(folder / filename)
    if found := shutil.which(name):
        return found
    raise VodccError(f"{name}을(를) 찾을 수 없습니다. FFmpeg를 설치한 뒤 다시 실행해 주세요.")


@functools.lru_cache(maxsize=None)
def has_filter(name: str) -> bool:
    out = _capture([tool("ffmpeg"), "-hide_banner", "-filters"])
    return any(line.split()[1:2] == [name] for line in out.splitlines())


@functools.lru_cache(maxsize=None)
def has_encoder(name: str) -> bool:
    out = _capture([tool("ffmpeg"), "-hide_banner", "-encoders"])
    return any(line.split()[1:2] == [name] for line in out.splitlines())


def _capture(command: list[str], cancel: CancelToken | None = None) -> str:
    process = subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        encoding="utf-8", errors="replace", creationflags=NO_WINDOW,
    )
    if cancel:
        cancel.attach(process)
    try:
        out, err = process.communicate()
    finally:
        if cancel:
            cancel.attach(None)
    if cancel:
        cancel.check()
    if process.returncode:
        raise VodccError(last_lines(err) or "FFmpeg 실행에 실패했습니다.")
    return out


def last_lines(text: str, count: int = 4) -> str:
    return "\n".join([line for line in text.splitlines() if line.strip()][-count:])


@dataclass
class MediaInfo:
    path: Path
    duration: float
    size: int
    streams: list[dict]

    def of_type(self, kind: str) -> list[dict]:
        return [s for s in self.streams if s.get("codec_type") == kind]

    @property
    def videos(self) -> list[dict]:
        """표지 그림을 뺀 진짜 영상만."""
        return [s for s in self.of_type("video") if not is_cover(s)]

    @property
    def audios(self) -> list[dict]:
        return self.of_type("audio")

    @property
    def subtitles(self) -> list[dict]:
        return self.of_type("subtitle")


def is_cover(stream: dict) -> bool:
    return bool(stream.get("disposition", {}).get("attached_pic"))


def probe(path: Path, cancel: CancelToken | None = None) -> MediaInfo:
    if not path.is_file():
        raise VodccError(f"파일을 찾을 수 없습니다: {path}")
    try:
        data = json.loads(_capture([
            tool("ffprobe"), "-v", "error", "-of", "json", "-show_format", "-show_streams", str(path),
        ], cancel))
    except VodccError as error:
        raise VodccError(f"영상 파일을 읽을 수 없습니다: {path.name}\n{error}") from error
    return MediaInfo(
        path=path,
        duration=_float(data.get("format", {}).get("duration")),
        size=path.stat().st_size,
        streams=data.get("streams", []),
    )


def packet_sizes(path: Path, start: float, length: float,
                 cancel: CancelToken | None = None) -> dict[int, int]:
    """구간 안에 있는 데이터 크기를 스트림 번호별로 더한다."""
    out = _capture([
        tool("ffprobe"), "-v", "error", "-of", "json",
        "-read_intervals", f"{start:.3f}%{start + length + 2:.3f}",
        "-show_entries", "packet=stream_index,pts_time,dts_time,size", str(path),
    ], cancel)
    totals: dict[int, int] = {}
    for packet in json.loads(out).get("packets", []):
        when = _float(packet.get("pts_time", packet.get("dts_time")), default=-1.0)
        if start <= when < start + length:
            index = packet["stream_index"]
            totals[index] = totals.get(index, 0) + int(packet["size"])
    return totals


def _float(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def run(args: list[str], *, duration: float = 0.0,
        on_progress: Callable[[float, int], None] | None = None,
        cancel: CancelToken | None = None, loglevel: str = "error",
        cwd: Path | None = None) -> tuple[str, int]:
    """FFmpeg를 실행하고 (로그, 처리한 프레임 수)를 돌려준다.

    on_progress에는 진행률(0~1)과 지금까지 저장한 크기를 넘긴다.
    """
    if cancel:
        cancel.check()
    command = [tool("ffmpeg"), "-hide_banner", "-nostdin", "-y", "-loglevel", loglevel,
               "-nostats", "-progress", "pipe:1", *args]
    frames = written = 0
    # 로그가 많아도 파이프가 막히지 않도록 stderr는 임시 파일로 받는다.
    with tempfile.TemporaryFile() as log:
        process = subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log,
            encoding="utf-8", errors="replace", creationflags=NO_WINDOW, cwd=cwd,
        )
        if cancel:
            cancel.attach(process)
        try:
            for line in process.stdout:
                key, _, value = line.strip().partition("=")
                if key == "frame" and value.strip().isdigit():
                    frames = int(value)
                elif key == "total_size" and value.strip().isdigit():
                    written = int(value)
                elif key == "out_time_us" and duration > 0 and on_progress:
                    done = _float(value) / 1_000_000 / duration
                    on_progress(min(max(done, 0.0), 1.0), written)
            process.wait()
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stdout.close()
            if cancel:
                cancel.attach(None)
        log.seek(0)
        text = log.read().decode("utf-8", errors="replace")
    if cancel:
        cancel.check()
    if process.returncode:
        raise VodccError("영상 처리에 실패했습니다.\n" + last_lines(text))
    return text, frames
