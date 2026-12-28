"""작업 하나를 처음부터 끝까지 처리한다: 자막 준비 → (압축 확인) → 합치기 → 검사 → 저장."""

from __future__ import annotations

import os
import shutil
import tempfile
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from vodcc import compress, ffmpeg, subtitles
from vodcc.compress import Analysis
from vodcc.ffmpeg import CancelToken, MediaInfo, VodccError
from vodcc.options import Settings
from vodcc.pairing import Job
from vodcc.subtitles import Track

Progress = Callable[[str, float], None]

_TEXT_SUBTITLES = {"subrip", "srt", "ass", "ssa", "webvtt", "mov_text", "text"}
_IMAGE_SUBTITLES = {"hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle"}
_MP4_VIDEO = {"h264", "hevc", "av1", "vp9", "mpeg4", "mpeg2video", "mpeg1video"}
_MP4_AUDIO = {"aac", "mp3", "ac3", "eac3", "alac", "opus", "flac"}


@dataclass
class Result:
    output: Path
    original_size: int
    output_size: int
    compressed: bool
    subtitle_count: int
    warnings: list[str] = field(default_factory=list)


class NothingToDo(VodccError):
    """할 일이 없어 건너뛴 경우. 실패가 아니다."""


def process(job: Job, settings: Settings, on_progress: Progress | None = None,
            cancel: CancelToken | None = None, analysis: Analysis | None = None) -> Result:
    report = on_progress or (lambda stage, done: None)
    report("파일 확인", 0.0)
    info = ffmpeg.probe(job.video, cancel)
    if not info.videos:
        raise VodccError(f"영상이 들어 있지 않은 파일입니다: {job.video.name}")

    warnings: list[str] = []
    tracks: list[Track] = []
    if settings.merges:
        for source in job.subtitles:
            tracks += subtitles.load(source)
        if not tracks and settings.mode == "merge":
            raise VodccError("넣을 자막이 없습니다. 자막 파일을 추가해 주세요.")
        if not tracks:
            warnings.append("짝이 맞는 자막이 없어 용량만 줄였습니다.")
        if settings.container == "mp4" and any(track.format == "ass" for track in tracks):
            warnings.append("MP4라서 자막의 글꼴·색·위치가 단순해집니다. 유지하려면 MKV를 고르세요.")

    crf = None
    if settings.compresses:
        if analysis is None:
            analysis = compress.analyze(info, settings, cancel, lambda done: report("화질 확인", done))
        if not analysis.worthwhile and settings.skip_small == "skip":
            if not tracks:
                raise NothingToDo("압축해도 거의 줄지 않아 건너뛰었습니다. 원본을 그대로 쓰세요.")
            warnings.append("압축해도 거의 줄지 않아 원본 화질 그대로 자막만 합쳤습니다.")
        else:
            crf = analysis.crf
            warnings += compress.warnings_for(info)
            if not analysis.target_met:
                warnings.append("이 영상은 목표 화질 점수에 조금 못 미칩니다. 결과를 확인해 주세요.")

    folder = settings.output_dir or job.video.parent
    try:
        folder.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(folder).free
    except OSError as error:
        raise VodccError(f"저장 폴더를 쓸 수 없습니다: {folder}") from error
    expected = analysis.predicted_size if crf is not None else info.size
    if free < expected * 1.05:
        raise VodccError(f"저장 공간이 부족합니다. 약 {format_size(int(expected * 1.05))}가 필요합니다.")

    # 다 만들고 검사까지 끝난 뒤에만 진짜 이름을 붙인다. 원본은 건드리지 않는다.
    partial = folder / f".vodcc-{uuid.uuid4().hex[:8]}.{settings.container}"
    try:
        with tempfile.TemporaryDirectory(prefix="vodcc-") as temp:
            command, subtitle_count, notes = build_command(info, tracks, settings, crf, Path(temp), partial)
            stage = "압축" if crf is not None else "합치기"
            ffmpeg.run(command, duration=info.duration, cancel=cancel,
                       on_progress=lambda done: report(stage, done))
            size = partial.stat().st_size
            if crf is not None and size >= info.size and settings.skip_small == "skip":
                if not tracks:
                    raise NothingToDo("압축한 결과가 원본보다 커서 저장하지 않았습니다. 원본을 그대로 쓰세요.")
                warnings.append("압축한 결과가 원본보다 커서 원본 화질 그대로 자막만 합쳤습니다.")
                crf = None
                command, subtitle_count, notes = build_command(
                    info, tracks, settings, None, Path(temp), partial)
                ffmpeg.run(command, duration=info.duration, cancel=cancel,
                           on_progress=lambda done: report("합치기", done))
            warnings += notes
        report("결과 검사", 0.0)
        verify(info, partial, subtitle_count, cancel)
        name = job.video.stem + ("_자막포함" if tracks else "") + ("_압축" if crf is not None else "")
        output = _publish(partial, folder, name, settings.container)
    finally:
        partial.unlink(missing_ok=True)
    report("완료", 1.0)
    return Result(output, info.size, output.stat().st_size, crf is not None, len(tracks), warnings)


