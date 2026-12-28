"""자막 읽기: 인코딩 판별, SMI 변환, 싱크 조절, 언어 추정."""

from __future__ import annotations

import codecs
import html
import re
from dataclasses import dataclass
from pathlib import Path

from vodcc.ffmpeg import VodccError

SUBTITLE_EXTENSIONS = {".srt", ".ass", ".ssa", ".smi", ".sami", ".vtt"}

LANGUAGE_NAMES = {
    "kor": "한국어", "eng": "English", "jpn": "日本語", "chi": "中文", "und": "자막",
}
LANGUAGE_CODES = {
    "ko": "kor", "kr": "kor", "kor": "kor", "korean": "kor", "한국어": "kor", "한글": "kor",
    "en": "eng", "eng": "eng", "english": "eng", "영어": "eng",
    "ja": "jpn", "jp": "jpn", "jpn": "jpn", "japanese": "jpn", "일본어": "jpn",
    "zh": "chi", "cn": "chi", "chi": "chi", "zho": "chi", "chs": "chi", "cht": "chi",
    "chinese": "chi", "중국어": "chi",
}
ENCODINGS = ("utf-8", "cp949", "utf-16", "cp932", "gb18030", "cp1252")


@dataclass
class SubtitleInput:
    """사용자가 넣은 자막 파일 하나와 그 설정. None은 '자동'을 뜻한다."""

    path: Path
    language: str | None = None
    offset_ms: int = 0  # 양수면 자막이 늦게, 음수면 빨리 나온다
    encoding: str | None = None


@dataclass
class Track:
    """영상에 넣을 준비가 끝난 UTF-8 자막 하나."""

    text: str
    format: str  # srt, ass, vtt
    language: str
    cues: int

    @property
    def title(self) -> str:
        return LANGUAGE_NAMES.get(self.language, self.language)


def decode(data: bytes, encoding: str | None = None) -> str:
    if encoding:
        try:
            text = data.decode(encoding)
        except UnicodeDecodeError as error:
            raise VodccError(f"자막을 {encoding} 인코딩으로 읽을 수 없습니다. '자동'으로 바꿔 보세요.") from error
        return text.lstrip("\ufeff")
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", errors="replace")
    # BOM 없는 UTF-16은 영문·숫자 사이에 0 바이트가 끼어 있다.
    head = data[:4000]
    if head.count(0) > len(head) // 5:
        little = head[1::2].count(0) >= head[0::2].count(0)
        return data.decode("utf-16-le" if little else "utf-16-be", errors="replace")
    for candidate in ("utf-8-sig", "cp949", "cp932", "gb18030"):
        try:
            return data.decode(candidate)
        except UnicodeDecodeError:
            continue
    # 일부 글자가 손상된 한국어 자막이 많으므로 마지막에는 cp949로 최대한 살린다.
    return data.decode("cp949", errors="replace")


def language_from_name(path: Path) -> str | None:
    """영화.ko.srt 같은 이름에서 언어를 읽는다."""
    parts = path.stem.split(".")
    if len(parts) < 2:
        return None
    return LANGUAGE_CODES.get(re.split(r"[-_ ]", parts[-1].strip().lower())[0])


