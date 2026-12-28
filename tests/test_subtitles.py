import pytest
from conftest import ASS, SMI, SRT

from vodcc.ffmpeg import VodccError
from vodcc.subtitles import SubtitleInput, decode, guess_language, load


def write(tmp_path, name, text, encoding="utf-8"):
    path = tmp_path / name
    path.write_bytes(text.encode(encoding))
    return path


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "cp949", "utf-16", "utf-16-le", "utf-16-be"])
def test_korean_encodings(encoding):
    assert decode(SRT.encode(encoding)) == SRT


def test_damaged_korean_is_still_readable():
    assert "안녕하세요" in decode(SRT.encode("cp949") + b"\xff\xff\n")


def test_wrong_manual_encoding_is_reported():
    with pytest.raises(VodccError):
        decode(SRT.encode("cp949"), "utf-8")


def test_smi_splits_languages(tmp_path):
    korean, english = load(SubtitleInput(write(tmp_path, "a.smi", SMI, "cp949")))
    assert (korean.language, english.language) == ("kor", "eng")
    assert korean.text == (
        "1\n00:00:01,000 --> 00:00:02,500\n안녕하세요\n반갑습니다\n\n"
        '2\n00:00:03,000 --> 00:00:04,000\n<font color="#FFFF00">노란 <b>글씨</b></font>\n')
    assert "Tom & Jerry" in english.text and english.cues == 2


def test_smi_without_class_or_ending(tmp_path):
    text = "<SAMI><BODY><SYNC Start=5000><P>마지막<SYNC Start=1000><P>처음</BODY></SAMI>"
    (track,) = load(SubtitleInput(write(tmp_path, "a.smi", text)))
    assert "00:00:01,000 --> 00:00:05,000\n처음" in track.text
    assert "00:00:05,000 --> 00:00:10,000\n마지막" in track.text


def test_srt_shift_drops_cues_before_start(tmp_path):
    (track,) = load(SubtitleInput(write(tmp_path, "a.srt", SRT), offset_ms=-2500))
    assert track.cues == 1
    assert "안녕하세요" not in track.text
    assert "00:00:00,500 --> 00:00:02,000\n두 번째 줄" in track.text
    assert not track.text.startswith("1\n")


def test_vtt_and_ass_shift(tmp_path):
    vtt = "WEBVTT\n\n00:01.000 --> 00:02.000 align:start\nhello there\n"
    (track,) = load(SubtitleInput(write(tmp_path, "a.vtt", vtt), offset_ms=500))
    assert "00:00:01.500 --> 00:00:02.500 align:start" in track.text and track.format == "vtt"
    (track,) = load(SubtitleInput(write(tmp_path, "a.ass", ASS), offset_ms=1250))
    assert "Dialogue: 0,0:00:02.25,0:00:03.75,Default" in track.text
    assert "{\\an8}위쪽 자막, 쉼표 포함" in track.text


def test_language(tmp_path):
    assert load(SubtitleInput(write(tmp_path, "a.en.srt", SRT)))[0].language == "eng"
    assert load(SubtitleInput(write(tmp_path, "b.srt", SRT)))[0].language == "kor"
    assert guess_language("こんにちは 世界") == "jpn"
    assert guess_language("你好世界") == "chi"
    assert guess_language("Hello") == "eng"


def test_empty_subtitle_is_reported(tmp_path):
    with pytest.raises(VodccError):
        load(SubtitleInput(write(tmp_path, "a.srt", "아무 내용 없음")))
