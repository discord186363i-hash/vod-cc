"""VOD-CC.exe: 화면. 실행 파일 위에 끌어다 놓은 파일도 바로 목록에 넣는다."""

import sys
from pathlib import Path

from vodcc.gui import main

sys.exit(main([Path(item) for item in sys.argv[1:]]))
