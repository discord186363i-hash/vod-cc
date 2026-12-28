"""인자 없이 실행하면 화면을, 인자가 있으면 명령어 모드를 연다."""

import sys


def run() -> int:
    if len(sys.argv) > 1:
        from vodcc.cli import main
    else:
        from vodcc.gui import main
    return main()


if __name__ == "__main__":
    sys.exit(run())
