import unicodedata
from pathlib import Path

from vodcc.pairing import pair


def names(jobs):
    return {job.video.name: [s.path.name for s in job.subtitles] for job in jobs}


def paths(*items):
    return [Path("/v") / item for item in items]


def test_same_names_and_language_suffix():
    jobs, left = pair(paths("드라마 1화.mp4", "드라마 10화.mp4"),
                      paths("드라마 1화.en.srt", "드라마 1화.srt", "드라마 10화.smi", "기타.srt"))
    assert names(jobs) == {"드라마 1화.mp4": ["드라마 1화.srt", "드라마 1화.en.srt"],
                           "드라마 10화.mp4": ["드라마 10화.smi"]}
    assert left == paths("기타.srt")
    assert not any(job.guessed for job in jobs)


def test_decomposed_hangul_names():
    jobs, left = pair(paths("영화.mp4"), paths(unicodedata.normalize("NFD", "영화") + ".srt"))
    assert not left and not jobs[0].guessed


def test_episode_numbers():
    jobs, left = pair(paths("Show.S01E01.1080p.x264.mkv", "Show.S01E02.1080p.x264.mkv"),
                      paths("쇼 2화.smi", "쇼 1화.smi"))
    assert names(jobs) == {"Show.S01E01.1080p.x264.mkv": ["쇼 1화.smi"],
                           "Show.S01E02.1080p.x264.mkv": ["쇼 2화.smi"]}
    assert all(job.guessed for job in jobs)


def test_ambiguous_is_left_alone():
    jobs, left = pair(paths("A 01.mp4", "B 01.mp4"), paths("C 01.srt"))
    assert names(jobs) == {"A 01.mp4": [], "B 01.mp4": []} and len(left) == 1


def test_different_season_is_not_paired():
    jobs, left = pair(paths("Show S02E01.mkv", "Show S02E02.mkv"), paths("Show S01E01.srt"))
    assert len(left) == 1


def test_single_pair_with_different_names():
    jobs, left = pair(paths("abc.mp4"), paths("xyz.srt"))
    assert names(jobs) == {"abc.mp4": ["xyz.srt"]} and jobs[0].guessed and not left