def guess_language(text: str) -> str:
    text = re.sub(r"<[^>]*>|\{[^}]*\}", "", text)
    hangul = len(re.findall(r"[가-힣]", text))
    kana = len(re.findall(r"[ぁ-ヿ]", text))
    han = len(re.findall(r"[一-鿿]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    # 한국어 자막에는 영어가 섞이기 쉬워 한글이 조금만 있어도 한국어로 본다.
    if hangul and hangul >= (kana + han) and hangul * 5 >= latin:
        return "kor"
    if kana and kana * 5 >= han:
        return "jpn"
    if han > latin:
        return "chi"
    return "eng" if latin else "und"


def load(source: SubtitleInput) -> list[Track]:
    """자막 파일 하나를 읽는다. 여러 언어가 든 SMI는 언어별로 나뉜다."""
    path = source.path
    try:
        text = decode(path.read_bytes(), source.encoding)
    except OSError as error:
        raise VodccError(f"자막 파일을 열 수 없습니다: {path.name}") from error
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    suffix = path.suffix.lower()
    # 확장자와 내용이 다른 파일이 흔해서 내용을 우선한다.
    if re.search(r"<sync\s", text, re.I):
        tracks = _load_smi(text, source)
    elif re.search(r"^Dialogue:", text, re.M):
        shifted, cues = _shift_ass(text, source.offset_ms)
        body = "\n".join(line.split(",", 9)[-1] for line in shifted.splitlines()
                         if line.startswith("Dialogue:"))
        tracks = [Track(shifted, "ass", _language(source, body), cues)]
    elif suffix == ".vtt" or text.lstrip().startswith("WEBVTT"):
        shifted, cues = _shift_blocks(text, source.offset_ms, separator=".")
        tracks = [Track(shifted, "vtt", _language(source, _blocks_body(shifted)), cues)]
    else:
        shifted, cues = _shift_blocks(text, source.offset_ms, separator=",")
        tracks = [Track(shifted, "srt", _language(source, _blocks_body(shifted)), cues)]
    tracks = [track for track in tracks if track.cues]
    if not tracks:
        raise VodccError(f"자막 내용을 찾을 수 없습니다: {path.name}")
    return tracks


def _language(source: SubtitleInput, body: str) -> str:
    return source.language or language_from_name(source.path) or guess_language(body)


# --- SRT / VTT -------------------------------------------------------------

_TIME = r"(?:(\d+):)?(\d{1,2}):(\d{1,2})[.,](\d{1,3})"
_TIMING = re.compile(rf"^\s*{_TIME}\s*-->\s*{_TIME}(.*)$")


def _to_ms(hours, minutes, seconds, fraction) -> int:
    return ((int(hours or 0) * 60 + int(minutes)) * 60 + int(seconds)) * 1000 + int(fraction.ljust(3, "0"))


def _format_ms(ms: int, separator: str) -> str:
    seconds, ms = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}{separator}{ms:03}"


def _blocks_body(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if "-->" not in line and line != "WEBVTT")


def _shift_blocks(text: str, offset: int, separator: str) -> tuple[str, int]:
    """시간 줄을 옮긴다. 0초보다 앞으로 밀려난 자막은 뺀다."""
    out: list[str] = []
    cues = 0
    dropping = False
    lines = text.split("\n")
    for index, line in enumerate(lines):
        match = _TIMING.match(line)
        if match:
            start = _to_ms(*match.groups()[0:4]) + offset
            end = _to_ms(*match.groups()[4:8]) + offset
            dropping = end <= 0
            if dropping:
                # 이미 내보낸 번호 줄도 함께 뺀다.
                if out and out[-1].strip() and index and lines[index - 1] == out[-1]:
                    out.pop()
                continue
            cues += 1
            out.append(f"{_format_ms(max(start, 0), separator)} --> "
                       f"{_format_ms(end, separator)}{match.group(9)}")
        elif dropping:
            if not line.strip():
                dropping = False
        else:
            out.append(line)
    return "\n".join(out), cues


# --- ASS / SSA -------------------------------------------------------------

_ASS_LINE = re.compile(
    r"^((?:Dialogue|Comment):[^,]*,)\s*(\d+):(\d+):(\d+)[.:](\d+)\s*,\s*(\d+):(\d+):(\d+)[.:](\d+)\s*,(.*)$")


def _shift_ass(text: str, offset: int) -> tuple[str, int]:
    def stamp(ms: int) -> str:
        return _format_ms(ms, ".")[1:-1] if ms < 36_000_000 else _format_ms(ms, ".")[:-1]

    out = []
    cues = 0
    for line in text.split("\n"):
        match = _ASS_LINE.match(line)
        if match:
            prefix, *times, rest = match.groups()
            start, end = _to_ms(*times[:4]) + offset, _to_ms(*times[4:]) + offset
            if end <= 0:
                continue
            line = f"{prefix}{stamp(max(start, 0))},{stamp(end)},{rest}"
            cues += line.startswith("Dialogue")
        out.append(line)
    return "\n".join(out), cues


# --- SMI -------------------------------------------------------------------

_SYNC = re.compile(r"<sync\s+[^>]*?start\s*=\s*[\"']?\s*(-?\d+)[^>]*>", re.I)
_PARAGRAPH = re.compile(r"<p(?:\s+[^>]*?class\s*=\s*[\"']?([\w-]+)[^>]*|\s[^>]*)?>", re.I)
_CLASS_STYLE = re.compile(r"\.([\w-]+)\s*\{([^}]*)\}")
_LAST_CUE_MS = 5000  # 끝 시간이 없는 마지막 자막을 보여줄 시간


def _load_smi(text: str, source: SubtitleInput) -> list[Track]:
    first = _SYNC.search(text)
    head, body = text[:first.start()], text[first.start():]
    body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    class_languages = {}
    for name, style in _CLASS_STYLE.findall(head):
        if match := re.search(r"lang\s*:\s*([A-Za-z]+)", style, re.I):
            class_languages[name.upper()] = LANGUAGE_CODES.get(match.group(1).lower())

    # 클래스별로 (시간, 글) 목록을 모은다. 빈 글은 '이전 자막 지우기'다.
    events: dict[str, list[tuple[int, str]]] = {}
    pieces = _SYNC.split(body)
    current = ""
    for start, content in zip(pieces[1::2], pieces[2::2]):
        parts = _PARAGRAPH.split(content)
        if parts[0].strip():
            events.setdefault(current, []).append((int(start), _clean_smi(parts[0])))
        for name, paragraph in zip(parts[1::2], parts[2::2]):
            if name:
                current = name.upper()
            events.setdefault(current, []).append((int(start), _clean_smi(paragraph)))

    # 클래스 이름이 빠진 자막은 유일한 클래스에 합친다.
    if "" in events and len(events) == 2:
        nameless = events.pop("")
        next(iter(events.values())).extend(nameless)

    tracks = []
    for name, items in events.items():
        srt, cues = _smi_to_srt(items, source.offset_ms)
        if not cues:
            continue
        guessed = guess_language(_blocks_body(srt))
        if len(events) == 1:
            language = source.language or language_from_name(source.path) or guessed
        else:
            # 머리말의 언어 표시가 틀린 파일이 있어 한글이 확실하면 내용을 믿는다.
            language = guessed if guessed == "kor" else class_languages.get(name) or guessed
        tracks.append(Track(srt, "srt", language, cues))
    tracks.sort(key=lambda track: track.language != "kor")
    return tracks


def _smi_to_srt(items: list[tuple[int, str]], offset: int) -> tuple[str, int]:
    items = sorted(items, key=lambda item: item[0])
    merged: list[tuple[int, str]] = []
    for start, content in items:
        if merged and merged[-1][0] == start:
            joined = "\n".join(filter(None, (merged[-1][1], content)))
            merged[-1] = (start, joined)
        else:
            merged.append((start, content))
    blocks = []
    for index, (start, content) in enumerate(merged):
        if not content:
            continue
        end = merged[index + 1][0] if index + 1 < len(merged) else start + _LAST_CUE_MS
        start, end = start + offset, end + offset
        if end <= 0:
            continue
        blocks.append(f"{len(blocks) + 1}\n{_format_ms(max(start, 0), ',')} --> "
                      f"{_format_ms(end, ',')}\n{content}\n")
    return "\n".join(blocks), len(blocks)


def _clean_smi(content: str) -> str:
    content = re.sub(r"\s*\n\s*", " ", content)
    content = re.sub(r"<br\s*/?>", "\n", content, flags=re.I)

    def keep(match: re.Match) -> str:
        tag = match.group(0)
        name = match.group(2).lower()
        if name in ("i", "b", "u"):
            return f"<{match.group(1)}{name}>"
        if name == "font":
            if match.group(1):
                return "</font>"
            color = re.search(r"color\s*=\s*[\"']?\s*(#?\w+)", tag, re.I)
            if not color:
                return "<font>"
            value = color.group(1)
            if re.fullmatch(r"[0-9A-Fa-f]{6}", value):
                value = "#" + value
            return f'<font color="{value}">'
        return ""

    content = re.sub(r"<(/?)([A-Za-z]+)[^>]*>", keep, content)
    content = html.unescape(content).replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in content.split("\n")]
    content = "\n".join(line for line in lines if line)
    # 태그만 남은 글은 빈 자막이다.
    return content if re.sub(r"<[^>]*>", "", content).strip() else ""
