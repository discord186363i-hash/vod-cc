"""명령어 모드."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from vodcc import compress, ffmpeg
from vodcc.ffmpeg import VodccError
from vodcc.options import OPTIONS, Settings
from vodcc.pairing import Job, collect, pair
from vodcc.process import NothingToDo, describe, format_size, process
from vodcc.subtitles import ENCODINGS, SubtitleInput


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vodcc", description="영상과 자막을 한 파일로 합치고, 화질을 유지하며 용량을 줄입니다.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="명령")

    run = commands.add_parser("run", help="영상과 자막을 처리합니다",
                              formatter_class=argparse.RawTextHelpFormatter)
    check = commands.add_parser("check", help="압축하면 얼마나 줄어드는지 미리 확인합니다",
                                formatter_class=argparse.RawTextHelpFormatter)
    commands.add_parser("options", help="고를 수 있는 옵션과 설명을 보여줍니다")
    commands.add_parser("gui", help="화면을 엽니다")

    for command in (run, check):
        command.add_argument("inputs", nargs="+", type=Path, metavar="파일/폴더",
                             help="영상·자막 파일이나 폴더. 이름을 보고 알아서 짝지습니다.")
        for option in OPTIONS:
            if command is check and option.key not in ("quality", "codec", "speed"):
                continue
            lines = [option.description] + [
                f"  {c.key}: {c.label} - {c.description}" for c in option.choices]
            command.add_argument(f"--{option.key.replace('_', '-')}", choices=[c.key for c in option.choices],
                                 default=option.default, help="\n".join(lines).replace("%", "%%"))
    run.add_argument("-o", "--output-dir", type=Path, metavar="폴더",
                     help="저장할 폴더. 정하지 않으면 원본과 같은 폴더에 저장합니다.")
    run.add_argument("--offset", type=float, default=0.0, metavar="초",
                     help="자막 싱크. 1.5면 1.5초 늦게, -1.5면 1.5초 빨리 나옵니다.")
    run.add_argument("--lang", metavar="언어", help="자막 언어(kor, eng 등). 정하지 않으면 알아서 판단합니다.")
    run.add_argument("--encoding", choices=ENCODINGS, help="자막 글자가 깨질 때만 직접 고릅니다.")
    return parser


def print_options() -> None:
    for option in OPTIONS:
        note = "  (용량 줄이기에만 적용)" if option.compress_only else ""
        print(f"\n■ {option.label}  --{option.key.replace('_', '-')}{note}\n  {option.description}")
        for choice in option.choices:
            print(f"   · {choice.key:<9} {choice.label}\n     {choice.description}")


def find_jobs(inputs: list[Path]) -> list[Job]:
    for item in inputs:
        if not item.exists():
            raise VodccError(f"파일을 찾을 수 없습니다: {item}")
    videos, subtitles = collect(inputs)
    if not videos:
        raise VodccError("영상 파일을 찾을 수 없습니다.")
    # 영상 하나에 자막을 직접 지정했다면 이름과 상관없이 모두 넣는다.
    if len(videos) == 1 and all(item.is_file() for item in inputs):
        return [Job(videos[0], [SubtitleInput(path) for path in subtitles])]
    jobs, left = pair(videos, subtitles)
    for path in left:
        print(f"! 짝이 맞는 영상을 찾지 못한 자막: {path.name}")
    return jobs


class _Printer:
    def __init__(self) -> None:
        self.interactive = sys.stdout.isatty()
        self.stage = ""

    def __call__(self, stage: str, done: float) -> None:
        if self.interactive:
            print(f"\r  {stage} {done:4.0%}   ", end="", flush=True)
        elif stage != self.stage:
            print(f"  {stage}...", flush=True)
        self.stage = stage

    def end(self) -> None:
        if self.interactive:
            print("\r" + " " * 40 + "\r", end="")


def run_jobs(args: argparse.Namespace) -> int:
    settings = Settings(**{option.key: getattr(args, option.key) for option in OPTIONS},
                        output_dir=args.output_dir)
    jobs = find_jobs(args.inputs)
    failed = 0
    for number, job in enumerate(jobs, 1):
        print(f"[{number}/{len(jobs)}] {job.video.name}")
        for source in job.subtitles if settings.merges else []:
            source.offset_ms = round(args.offset * 1000)
            source.language = args.lang
            source.encoding = args.encoding
            print(f"  + {source.path.name}" + (" (회차로 짐작한 짝)" if job.guessed else ""))
        printer = _Printer()
        try:
            result = process(job, settings, printer)
        except NothingToDo as note:
            printer.end()
            print(f"  - {note}")
        except VodccError as error:
            printer.end()
            print(f"  x {error}")
            failed += 1
        else:
            printer.end()
            for warning in result.warnings:
                print(f"  ! {warning}")
            print(f"  완료: {result.output}\n  {format_size(result.original_size)} → "
                  f"{format_size(result.output_size)}")
    return 1 if failed else 0


def check_jobs(args: argparse.Namespace) -> int:
    settings = Settings(mode="compress", quality=args.quality, codec=args.codec, speed=args.speed)
    videos, _ = collect(args.inputs)
    if not videos:
        raise VodccError("영상 파일을 찾을 수 없습니다.")
    failed = 0
    for video in videos:
        print(video.name)
        try:
            info = ffmpeg.probe(video)
            if not info.videos:
                raise VodccError("영상이 들어 있지 않은 파일입니다.")
            print("  " + describe(compress.analyze(info, settings)))
        except VodccError as error:
            print(f"  x {error}")
            failed += 1
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = build_parser().parse_args(argv)
    try:
        if args.command == "options":
            print_options()
            return 0
        if args.command == "gui":
            from vodcc.gui import main as gui_main
            return gui_main()
        return run_jobs(args) if args.command == "run" else check_jobs(args)
    except VodccError as error:
        print(f"오류: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n중단했습니다. 원본은 그대로입니다.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
