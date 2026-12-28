"""작업 기록을 날짜별 파일로 남긴다. 기록은 이 컴퓨터에만 저장된다."""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path


def log_dir() -> Path:
    if custom := os.environ.get("VODCC_LOG_DIR"):
        return Path(custom)
    if local := os.environ.get("LOCALAPPDATA"):
        return Path(local) / "VOD-CC" / "logs"
    return Path.home() / ".local" / "state" / "vod-cc" / "logs"


def write(line: str) -> None:
    now = datetime.now()
    try:
        folder = log_dir()
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / f"{now:%Y-%m-%d}.log").open("a", encoding="utf-8") as file:
            for part in line.splitlines():
                file.write(f"{now:%H:%M:%S}  {part}\n")
    except OSError:
        pass  # 기록을 못 남겨도 영상 작업은 계속한다
