"""영상과 자막 짝짓기."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from vodcc.subtitles import LANGUAGE_CODES, SUBTITLE_EXTENSIONS, SubtitleInput

VIDEO_EXTENSIONS = {
    ".mp4", ".mkv", ".avi", ".mov", ".m4v", ".wmv", ".webm", ".ts", ".m2ts", ".mts",
    ".flv", ".mpg", ".mpeg", ".asf", ".3gp", ".ogv", ".vob",
}


@dataclass
class Job:
    video: Path
    subtitles: list[SubtitleInput] = field(default_factory=list)
    guessed: bool = False  # 이름이 정확히 같지 않아 회차 번호 등으로 짐작한 짝


def collect(inputs: list[Path]) -> tuple[list[Path], list[Path]]:
    """파일과 폴더(하위 폴더 포함)에서 영상과 자막을 골라낸다."""
    videos: dict[Path, None] = {}
    subtitles: dict[Path, None] = {}
    for item in inputs:
        files = sorted(item.rglob("*")) if item.is_dir() else [item]
        for file in files:
            if not file.is_file() or file.name.startswith("."):
                continue
            suffix = file.suffix.lower()
            if suffix in VIDEO_EXTENSIONS:
                videos[file.resolve()] = None
            elif suffix in SUBTITLE_EXTENSIONS:
                subtitles[file.resolve()] = None
    return list(videos), list(subtitles)


def pair(videos: list[Path], subtitles: list[Path]) -> tuple[list[Job], list[Path]]:
    """짝지은 작업 목록과, 짝을 찾지 못한 자막을 돌려준다."""
    jobs = [Job(video) for video in videos]
    left = []
    for subtitle in subtitles:
        exact = [job for job in jobs if _same_name(job.video, subtitle)]
        # 다른 폴더에 같은 이름이 있으면 같은 폴더를 우선한다.
        near = [job for job in exact if job.video.parent == subtitle.parent] or exact
        if len(near) == 1:
            near[0].subtitles.append(SubtitleInput(subtitle))
        else:
            left.append(subtitle)

    unmatched = [job for job in jobs if not job.subtitles]
    if len(jobs) == 1 and unmatched and len(left) == 1:
        jobs[0].subtitles.append(SubtitleInput(left.pop()))
        jobs[0].guessed = True
        return jobs, left

    still_left = []
    by_episode: dict[tuple, list[Job]] = {}
    for job in unmatched:
        if (key := _episode(job.video)) is not None:
            by_episode.setdefault((job.video.parent, key), []).append(job)
    for subtitle in left:
        candidates = by_episode.get((subtitle.parent, _episode(subtitle)), [])
        same_episode = [s for s in left if s.parent == subtitle.parent and _episode(s) == _episode(subtitle)]
        if len(candidates) == 1 and len(same_episode) == 1:
            candidates[0].subtitles.append(SubtitleInput(subtitle))
            candidates[0].guessed = True
        else:
            still_left.append(subtitle)
    for job in jobs:
        job.subtitles.sort(key=lambda s: (_suffix_language(job.video, s.path) or "kor") != "kor")
    return jobs, still_left


def _normal(text: str) -> str:
    # macOS에서 온 파일 이름은 한글 자모가 분리되어 있다.
    return unicodedata.normalize("NFC", text).casefold().strip()


def _suffix(video: Path, subtitle: Path) -> str | None:
    """자막 이름에서 영상 이름을 뺀 나머지. 영상 이름으로 시작하지 않으면 None."""
    base, name = _normal(video.stem), _normal(subtitle.stem)
    if name == base:
        return ""
    if name.startswith(base) and name[len(base)] in "._-":
        return name[len(base) + 1:]
    return None


def _suffix_language(video: Path, subtitle: Path) -> str | None:
    for word in re.split(r"[._\- ]", _suffix(video, subtitle) or ""):
        if word in LANGUAGE_CODES:
            return LANGUAGE_CODES[word]
    return None


def _same_name(video: Path, subtitle: Path) -> bool:
    suffix = _suffix(video, subtitle)
    return suffix is not None and (suffix == "" or _suffix_language(video, subtitle) is not None)


def _episode(path: Path) -> tuple[int, int] | None:
    """이름에서 (시즌, 회차)를 읽는다."""
    name = _normal(path.stem)
    season = re.search(r"(?<![a-z])s(\d{1,2})|(\d{1,2})\s*기|시즌\s*(\d{1,2})", name)
    season_number = int(next(g for g in season.groups() if g)) if season else 1
    for pattern in (r"(\d{1,4})\s*(?:화|회|편)", r"(?<![a-z])(?:s\d{1,2})?\s*ep?\.?\s*(\d{1,4})(?!\d)"):
        if match := re.search(pattern, name):
            return season_number, int(match.group(1))
    # 해상도·코덱·연도를 뺀 숫자가 딱 하나 남을 때만 회차로 본다.
    cleaned = re.sub(r"\d{3,4}[pi]\b|[xh]\.?26[45]|\d+bit|(?:19|20)\d{2}|\d+\s*기|시즌\s*\d+|s\d{1,2}", " ", name)
    numbers = re.findall(r"(?<![a-z\d])\d{1,3}(?![a-z\d])", cleaned)
    return (season_number, int(numbers[0])) if len(numbers) == 1 else None