def build_command(info: MediaInfo, tracks: list[Track], settings: Settings, crf: int | None,
                  temp: Path, output: Path) -> tuple[list[str], int, list[str]]:
    """FFmpeg 인자, 결과에 들어갈 자막 수, 안내 문구를 만든다."""
    mp4 = settings.container == "mp4"
    notes: list[str] = []
    inputs = ["-fflags", "+genpts", "-i", str(info.path)]
    maps: list[str] = []
    codecs: list[str] = []

    # 영상
    videos = info.videos if crf is None else info.videos[:1]
    for number, stream in enumerate(videos):
        maps += ["-map", f"0:{stream['index']}"]
        if crf is not None:
            continue
        name = stream.get("codec_name", "")
        if mp4 and name not in _MP4_VIDEO:
            raise VodccError(f"이 영상({name})은 MP4에 그대로 넣을 수 없습니다. 저장 형식을 MKV로 바꾸거나 "
                             "용량 줄이기를 함께 선택해 주세요.")
        codecs += [f"-c:v:{number}", "copy"]
        if mp4 and name == "hevc":
            codecs += [f"-tag:v:{number}", "hvc1"]
        if name == "mpeg4" and info.path.suffix.lower() in (".avi", ".divx"):
            codecs += [f"-bsf:v:{number}", "mpeg4_unpack_bframes"]
    if crf is not None:
        codecs += compress.video_args(info, settings, crf)
    if len(info.videos) != len(info.of_type("video")):
        notes.append("파일에 들어 있던 표지 그림은 빠졌습니다.")

    # 소리
    for number, stream in enumerate(info.audios):
        maps += ["-map", f"0:{stream['index']}"]
        name = stream.get("codec_name", "")
        shrink = crf is not None and settings.audio == "aac" and name != "aac"
        if shrink or (mp4 and name not in _MP4_AUDIO):
            channels = int(stream.get("channels") or 2)
            codecs += [f"-c:a:{number}", "aac", f"-b:a:{number}", f"{min(max(channels, 2) * 80, 512)}k"]
            if not shrink:
                notes.append(f"소리({name})가 MP4와 맞지 않아 AAC로 바꿨습니다.")
        elif name in ("pcm_bluray", "pcm_dvd"):
            codecs += [f"-c:a:{number}", "flac"]  # 손실 없는 변환
        else:
            codecs += [f"-c:a:{number}", "copy"]

    # 새 자막을 먼저, 원래 있던 자막을 그 뒤에 둔다.
    count = 0
    autoshow = settings.autoshow == "on"
    for track in tracks:
        path = temp / f"subtitle{count}.{track.format}"
        path.write_text(track.text, encoding="utf-8", newline="\n")
        inputs += ["-i", str(path)]
        maps += ["-map", f"{count + 1}:0"]
        if mp4:
            codec = "mov_text"
        else:
            codec = "srt" if track.format == "vtt" else "copy"
        title = "handler_name" if mp4 else "title"
        codecs += [f"-c:s:{count}", codec,
                   f"-metadata:s:s:{count}", f"language={track.language}",
                   f"-metadata:s:s:{count}", f"{title}={track.title}",
                   f"-disposition:s:{count}", "default" if autoshow and count == 0 else "0"]
        count += 1

    for stream in info.subtitles if settings.existing == "keep" else []:
        name = stream.get("codec_name", "")
        if name in _TEXT_SUBTITLES:
            codec = "mov_text" if mp4 else ("srt" if name in ("mov_text", "text") else "copy")
        elif name in _IMAGE_SUBTITLES and not mp4:
            codec = "copy"
        else:
            notes.append(f"원래 있던 자막 하나({name or '알 수 없는 형식'})는 "
                         f"{settings.container.upper()}에 넣을 수 없어 빠졌습니다.")
            continue
        maps += ["-map", f"0:{stream['index']}"]
        codecs += [f"-c:s:{count}", codec]
        if tracks:
            # 새 자막과 기본값이 겹치지 않게 '기본' 표시만 지운다.
            flags = [flag for flag, on in stream.get("disposition", {}).items() if on and flag != "default"]
            codecs += [f"-disposition:s:{count}", "+".join(flags) or "0"]
        count += 1

    if mp4:
        codecs += ["-movflags", "+faststart"]
    else:
        # ASS 자막이 쓰는 글꼴 파일
        for stream in info.of_type("attachment"):
            maps += ["-map", f"0:{stream['index']}"]
            codecs += ["-c:t", "copy"]
    command = [*inputs, *maps, "-map_metadata", "0", "-map_chapters", "0", *codecs,
               "-max_muxing_queue_size", "4096", str(output)]
    return command, count, notes


