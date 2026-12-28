"""용량 줄이기: 짧은 구간을 미리 압축해 화질을 재고, 알맞은 압축 강도를 고른다."""

from __future__ import annotations

import re
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from vodcc import ffmpeg
from vodcc.ffmpeg import CancelToken, MediaInfo, VodccError
from vodcc.options import Settings

SAMPLE_SECONDS = 8.0
SAMPLE_POSITIONS = (0.2, 0.5, 0.8)
MAX_TRIES = 5
MIN_SAVING = 0.10  # 이보다 덜 줄면 원본 유지를 권한다

TARGET_VMAF = {"high": 97.0, "balanced": 95.0, "small": 92.0}


@dataclass(frozen=True)
class Codec:
    encoder: str
    presets: dict[str, str]
    start_crf: dict[str, int]  # 숫자가 클수록 용량이 작고 화질이 낮다
    crf_range: tuple[int, int]


CODECS = {
    "h265": Codec("libx265", {"fast": "fast", "medium": "medium", "slow": "slow"},
                  {"high": 20, "balanced": 23, "small": 26}, (14, 34)),
    "h264": Codec("libx264", {"fast": "fast", "medium": "medium", "slow": "slow"},
                  {"high": 18, "balanced": 21, "small": 24}, (12, 32)),
    "av1": Codec("libsvtav1", {"fast": "8", "medium": "6", "slow": "4"},
                 {"high": 26, "balanced": 32, "small": 38}, (16, 54)),
}

_X265_FORMATS = {"yuv420p", "yuvj420p", "yuv420p10le", "yuv422p", "yuv422p10le", "yuv444p", "yuv444p10le"}


@dataclass
class Analysis:
    crf: int
    metric: str  # VMAF 또는 SSIM
    score: float
    original_size: int
    predicted_size: int
    predicted_seconds: float
    target_met: bool = True

    @property
    def saving(self) -> float:
        """줄어드는 비율. 0.4면 40% 감소, 음수면 오히려 커진다."""
        return 1 - self.predicted_size / self.original_size if self.original_size else 0.0

    @property
    def worthwhile(self) -> bool:
        return self.saving >= MIN_SAVING


