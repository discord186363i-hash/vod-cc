import subprocess
import threading
import time

import pytest
from conftest import ASS, SMI, SRT, make_video

from vodcc import compress, ffmpeg
from vodcc.cli import main
from vodcc.ffmpeg import Cancelled, CancelToken, VodccError, probe, tool
from vodcc.options import OPTIONS, Settings
from vodcc.pairing import Job
from vodcc.process import NothingToDo, process
from vodcc.subtitles import SubtitleInput


def subtitle(folder, name, text, encoding="utf-8", **options):
    path = folder / name
    path.write_bytes(text.encode(encoding))
    return SubtitleInput(path, **options)


def extract(path, index=0, fmt="srt"):
    return subprocess.run([tool("ffmpeg"), "-v", "error", "-i", str(path), "-map", f"0:s:{index}",
                           "-f", fmt, "-"], capture_output=True, check=True).stdout.decode("utf-8")


def first_cue(path):
    """영상의 첫 장면을 기준으로 첫 자막이 나오는 시간(초). 플레이어에서 보이는 싱크와 같다."""
    def start(stream):
        out = subprocess.run([tool("ffprobe"), "-v", "error", "-select_streams", stream, "-show_entries",
                              "packet=pts_time,size", "-of", "csv=p=0", str(path)],
                             capture_output=True, check=True, text=True).stdout
        rows = [line.split(",") for line in out.split()]
        return min(float(row[0]) for row in rows if int(row[1]) > 2)  # MP4의 빈 자막은 2바이트다
    return start("s:0") - start("v:0")


def video_hash(path):
    return subprocess.run([tool("ffmpeg"), "-v", "error", "-i", str(path), "-map", "0:v:0", "-f", "md5", "-"],
                          capture_output=True, check=True).stdout


def folder_files(folder):
    return sorted(p.name for p in folder.iterdir())


@pytest.mark.parametrize("container", ["mkv", "mp4"])
def test_merge_smi(video, tmp_path, container):
    before = video.read_bytes()
    result = process(Job(video, [subtitle(tmp_path, "a.smi", SMI, "cp949")]), Settings(container=container))
    info = probe(result.output)
    assert [s["tags"]["language"] for s in info.subtitles] == ["kor", "eng"]
    assert [s["disposition"]["default"] for s in info.subtitles] == [1, 0]
    text = extract(result.output)
    assert "안녕하세요\n반갑습니다" in text.replace("\r", "")
    assert first_cue(result.output) == pytest.approx(1.0, abs=0.002)
    assert video_hash(result.output) == video_hash(video)  # 화질 손실이 없다
    assert video.read_bytes() == before


def test_ass_style_is_kept_in_mkv(video, tmp_path):
    result = process(Job(video, [subtitle(tmp_path, "a.ass", ASS)]), Settings())
    text = extract(result.output, fmt="ass")
    assert "NanumGothic" in text and "{\\an8}위쪽 자막, 쉼표 포함" in text


def test_vtt_offset_and_autoshow_off(video, tmp_path):
    vtt = "WEBVTT\n\n00:01.000 --> 00:02.000\nhello\n"
    result = process(Job(video, [subtitle(tmp_path, "a.vtt", vtt, offset_ms=700)]), Settings(autoshow="off"))
    assert "hello" in extract(result.output)
    assert first_cue(result.output) == pytest.approx(1.7, abs=0.002)
    assert probe(result.output).subtitles[0]["disposition"]["default"] == 0


def test_existing_subtitles_and_no_overwrite(video, tmp_path):
    first = process(Job(video, [subtitle(tmp_path, "a.srt", SRT)]), Settings(container="mp4"))
    again = process(Job(video, [subtitle(tmp_path, "a.srt", SRT)]), Settings(container="mp4"))
    assert again.output.name.endswith("(2).mp4")
    english = [subtitle(tmp_path, "b.srt", SRT.replace("안녕하세요", "Hello"), language="eng")]
    kept = probe(process(Job(first.output, english), Settings()).output)
    assert [s["tags"]["language"] for s in kept.subtitles] == ["eng", "kor"]
    assert [s["disposition"]["default"] for s in kept.subtitles] == [1, 0]
    removed = probe(process(Job(first.output, english), Settings(existing="remove")).output)
    assert len(removed.subtitles) == 1


def test_avi_and_incompatible_mp4(tmp_path):
    avi = make_video(tmp_path / "옛날.avi", "-c:v", "mpeg4", "-bf", "2", "-q:v", "3", "-c:a", "pcm_s16le")
    subs = [subtitle(tmp_path, "a.srt", SRT)]
    assert process(Job(avi, subs), Settings()).output.exists()
    result = process(Job(avi, subs), Settings(container="mp4"))
    assert probe(result.output).audios[0]["codec_name"] == "aac" and result.warnings
    wmv = make_video(tmp_path / "옛날.wmv", "-c:v", "wmv2", "-c:a", "wmav2")
    assert process(Job(wmv, subs), Settings()).output.exists()
    with pytest.raises(VodccError, match="MKV"):
        process(Job(wmv, subs), Settings(container="mp4"))


