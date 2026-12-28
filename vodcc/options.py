"""사용자가 고르는 옵션과 그 설명.

화면(gui)과 명령어(cli)가 모두 이 정의를 읽는다. 설명을 고치려면 여기만 고치면 된다.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from pathlib import Path


@dataclass(frozen=True)
class Choice:
    key: str
    label: str
    description: str


@dataclass(frozen=True)
class Option:
    key: str
    label: str
    description: str
    choices: tuple[Choice, ...]
    compress_only: bool = False

    @property
    def default(self) -> str:
        """첫 번째 선택지가 기본값이다."""
        return self.choices[0].key

    def choice(self, key: str) -> Choice:
        for choice in self.choices:
            if choice.key == key:
                return choice
        raise KeyError(f"{self.key}: {key}")


OPTIONS: tuple[Option, ...] = (
    Option(
        "mode", "작업", "무엇을 할지 고릅니다.",
        (
            Choice("merge", "자막 합치기",
                   "영상은 그대로 두고 자막만 넣습니다. 화질 손실이 없고 빠릅니다."),
            Choice("compress", "용량 줄이기",
                   "영상을 다시 압축해 용량을 줄입니다. 자막은 넣지 않으며, 시간이 오래 걸립니다."),
            Choice("both", "자막 합치기 + 용량 줄이기",
                   "자막을 넣으면서 용량도 줄입니다. 압축 때문에 시간이 오래 걸립니다."),
        ),
    ),
    Option(
        "container", "저장 형식", "결과 파일의 종류입니다.",
        (
            Choice("mkv", "MKV (추천)",
                   "자막의 글꼴·색·위치가 유지됩니다. PC로 볼 때 가장 좋습니다."),
            Choice("mp4", "MP4",
                   "휴대폰·TV에서 잘 열립니다. 대신 자막의 글꼴·색·위치는 사라질 수 있습니다."),
        ),
    ),
    Option(
        "method", "자막 넣는 방법", "재생할 프로그램에 맞춰 고릅니다.",
        (
            Choice("soft", "따로 넣기 (추천)",
                   "화질 손실이 없고 빠르며, 자막을 켜고 끌 수 있습니다. VLC·팟플레이어처럼 자막을 지원하는 "
                   "프로그램용입니다. Windows 기본 플레이어에서는 안 보일 수 있습니다."),
            Choice("burn", "영상에 새기기",
                   "Windows 기본 플레이어를 포함해 어디서나 보입니다. 맨 위 자막 하나를 화면에 새기며, 끌 수 "
                   "없습니다. 영상을 다시 만들어야 해서 오래 걸리고 용량이 달라집니다."),
        ),
    ),
    Option(
        "autoshow", "자막 표시", "영상을 열었을 때 자막이 바로 보일지 정합니다.",
        (
            Choice("on", "자동으로 켜기 (추천)",
                   "목록 맨 위의 자막이 기본으로 켜집니다. 재생 중에 끌 수 있습니다."),
            Choice("off", "꺼진 상태로 넣기",
                   "자막은 들어 있지만, 재생 프로그램에서 직접 켜야 보입니다. MKV에서만 됩니다."),
        ),
    ),
    Option(
        "existing", "원래 있던 자막", "영상 안에 이미 들어 있는 자막을 어떻게 할지 정합니다.",
        (
            Choice("keep", "남겨 두기 (추천)", "이미 들어 있던 자막도 함께 보관합니다."),
            Choice("remove", "빼기", "이미 들어 있던 자막은 결과 파일에 넣지 않습니다."),
        ),
    ),
    Option(
        "quality", "화질 기준", "화질을 얼마나 지키면서 줄일지 정합니다.",
        (
            Choice("balanced", "균형 (추천)",
                   "보통 시청에서 원본과 차이를 느끼기 어려운 수준입니다. (화질 점수 95 목표)"),
            Choice("high", "화질 우선",
                   "큰 화면으로 볼 때나 보관용으로 좋습니다. 용량은 덜 줄어듭니다. (화질 점수 97 목표)"),
            Choice("small", "용량 우선",
                   "용량을 더 줄입니다. 자세히 보면 차이가 보일 수 있습니다. (화질 점수 92 목표)"),
        ),
        compress_only=True,
    ),
    Option(
        "codec", "압축 방식", "영상을 압축하는 기술입니다.",
        (
            Choice("h265", "H.265 (추천)",
                   "용량이 잘 줄고 최근 기기 대부분에서 재생됩니다. Windows 기본 플레이어는 추가 코덱이 "
                   "필요할 수 있습니다."),
            Choice("h264", "H.264",
                   "Windows 기본 플레이어를 포함해 거의 모든 기기에서 재생됩니다. 대신 용량은 덜 줄어듭니다."),
            Choice("av1", "AV1",
                   "보통 H.265보다 더 작아집니다. 오래된 TV·휴대폰에서는 재생되지 않을 수 있습니다."),
        ),
        compress_only=True,
    ),
    Option(
        "speed", "압축 속도", "시간을 더 쓸수록 같은 화질에서 용량이 작아집니다.",
        (
            Choice("medium", "보통 (추천)", "시간과 용량의 균형이 좋습니다."),
            Choice("fast", "빠르게", "빨리 끝나지만 용량이 조금 더 큽니다."),
            Choice("slow", "꼼꼼하게", "용량이 가장 작지만 몇 배 더 오래 걸릴 수 있습니다."),
        ),
        compress_only=True,
    ),
    Option(
        "audio", "소리", "소리도 함께 줄일지 정합니다.",
        (
            Choice("copy", "그대로 두기 (추천)", "원본 음질을 그대로 유지합니다."),
            Choice("aac", "AAC로 줄이기",
                   "소리 용량도 줄입니다. 고음질 음원이 든 영상에서 효과가 크지만 음질이 조금 떨어집니다."),
        ),
        compress_only=True,
    ),
    Option(
        "skip_small", "효과가 작을 때", "미리 확인했을 때 10%도 줄지 않는 영상의 처리 방법입니다.",
        (
            Choice("skip", "압축하지 않기 (추천)",
                   "괜히 화질만 떨어지지 않도록 원본 화질을 유지합니다. 넣을 자막이 있으면 자막만 합칩니다."),
            Choice("force", "그래도 압축하기", "조금이라도 줄이고 싶을 때 고릅니다."),
        ),
        compress_only=True,
    ),
)

OPTIONS_BY_KEY = {option.key: option for option in OPTIONS}


def _default(key: str):
    return field(default=OPTIONS_BY_KEY[key].default)


@dataclass
class Settings:
    mode: str = _default("mode")
    container: str = _default("container")
    method: str = _default("method")
    autoshow: str = _default("autoshow")
    existing: str = _default("existing")
    quality: str = _default("quality")
    codec: str = _default("codec")
    speed: str = _default("speed")
    audio: str = _default("audio")
    skip_small: str = _default("skip_small")
    output_dir: Path | None = None  # None이면 원본 영상과 같은 폴더

    def __post_init__(self) -> None:
        for item in fields(self):
            if item.name in OPTIONS_BY_KEY:
                OPTIONS_BY_KEY[item.name].choice(getattr(self, item.name))

    @property
    def merges(self) -> bool:
        return self.mode in ("merge", "both")

    @property
    def burns(self) -> bool:
        return self.merges and self.method == "burn"

    @property
    def compresses(self) -> bool:
        return self.mode in ("compress", "both")
