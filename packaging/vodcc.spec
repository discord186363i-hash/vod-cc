# 저장소 맨 위에서: pyinstaller packaging/vodcc.spec
# ffmpeg/ 폴더에 ffmpeg와 ffprobe가 있어야 한다.
from pathlib import Path

root = Path(SPECPATH).parent
tools = [(str(file), "ffmpeg") for file in (root / "ffmpeg").iterdir()]


def program(script, name, console):
    analysis = Analysis([str(root / "packaging" / script)], pathex=[str(root)], datas=tools)
    return analysis, EXE(PYZ(analysis.pure), analysis.scripts, exclude_binaries=True, name=name, console=console)


gui, gui_exe = program("launch_gui.py", "VOD-CC", False)
cli, cli_exe = program("launch_cli.py", "vodcc-cli", True)
COLLECT(gui_exe, gui.binaries, gui.datas, cli_exe, cli.binaries, cli.datas, name="VOD-CC")