@pytest.mark.parametrize("container", ["mkv", "mp4"])
def test_broadcast_ts_keeps_sync(tmp_path, container):
    """TS는 시작 시간이 0이 아니다. 그래도 자막은 첫 장면 기준으로 맞아야 한다."""
    video = make_video(tmp_path / "방송.ts")
    result = process(Job(video, [subtitle(tmp_path, "a.srt", SRT)]), Settings(container=container))
    assert first_cue(result.output) == pytest.approx(1.0, abs=0.05)


def test_failure_leaves_no_files(video, tmp_path):
    broken = tmp_path / "깨진.mp4"
    broken.write_bytes(b"not a video")
    before = folder_files(tmp_path)
    for job in (Job(video), Job(broken)):
        with pytest.raises(VodccError):
            process(job, Settings())
    assert folder_files(tmp_path) == before


@pytest.mark.parametrize("codec,name", [("h265", "hevc"), ("av1", "av1")])
def test_compress_and_merge(video, tmp_path, codec, name):
    settings = Settings(mode="both", codec=codec, speed="fast", quality="small", container="mp4")
    stages = []
    result = process(Job(video, [subtitle(tmp_path, "a.srt", SRT)]), settings,
                     lambda stage, done: stages.append((stage, done)))
    info = probe(result.output)
    assert result.compressed and result.output_size < result.original_size
    assert info.videos[0]["codec_name"] == name and len(info.subtitles) == 1
    assert {"화질 확인", "압축", "완료"} <= {stage for stage, _ in stages}
    assert all(0 <= done <= 1 for _, done in stages)


def test_prediction_is_close(tmp_path):
    video = make_video(tmp_path / "a.mp4", seconds=60)
    settings = Settings(mode="compress", speed="fast")
    analysis = compress.analyze(probe(video), settings)
    result = process(Job(video), settings, analysis=analysis)
    assert result.output_size == pytest.approx(analysis.predicted_size, rel=0.25)


@pytest.mark.parametrize("rate", ["24", "24000/1001", "30000/1001"])
def test_score_compares_matching_frames(tmp_path, rate):
    """거의 손실 없이 압축했다면 어떤 프레임 속도에서도 점수가 높아야 한다."""
    video = make_video(tmp_path / "a.mp4", "-r", rate, "-c:v", "libx264", "-preset", "ultrafast", "-crf", "12",
                       "-c:a", "aac")
    vmaf = ffmpeg.has_filter("libvmaf")
    score, _, _ = compress._try_crf(probe(video), Settings(mode="compress", speed="fast"), 14, [(1.0, 3.0)],
                                    vmaf, tmp_path, None, lambda done: None)
    assert score > (97 if vmaf else 0.985)


def test_already_small_video_is_kept(tmp_path):
    small = make_video(tmp_path / "작은.mp4", "-c:v", "libx265", "-crf", "40", "-x265-params", "log-level=error",
                       "-c:a", "aac")
    with pytest.raises(NothingToDo):
        process(Job(small), Settings(mode="compress", speed="fast"))
    merged = process(Job(small, [subtitle(tmp_path, "a.srt", SRT)]), Settings(mode="both", speed="fast"))
    assert not merged.compressed and merged.warnings and video_hash(merged.output) == video_hash(small)
    assert process(Job(small), Settings(mode="compress", speed="fast", skip_small="force")).compressed


def test_cancel_cleans_up(tmp_path):
    video = make_video(tmp_path / "a.mp4", seconds=60)
    analysis = compress.Analysis(10, "VMAF", 99, 100, 10, 1)
    before = folder_files(tmp_path)
    token = CancelToken()
    threading.Timer(1.0, token.cancel).start()
    began = time.monotonic()
    with pytest.raises(Cancelled):
        process(Job(video), Settings(mode="compress", speed="slow", skip_small="force"),
                cancel=token, analysis=analysis)
    assert time.monotonic() - began < 5
    assert folder_files(tmp_path) == before


def test_search_finds_largest_passing_crf():
    for best in (16, 23, 30):
        tried = {}

        def attempt(crf):
            tried[crf] = (95 + (best - crf) * 0.8, 0, 0)
            return tried[crf][0]

        assert compress._search(attempt, tried, 95, 23, (14, 34)) == best


def test_every_option_is_described(capsys):
    assert main(["options"]) == 0
    printed = capsys.readouterr().out
    for option in OPTIONS:
        assert option.description in printed
        for choice in option.choices:
            assert choice.description in printed and len(choice.description) > 10


def test_cli_folder(tmp_path, capsys):
    for number in (1, 2):
        make_video(tmp_path / "시즌" / f"쇼 {number}화.mp4", seconds=5)
        subtitle(tmp_path / "시즌", f"쇼 {number}화.srt", SRT, "cp949")
    assert main(["run", str(tmp_path / "시즌"), "-o", str(tmp_path / "결과"), "--offset", "0.5"]) == 0
    assert folder_files(tmp_path / "결과") == ["쇼 1화_자막포함.mkv", "쇼 2화_자막포함.mkv"]
    assert first_cue(tmp_path / "결과" / "쇼 1화_자막포함.mkv") == pytest.approx(1.5, abs=0.002)
    assert ffmpeg.probe(tmp_path / "결과" / "쇼 2화_자막포함.mkv").subtitles