def verify(source: MediaInfo, output: Path, subtitle_count: int, cancel: CancelToken | None = None) -> None:
    """빠진 것이 없는지, 끝부분까지 재생되는지 확인한다."""
    result = ffmpeg.probe(output, cancel)
    if not result.videos or len(result.audios) != len(source.audios) or len(result.subtitles) != subtitle_count:
        raise VodccError("결과 검사 실패: 영상·소리·자막 중 빠진 것이 있어 저장하지 않았습니다.")
    if result.duration < source.duration - max(1.0, source.duration * 0.01):
        raise VodccError("결과 검사 실패: 결과가 원본보다 짧아 저장하지 않았습니다.")
    start = max(source.duration - 10, 0)
    if not _frames_after(result, start, cancel) and _frames_after(source, start, cancel):
        raise VodccError("결과 검사 실패: 영상 끝부분이 재생되지 않아 저장하지 않았습니다.")


def _frames_after(info: MediaInfo, start: float, cancel: CancelToken | None) -> int:
    _, frames = ffmpeg.run(["-ss", f"{start:.3f}", "-i", str(info.path), "-map",
                            f"0:{info.videos[0]['index']}", "-f", "null", "-"], cancel=cancel)
    return frames


def _publish(partial: Path, folder: Path, name: str, extension: str) -> Path:
    """이미 있는 파일을 덮어쓰지 않고 이름을 붙인다."""
    number = 1
    while True:
        target = folder / (f"{name}.{extension}" if number == 1 else f"{name} ({number}).{extension}")
        if not os.path.lexists(target):
            partial.rename(target)
            return target
        number += 1


def format_size(size: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit in ("B", "KB") else f"{size:.1f} {unit}"
        size /= 1024
    raise AssertionError


def format_time(seconds: float) -> str:
    minutes = round(seconds / 60)
    if minutes < 1:
        return "1분 미만"
    return f"약 {minutes // 60}시간 {minutes % 60}분" if minutes >= 60 else f"약 {minutes}분"


def describe(analysis: Analysis) -> str:
    """예상 결과를 한 줄로 설명한다."""
    score = f"{analysis.score:.1f}점" if analysis.metric == "VMAF" else f"SSIM {analysis.score:.3f}"
    sizes = f"{format_size(analysis.original_size)} → 약 {format_size(analysis.predicted_size)}"
    if analysis.saving < 0:
        change = "오히려 커짐"
    else:
        change = f"{analysis.saving:.0%} 감소"
    text = f"{sizes} ({change}), 화질 {score}, 예상 시간 {format_time(analysis.predicted_seconds)}"
    if not analysis.target_met:
        text += " · 목표 화질에 조금 못 미칩니다"
    return text if analysis.worthwhile else text + " · 원본 유지를 권합니다"
