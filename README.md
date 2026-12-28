# VOD-CC

영상과 자막을 **파일 하나로 합치고**, 화질을 유지하면서 **용량을 줄이는** 프로그램입니다.
원본은 지우거나 덮어쓰지 않고 항상 새 파일로 저장합니다.

## Windows에서 쓰기

1. GitHub의 **Actions** 탭에서 가장 최근에 성공한 "Windows 실행 파일"을 엽니다.
2. 아래쪽 **Artifacts**에서 `VOD-CC-windows`를 받아 압축을 풉니다. (GitHub 로그인 필요, 90일 보관)
3. `VOD-CC.exe`를 실행합니다. FFmpeg가 함께 들어 있어 따로 설치할 것이 없습니다.

서명하지 않은 프로그램이라 처음 실행할 때 Windows 경고가 나올 수 있습니다.

## 사용 방법

1. 영상과 자막, 또는 폴더를 창에 끌어다 놓습니다. 이름이 같으면 자동으로 짝지어집니다.
   회차 번호로 짐작한 짝에는 "확인 필요"가 붙습니다.
2. 옵션을 고릅니다. 고른 항목의 설명이 바로 아래에 나옵니다.
3. **시작**을 누릅니다.

지원 자막: SRT, ASS/SSA, SMI, VTT. 한글 인코딩(CP949, UTF-8, UTF-16)은 자동으로 판별하고,
여러 언어가 든 SMI는 언어별 자막으로 나눕니다.

### 용량 줄이기

영상의 짧은 구간을 먼저 압축해 화질 점수(VMAF, 100점 만점)를 재고, 목표 점수를 지키는 선에서
가장 작아지는 압축 강도를 고릅니다. 다시 압축하는 것이라 화질이 원본과 완전히 같지는 않습니다.
FFmpeg에 VMAF가 없으면 정해진 강도로 압축하고 SSIM 값만 보여줍니다.

## 명령어로 쓰기

```bash
vodcc run 드라마.mp4 드라마.smi               # 자막 합치기
vodcc run 드라마폴더 --mode both -o 결과폴더    # 폴더째 합치고 용량도 줄이기
vodcc run 영화.mkv 영화.srt --offset 1.5      # 자막을 1.5초 늦게
vodcc check 영화.mkv                          # 얼마나 줄어들지 미리 확인
vodcc options                                 # 모든 옵션과 설명
```

Windows 실행 파일에서는 `vodcc` 대신 `vodcc-cli.exe`를 씁니다.

## 개발

Python 3.10 이상과 FFmpeg가 필요합니다.

```bash
pip install -e ".[dev]"
vodcc gui
pytest -n auto
```

옵션과 설명은 `vodcc/options.py` 한곳에서 정의하고, 화면과 명령어가 함께 읽습니다.

배포본에 들어가는 FFmpeg는 [BtbN 빌드](https://github.com/BtbN/FFmpeg-Builds)이며 GPL 라이선스를 따릅니다.
