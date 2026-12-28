import subprocess
from pathlib import Path

import pytest

from vodcc.ffmpeg import tool

SMI = """<SAMI><HEAD><STYLE TYPE="text/css"><!--
P { font-family: Arial; }
.KRCC { Name:Korean; lang:ko-KR; SAMIType:CC; }
.ENCC { Name:English; lang:en-US; SAMIType:CC; }
--></STYLE></HEAD><BODY>
<SYNC Start=1000><P Class=KRCC>안녕하세요<br>반갑습니다
<SYNC Start=1000><P Class=ENCC>Hello
<SYNC Start=2500><P Class=KRCC>&nbsp;
<SYNC Start=2500><P Class=ENCC>&nbsp;
<SYNC Start=3000><P Class=KRCC><font color=FFFF00>노란 <b>글씨</b></font>
<SYNC Start=3000><P Class=ENCC>Tom &amp; Jerry
<SYNC Start=4000><P Class=KRCC>&nbsp;
<SYNC Start=4000><P Class=ENCC>&nbsp;
</BODY></SAMI>
"""
SRT = "1\n00:00:01,000 --> 00:00:02,000\n안녕하세요\n\n2\n00:00:03,000 --> 00:00:04,500\n두 번째 줄\n"
ASS = """[Script Info]
ScriptType: v4.00+
PlayResX: 640

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,NanumGothic,36,&H0000FFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:02.50,Default,,0,0,0,,{\\an8}위쪽 자막, 쉼표 포함
"""


def make_video(path: Path, *args: str, seconds: int = 6) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    codecs = args or ("-c:v", "libx264", "-preset", "ultrafast", "-crf", "12", "-c:a", "aac")
    subprocess.run([
        tool("ffmpeg"), "-v", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=s=640x360:r=24:d={seconds}",
        "-f", "lavfi", "-i", f"sine=440:d={seconds}",
        "-pix_fmt", "yuv420p", *codecs, str(path)], check=True)
    return path


@pytest.fixture(autouse=True)
def private_log(tmp_path_factory, monkeypatch):
    folder = tmp_path_factory.mktemp("logs")
    monkeypatch.setenv("VODCC_LOG_DIR", str(folder))
    return folder


@pytest.fixture
def video(tmp_path):
    return make_video(tmp_path / "영상 [테스트]'1화.mp4")