def format_size(size: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit in ("B", "KB") else f"{size:.1f} {unit}"
        size /= 1024
    raise AssertionError


def format_change(before: int, after: int) -> str:
    """10.0 MB → 4.0 MB (60% 감소)"""
    change = 1 - after / before if before else 0.0
    if abs(change) < 0.005:
        note = "거의 같음"
    else:
        note = f"{abs(change):.0%} {'감소' if change > 0 else '증가'}"
    return f"{format_size(before)} → {format_size(after)} ({note})"


def format_score(metric: str, score: float) -> str:
    return f"화질 {score:.1f}점" if metric == "VMAF" else f"화질 SSIM {score:.3f}"


def video_args(info: MediaInfo, settings: Settings, crf: int) -> list[str]:
    codec = CODECS[settings.codec]
    if not ffmpeg.has_encoder(codec.encoder):
        raise VodccError(f"설치된 FFmpeg가 {settings.codec.upper()} 압축을 지원하지 않습니다.")
    video = info.videos[0]
    source_format = video.get("pix_fmt", "yuv420p")
    if codec.encoder == "libx264":
        if is_hdr(info):
            raise VodccError("HDR 영상은 H.264로 압축하면 색이 바래집니다. 압축 방식을 H.265나 AV1로 바꿔 주세요.")
        pixel_format = "yuv420p"  # 기본 플레이어는 8비트 H.264만 재생한다
    elif codec.encoder == "libsvtav1":
        pixel_format = "yuv420p10le"
    elif source_format in _X265_FORMATS:
        pixel_format = source_format
    else:
        pixel_format = "yuv420p10le" if re.search(r"1[0-6](le|be)$", source_format) else "yuv420p"
    args = ["-c:v", codec.encoder, "-preset", codec.presets[settings.speed],
            "-crf", str(crf), "-pix_fmt", pixel_format]
    if codec.encoder == "libx265":
        args += ["-x265-params", "log-level=error"]
        if settings.container == "mp4":
            args += ["-tag:v", "hvc1"]  # 애플 기기에서 재생되려면 필요하다
    return args + _color_args(video)


def burn_args(info: MediaInfo, settings: Settings) -> list[str]:
    """용량은 신경 쓰지 않고 자막만 새길 때의 설정. 화질을 넉넉하게 잡는다."""
    ten_bit = "10" in info.videos[0].get("pix_fmt", "")
    # 어디서나 재생되는 H.264를 쓰되, 10비트·HDR은 색이 망가지지 않게 H.265로 둔다.
    codec = "h265" if ten_bit or is_hdr(info) else "h264"
    return video_args(info, replace(settings, codec=codec, speed="medium"), 18)


def is_hdr(info: MediaInfo) -> bool:
    return info.videos[0].get("color_transfer") in ("smpte2084", "arib-std-b67")


def _color_args(video: dict) -> list[str]:
    args = []
    for option, key in (("-color_primaries", "color_primaries"), ("-color_trc", "color_transfer"),
                        ("-colorspace", "color_space")):
        if video.get(key) not in (None, "unknown", "reserved"):
            args += [option, video[key]]
    return args


def warnings_for(info: MediaInfo) -> list[str]:
    video = info.videos[0]
    notes = []
    if is_hdr(info):
        notes.append("HDR 영상입니다. 돌비 비전·HDR10+의 장면별 밝기 정보는 압축하면 사라질 수 있습니다.")
    if video.get("field_order") in ("tt", "bb", "tb", "bt"):
        notes.append("방송용(비월 주사) 영상이라 압축 후 가로줄이 보일 수 있습니다. 결과를 꼭 확인해 주세요.")
    return notes


def samples_of(duration: float) -> list[tuple[float, float]]:
    """화질을 재 볼 (시작, 길이) 구간."""
    if duration <= SAMPLE_SECONDS * len(SAMPLE_POSITIONS) * 1.5:
        return [(0.0, duration)]
    return [(duration * position, SAMPLE_SECONDS) for position in SAMPLE_POSITIONS]


def analyze(info: MediaInfo, settings: Settings, cancel: CancelToken | None = None,
            on_progress: Callable[[float], None] | None = None,
            log: Callable[[str], None] = lambda line: None) -> Analysis:
    """영상 일부를 실제로 압축해 압축 강도(CRF), 예상 용량, 예상 시간을 구한다."""
    if info.duration <= 0:
        raise VodccError("영상 길이를 알 수 없어 예상 용량을 계산할 수 없습니다.")
    codec = CODECS[settings.codec]
    crf = codec.start_crf[settings.quality]
    use_vmaf = ffmpeg.has_filter("libvmaf")
    metric = "VMAF" if use_vmaf else "SSIM"
    target = TARGET_VMAF[settings.quality] if use_vmaf else None
    samples = samples_of(info.duration)
    tried: dict[int, tuple[float, float, float]] = {}

    video_index = info.videos[0]["index"]
    source_video = source_other = 0
    dropped = {s["index"] for s in info.of_type("video")} - {video_index}
    for start, length in samples:
        for index, size in ffmpeg.packet_sizes(info.path, start, length, cancel).items():
            if index == video_index:
                source_video += size
            elif index not in dropped:
                source_other += size
    def predict(encoded: float) -> int:
        return int(info.size * (encoded + source_other) / (source_video + source_other))

    if not source_video:
        raise VodccError("영상 데이터를 읽을 수 없어 예상 용량을 계산할 수 없습니다.")

    with tempfile.TemporaryDirectory(prefix="vodcc-") as folder:
        def attempt(value: int) -> float:
            base = len(tried) / MAX_TRIES

            def step(done: float) -> None:
                if on_progress:
                    on_progress(min(base + done / MAX_TRIES, 1.0))

            tried[value] = _try_crf(info, settings, value, samples, use_vmaf, Path(folder), cancel, step)
            log(f"화질 확인 {len(tried)}회: 압축 강도 {value} → {format_score(metric, tried[value][0])}, "
                f"예상 {format_change(info.size, predict(tried[value][1]))}")
            return tried[value][0]

        if target is None:
            attempt(crf)
        else:
            crf = _search(attempt, tried, target, crf, codec.crf_range)

    score, encoded, seconds = tried[crf]
    sampled = sum(length for _, length in samples)
    if on_progress:
        on_progress(1.0)
    return Analysis(
        crf=crf, metric=metric, score=score,
        original_size=info.size, predicted_size=predict(encoded),
        predicted_seconds=seconds / sampled * info.duration,
        target_met=target is None or score >= target,
    )


def _search(attempt: Callable[[int], float], tried: dict, target: float, start: int,
            limits: tuple[int, int]) -> int:
    """목표 점수를 지키는 가장 큰 CRF를 찾는다."""
    low, high = limits[0] - 1, limits[1] + 1  # low는 통과, high는 미달로 알려진 경계
    crf = start
    while len(tried) < MAX_TRIES and high - low > 1:
        score = attempt(crf)
        if score >= target:
            low = crf
        else:
            high = crf
        # CRF 1마다 점수가 0.7쯤 변한다고 보고 다음 후보를 고르되, 경계 안으로 제한한다.
        step = round((score - target) / 0.7)
        step = max(step, 1) if score >= target else min(step, -1)
        crf = min(max(crf + max(min(step, 8), -8), low + 1), high - 1)
    passed = [value for value, result in tried.items() if result[0] >= target]
    return max(passed) if passed else min(tried)


def _try_crf(info: MediaInfo, settings: Settings, crf: int, samples: list[tuple[float, float]],
             use_vmaf: bool, folder: Path, cancel: CancelToken | None,
             on_step: Callable[[float], None]) -> tuple[float, float, float]:
    """(평균 점수, 압축된 크기 합, 압축에 걸린 시간)"""
    total_score = total_size = total_time = 0.0
    index = info.videos[0]["index"]
    for number, (start, length) in enumerate(samples):
        encoded = folder / f"{crf}-{number}.mkv"
        section = ["-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", str(info.path)]
        began = time.monotonic()
        ffmpeg.run([*section, "-map", f"0:{index}", *video_args(info, settings, crf),
                    "-fps_mode", "passthrough", str(encoded)], cancel=cancel)
        total_time += time.monotonic() - began
        total_size += sum(ffmpeg.packet_sizes(encoded, 0, length + 1, cancel).values())
        on_step((number + 0.6) / len(samples))
        total_score += _score(encoded, section, index, use_vmaf, cancel) * length
        encoded.unlink()
        on_step((number + 1) / len(samples))
    return total_score / sum(length for _, length in samples), total_size, total_time


def _score(encoded: Path, section: list[str], index: int, use_vmaf: bool,
           cancel: CancelToken | None) -> float:
    # 시간이 아니라 순서로 프레임을 맞춘다. MKV는 시간을 1/1000초로 반올림해서,
    # 시간으로 맞추면 24fps 같은 영상에서 옆 프레임과 비교되어 점수가 크게 떨어진다.
    prepare = "format=yuv420p10le,settb=1/1000,setpts=N"
    metric = "libvmaf=n_threads=4" if use_vmaf else "ssim"
    log, _ = ffmpeg.run([
        "-i", str(encoded), *section, "-filter_complex",
        f"[0:v:0]{prepare}[a];[1:{index}]{prepare}[b];[a][b]{metric}",
        "-f", "null", "-",
    ], cancel=cancel, loglevel="info")
    match = re.search(r"VMAF score: ([\d.]+)" if use_vmaf else r"SSIM .*All:([\d.]+)", log)
    if not match:
        raise VodccError("화질 점수를 계산하지 못했습니다.")
    return float(match.group(1))
