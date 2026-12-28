"""화면. 파일을 끌어다 놓고, 옵션을 고르고, 시작을 누른다."""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QObject, QSettings, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDoubleSpinBox, QFileDialog, QFrame, QGroupBox, QHBoxLayout, QHeaderView,
    QLabel, QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSplitter,
    QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from vodcc import compress, ffmpeg, log
from vodcc.compress import Analysis, format_change, format_size
from vodcc.ffmpeg import Cancelled, CancelToken, VodccError
from vodcc.options import OPTIONS, Option, Settings
from vodcc.pairing import VIDEO_EXTENSIONS, Job, collect, pair
from vodcc.process import NothingToDo, describe, process
from vodcc.subtitles import ENCODINGS, LANGUAGE_NAMES, SUBTITLE_EXTENSIONS, SubtitleInput

STYLE = """
QLabel[role="drop"] { border: 2px dashed palette(mid); border-radius: 8px; padding: 14px; }
QPushButton#start { font-weight: bold; padding: 8px 22px; }
QGroupBox { font-weight: bold; }
"""


@dataclass
class Row:
    job: Job
    status: str = "대기"
    sizes: str = ""  # 용량 칸. 작업이 끝나면 "전 → 후"가 된다
    detail: str = ""
    output: Path | None = None
    done_with: str = ""  # 완료했을 때의 설정. 설정이 바뀌면 다시 만들 수 있다
    analyses: dict[tuple, Analysis] = field(default_factory=dict)


def signature(row: Row, settings: Settings) -> str:
    return repr((settings, row.job.subtitles))


def analysis_key(row: Row, settings: Settings) -> tuple:
    try:
        stamp = row.job.video.stat().st_mtime_ns
    except OSError:
        stamp = 0
    return (stamp, settings.quality, settings.codec, settings.speed)


class Worker(QObject):
    """화면이 멈추지 않도록 다른 스레드에서 작업을 차례로 처리한다."""

    updated = Signal(object, str, str)  # Row, 상태, 자세한 내용
    progressed = Signal(object, str, float)
    logged = Signal(str)
    finished = Signal()

    def __init__(self, rows: list[Row], settings: Settings, check_only: bool) -> None:
        super().__init__()
        self.rows = rows
        self.settings = settings
        self.check_only = check_only
        self.cancel = CancelToken()

    def run(self) -> None:
        for number, row in enumerate(self.rows, 1):
            if self.cancel.cancelled:
                self.updated.emit(row, "취소됨", "")
                continue
            self._log(f"[{number}/{len(self.rows)}] {row.job.video.name}")
            try:
                status, detail = self._check(row) if self.check_only else self._process(row)
            except Cancelled:
                status, detail = "취소됨", ""
            except NothingToDo as note:
                status, detail = "건너뜀", str(note)
            except VodccError as error:
                status, detail = "실패", str(error)
            except Exception as error:  # 한 파일의 문제로 나머지 작업까지 멈추지 않게 한다
                status, detail = "실패", f"예상하지 못한 오류: {error}"
            if status != "완료":
                self._log(f"{status}: {detail}" if detail else status)
            self.updated.emit(row, status, detail)
        self.finished.emit()

    def _log(self, line: str) -> None:
        log.write(line)
        self.logged.emit(line)

    def _progress(self, row: Row):
        return lambda stage, done: self.progressed.emit(row, stage, done)

    def _check(self, row: Row) -> tuple[str, str]:
        info = ffmpeg.probe(row.job.video, self.cancel)
        if not info.videos:
            raise VodccError("영상이 들어 있지 않은 파일입니다.")
        key = analysis_key(row, self.settings)
        if key not in row.analyses:
            report = self._progress(row)
            row.analyses[key] = compress.analyze(
                info, self.settings, self.cancel, lambda done: report("화질 확인", done), self._log)
        row.sizes = "예상 " + format_change(info.size, row.analyses[key].predicted_size)
        return "확인됨", describe(row.analyses[key])

    def _process(self, row: Row) -> tuple[str, str]:
        analysis = row.analyses.get(analysis_key(row, self.settings))
        result = process(row.job, self.settings, self._progress(row), self.cancel, analysis, self._log)
        row.output = result.output
        row.sizes = format_change(result.original_size, result.output_size)
        row.done_with = signature(row, self.settings)
        lines = [f"{result.output.name}  {row.sizes}", *result.warnings]
        return "완료", "\n".join(lines)


class OptionRow(QWidget):
    """선택 상자와, 지금 고른 항목의 설명."""

    changed = Signal()

    def __init__(self, option: Option) -> None:
        super().__init__()
        self.option = option
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 8)
        layout.setSpacing(3)
        top = QHBoxLayout()
        name = QLabel(option.label)
        name.setToolTip(option.description)
        self.combo = QComboBox()
        self.combo.setToolTip(option.description)
        self.combo.setAccessibleName(option.label)
        for index, choice in enumerate(option.choices):
            self.combo.addItem(choice.label, choice.key)
            self.combo.setItemData(index, choice.description, Qt.ItemDataRole.ToolTipRole)
        top.addWidget(name)
        top.addStretch()
        top.addWidget(self.combo)
        self.help = QLabel()
        self.help.setWordWrap(True)
        self.help.setProperty("role", "help")
        layout.addLayout(top)
        layout.addWidget(self.help)
        self.combo.currentIndexChanged.connect(self._refresh)
        self._refresh()

    def _refresh(self) -> None:
        self.help.setText(self.option.choice(self.value()).description)
        self.changed.emit()

    def value(self) -> str:
        return self.combo.currentData()

    def set_value(self, key: str) -> None:
        index = self.combo.findData(key)
        if index >= 0:
            self.combo.setCurrentIndex(index)


class MainWindow(QMainWindow):
    def __init__(self, store: QSettings | None = None) -> None:
        super().__init__()
        self.store = store or QSettings("vod-cc", "vod-cc")
        self.rows: list[Row] = []
        self.runner: QThread | None = None
        self.worker: Worker | None = None
        self.output_dir: Path | None = None
        self.setWindowTitle("VOD-CC — 영상·자막 합치기")
        self.resize(1080, 760)
        self.setAcceptDrops(True)
        text = self.palette().windowText().color()
        faded = f"rgba({text.red()}, {text.green()}, {text.blue()}, 75%)"
        self.setStyleSheet(STYLE + f'QLabel[role="help"] {{ color: {faded}; }}')

        splitter = QSplitter()
        splitter.addWidget(self._build_files())
        splitter.addWidget(self._build_options())
        splitter.setStretchFactor(0, 1)
        splitter.setSizes([690, 390])
        root = QWidget()
        layout = QVBoxLayout(root)
        layout.addWidget(splitter, 1)
        layout.addLayout(self._build_bottom())
        self.setCentralWidget(root)
        self._restore()
        self._options_changed()
        self._show_selected()

    # --- 화면 구성 ---

    def _build_files(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        drop = QLabel("영상과 자막 파일, 또는 폴더를 여기로 끌어다 놓으세요\n이름이 같은 영상과 자막은 자동으로 짝지어집니다")
        drop.setAlignment(Qt.AlignmentFlag.AlignCenter)
        drop.setProperty("role", "drop")
        layout.addWidget(drop)

        buttons = QHBoxLayout()
        self.add_files = QPushButton("파일 추가")
        self.add_folder = QPushButton("폴더 추가")
        self.remove_row = QPushButton("선택한 영상 빼기")
        self.add_files.clicked.connect(self._pick_files)
        self.add_folder.clicked.connect(self._pick_folder)
        self.remove_row.clicked.connect(self._remove_selected)
        for button in (self.add_files, self.add_folder, self.remove_row):
            buttons.addWidget(button)
        buttons.addStretch()
        layout.addLayout(buttons)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["영상", "자막", "용량", "상태"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._show_selected)
        layout.addWidget(self.table, 1)

        self.detail = QLabel()
        self.detail.setWordWrap(True)
        self.detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.detail)

        self.subtitle_box = QWidget()
        box = QVBoxLayout(self.subtitle_box)
        note = QLabel("맨 위 자막이 기본으로 켜집니다. 싱크는 자막이 빨리 나오면 +, 늦게 나오면 − 로 맞추세요. "
                      "글자가 깨질 때만 글자 방식을 바꾸세요.")
        note.setWordWrap(True)
        note.setProperty("role", "help")
        box.addWidget(note)
        self.subtitle_table = QTableWidget(0, 5)
        self.subtitle_table.setHorizontalHeaderLabels(["자막 파일", "언어", "싱크", "글자 방식", ""])
        self.subtitle_table.verticalHeader().hide()
        self.subtitle_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.subtitle_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        header = self.subtitle_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.subtitle_table.setMinimumHeight(130)
        box.addWidget(self.subtitle_table)
        self.add_subtitle = QPushButton("이 영상에 자막 추가")
        self.add_subtitle.clicked.connect(self._pick_subtitles)
        box.addWidget(self.add_subtitle, 0, Qt.AlignmentFlag.AlignLeft)
        self.tabs = QTabWidget()
        self.tabs.addTab(self.subtitle_box, "선택한 영상의 자막")
        self.tabs.addTab(self._build_log(), "작업 기록")
        layout.addWidget(self.tabs)
        return panel

    def _build_log(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        help_text = QLabel("용량이 어떻게 변하는지 단계마다 보여줍니다. 기록은 이 컴퓨터에 날짜별 파일로도 저장됩니다.")
        help_text.setWordWrap(True)
        help_text.setProperty("role", "help")
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        self.log_view.setPlaceholderText("아직 기록이 없습니다. 시작을 누르면 여기에 나타납니다.")
        open_logs = QPushButton("기록 폴더 열기")
        open_logs.clicked.connect(self._open_logs)
        layout.addWidget(help_text)
        layout.addWidget(self.log_view, 1)
        layout.addWidget(open_logs, 0, Qt.AlignmentFlag.AlignLeft)
        return panel

    def _build_options(self) -> QWidget:
        inner = QWidget()
        layout = QVBoxLayout(inner)
        basic, squeeze = QGroupBox("기본 설정"), QGroupBox("용량 줄이기 설정")
        self.compress_box = squeeze
        columns = {False: QVBoxLayout(basic), True: QVBoxLayout(squeeze)}
        self.option_rows: dict[str, OptionRow] = {}
        for option in OPTIONS:
            row = OptionRow(option)
            row.changed.connect(self._options_changed)
            self.option_rows[option.key] = row
            columns[option.compress_only].addWidget(row)
        self.check_button = QPushButton("예상 용량 미리 확인")
        self.check_button.clicked.connect(lambda: self._start(check_only=True))
        check_help = QLabel("영상 일부만 압축해 보고 예상 용량·화질·시간을 알려줍니다. 파일은 만들지 않습니다.")
        check_help.setWordWrap(True)
        check_help.setProperty("role", "help")
        columns[True].addWidget(self.check_button)
        columns[True].addWidget(check_help)

        folder = QGroupBox("저장 위치")
        folder_layout = QVBoxLayout(folder)
        self.folder_label = QLabel()
        self.folder_label.setWordWrap(True)
        folder_help = QLabel("원본은 지우거나 덮어쓰지 않고, 항상 새 파일로 저장합니다.")
        folder_help.setWordWrap(True)
        folder_help.setProperty("role", "help")
        folder_buttons = QHBoxLayout()
        self.pick_output = QPushButton("폴더 고르기")
        self.reset_output = QPushButton("원본과 같은 폴더")
        self.pick_output.clicked.connect(self._pick_output)
        self.reset_output.clicked.connect(lambda: self._set_output(None))
        folder_buttons.addWidget(self.pick_output)
        folder_buttons.addWidget(self.reset_output)
        folder_layout.addWidget(self.folder_label)
        folder_layout.addLayout(folder_buttons)
        folder_layout.addWidget(folder_help)

        for box in (basic, squeeze, folder):
            layout.addWidget(box)
        layout.addStretch()
        self.options_panel = inner
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setMinimumWidth(370)
        scroll.setWidget(inner)
        return scroll

    def _build_bottom(self) -> QHBoxLayout:
        layout = QHBoxLayout()
        self.stage = QLabel("파일을 추가해 주세요")
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.open_button = QPushButton("결과 폴더 열기")
        self.open_button.clicked.connect(self._open_output)
        self.cancel_button = QPushButton("취소")
        self.cancel_button.clicked.connect(self._cancel)
        self.start_button = QPushButton("시작")
        self.start_button.setObjectName("start")
        self.start_button.clicked.connect(lambda: self._start(check_only=False))
        layout.addWidget(self.stage)
        layout.addWidget(self.progress, 1)
        layout.addWidget(self.open_button)
        layout.addWidget(self.cancel_button)
        layout.addWidget(self.start_button)
        return layout

    # --- 파일 추가 ---

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls() and not self.runner:
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        self.add_paths([Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()])

    def add_paths(self, paths: list[Path]) -> None:
        videos, subtitles = collect(paths)
        known = {row.job.video for row in self.rows}
        used = {s.path for row in self.rows for s in row.job.subtitles}
        new_videos = [video for video in videos if video not in known]
        subtitles = [path for path in subtitles if path not in used]
        jobs, left = pair(new_videos, subtitles)
        # 영상을 먼저 넣고 자막을 나중에 넣은 경우: 이미 있는 영상과도 짝을 맞춘다.
        if left and self.rows:
            waiting = [row for row in self.rows if not row.job.subtitles] or self.rows
            matched, left = pair([row.job.video for row in waiting], left)
            for row, job in zip(waiting, matched):
                if job.subtitles:
                    row.job.subtitles += job.subtitles
                    row.job.guessed = row.job.guessed or job.guessed
                    row.status, row.detail = "대기", ""
        self.rows += [Row(job) for job in jobs]
        self._fill_table()
        if self.rows and not self.table.selectedItems():
            self.table.selectRow(0)
        self._show_selected()
        self._refresh_buttons()
        if left:
            names = "\n".join(path.name for path in left[:8]) + ("\n…" if len(left) > 8 else "")
            QMessageBox.information(self, "짝을 찾지 못한 자막",
                                    f"다음 자막은 맞는 영상을 찾지 못했습니다.\n\n{names}\n\n"
                                    "영상을 선택한 뒤 '이 영상에 자막 추가'로 직접 넣어 주세요.")
        elif not videos and not subtitles and paths:
            self.stage.setText("새로 추가할 영상이나 자막이 없습니다")

    def _pick_files(self) -> None:
        patterns = " ".join(f"*{ext}" for ext in sorted(VIDEO_EXTENSIONS | SUBTITLE_EXTENSIONS))
        files, _ = QFileDialog.getOpenFileNames(self, "파일 추가", "", f"영상과 자막 ({patterns})")
        self.add_paths([Path(file) for file in files])

    def _pick_folder(self) -> None:
        if folder := QFileDialog.getExistingDirectory(self, "폴더 추가"):
            self.add_paths([Path(folder)])

    def _remove_selected(self) -> None:
        for index in sorted({item.row() for item in self.table.selectedItems()}, reverse=True):
            del self.rows[index]
        self.table.clearSelection()
        self._fill_table()
        self._show_selected()
        self._refresh_buttons()

    # --- 표 ---

    def _fill_table(self) -> None:
        self.table.setRowCount(len(self.rows))
        for index in range(len(self.rows)):
            self._fill_row(index)

    def _fill_row(self, index: int) -> None:
        row = self.rows[index]
        names = ", ".join(s.path.name for s in row.job.subtitles) or "없음"
        if row.job.guessed:
            names = "확인 필요: " + names
        for column, text in enumerate((row.job.video.name, names, row.sizes or self._file_size(row), row.status)):
            item = QTableWidgetItem(text)
            item.setToolTip(str(row.job.video) if column == 0 else row.detail or text)
            self.table.setItem(index, column, item)

    @staticmethod
    def _file_size(row: Row) -> str:
        try:
            return format_size(row.job.video.stat().st_size)
        except OSError:
            return ""

    def _selected(self) -> Row | None:
        indexes = {item.row() for item in self.table.selectedItems()}
        return self.rows[min(indexes)] if len(indexes) == 1 else None

    def _show_selected(self) -> None:
        row = self._selected()
        self.subtitle_box.setEnabled(row is not None and self.runner is None)
        self.subtitle_table.setRowCount(0)
        detail = row.detail if row else ""
        if row and not detail and row.job.guessed:
            detail = "이름이 정확히 같지 않아 짐작해서 짝지었습니다. 맞는 자막인지 확인해 주세요."
        self.detail.setText(detail)
        self.detail.setVisible(bool(detail))
        if not row:
            return
        self.subtitle_table.setRowCount(len(row.job.subtitles))
        for index, source in enumerate(row.job.subtitles):
            self._fill_subtitle(row, index, source)

    def _fill_subtitle(self, row: Row, index: int, source: SubtitleInput) -> None:
        name = QTableWidgetItem(source.path.name)
        name.setToolTip(str(source.path))
        self.subtitle_table.setItem(index, 0, name)

        language = QComboBox()
        language.setToolTip("플레이어의 자막 목록에 표시할 언어입니다. 여러 언어가 든 SMI는 자동으로 나뉩니다.")
        language.addItem("자동", None)
        for code, label in LANGUAGE_NAMES.items():
            if code != "und":
                language.addItem(label, code)
        language.setCurrentIndex(max(language.findData(source.language), 0))
        language.currentIndexChanged.connect(lambda: setattr(source, "language", language.currentData()))

        offset = QDoubleSpinBox()
        offset.setRange(-36000, 36000)
        offset.setDecimals(1)
        offset.setSingleStep(0.5)
        offset.setSuffix(" 초")
        offset.setToolTip("+ 는 자막을 늦게, − 는 빨리 나오게 합니다.")
        offset.setValue(source.offset_ms / 1000)
        offset.valueChanged.connect(lambda value: setattr(source, "offset_ms", round(value * 1000)))

        encoding = QComboBox()
        encoding.setToolTip("자막 글자가 깨질 때만 바꾸세요. 오래된 한국어 자막은 대부분 cp949입니다.")
        encoding.addItem("자동", None)
        for name_ in ENCODINGS:
            encoding.addItem(name_, name_)
        encoding.setCurrentIndex(max(encoding.findData(source.encoding), 0))
        encoding.currentIndexChanged.connect(lambda: setattr(source, "encoding", encoding.currentData()))

        actions = QWidget()
        layout = QHBoxLayout(actions)
        layout.setContentsMargins(2, 0, 2, 0)
        top = QPushButton("맨 위로")
        top.setEnabled(index > 0)
        top.setToolTip("이 자막을 기본으로 켜지는 자막으로 정합니다.")
        top.clicked.connect(lambda: self._change_subtitles(row, lambda items: items.insert(0, items.pop(index))))
        remove = QPushButton("빼기")
        remove.clicked.connect(lambda: self._change_subtitles(row, lambda items: items.pop(index)))
        layout.addWidget(top)
        layout.addWidget(remove)
        for column, widget in enumerate((language, offset, encoding, actions), 1):
            self.subtitle_table.setCellWidget(index, column, widget)

    def _change_subtitles(self, row: Row, change) -> None:
        change(row.job.subtitles)
        row.job.guessed = False
        self._fill_row(self.rows.index(row))
        # 누른 버튼이 든 표를 다시 그리므로 클릭 처리가 끝난 뒤에 한다.
        QTimer.singleShot(0, self._show_selected)

    def _pick_subtitles(self) -> None:
        row = self._selected()
        if not row:
            return
        patterns = " ".join(f"*{ext}" for ext in sorted(SUBTITLE_EXTENSIONS))
        files, _ = QFileDialog.getOpenFileNames(self, "자막 추가", str(row.job.video.parent), f"자막 ({patterns})")
        have = {s.path for s in row.job.subtitles}
        new = [SubtitleInput(path) for path in (Path(f).resolve() for f in files) if path not in have]
        if new:
            self._change_subtitles(row, lambda items: items.extend(new))

    # --- 설정 ---

    def settings(self) -> Settings:
        return Settings(**{key: row.value() for key, row in self.option_rows.items()}, output_dir=self.output_dir)

    def _options_changed(self) -> None:
        if len(getattr(self, "option_rows", {})) == len(OPTIONS):
            mode = self.option_rows["mode"].value()
            self.compress_box.setVisible(mode != "merge")
            self.option_rows["method"].setVisible(mode != "compress")
            soft = self.option_rows["method"].value() == "soft"
            self.option_rows["autoshow"].setVisible(mode != "compress" and soft)

    def _set_output(self, folder: Path | None) -> None:
        self.output_dir = folder
        self.folder_label.setText(str(folder) if folder else "원본 영상과 같은 폴더")

    def _pick_output(self) -> None:
        if folder := QFileDialog.getExistingDirectory(self, "저장할 폴더", str(self.output_dir or "")):
            self._set_output(Path(folder))

    def _restore(self) -> None:
        for key, row in self.option_rows.items():
            row.set_value(str(self.store.value(f"option/{key}", row.option.default)))
        folder = str(self.store.value("output_dir", "") or "")
        self._set_output(Path(folder) if folder and Path(folder).is_dir() else None)
        self._refresh_buttons()

    def _save(self) -> None:
        for key, row in self.option_rows.items():
            self.store.setValue(f"option/{key}", row.value())
        self.store.setValue("output_dir", str(self.output_dir or ""))

    # --- 실행 ---

    def _start(self, check_only: bool) -> None:
        if self.runner or not self.rows:
            return
        settings = self.settings()
        if check_only:
            rows = list(self.rows)
        else:
            # 같은 설정으로 이미 끝난 영상은 다시 만들지 않는다.
            rows = [row for row in self.rows if row.done_with != signature(row, settings)]
            if not rows:
                self.stage.setText("이미 같은 설정으로 모두 끝냈습니다")
                return
        for row in rows:
            row.status, row.detail, row.sizes = "대기", "", ""
        self._fill_table()
        self.tabs.setCurrentIndex(1)
        self.runner = QThread()
        self.worker = Worker(rows, settings, check_only)
        self.worker.moveToThread(self.runner)
        self.runner.started.connect(self.worker.run)
        self.worker.updated.connect(self._on_updated)
        self.worker.progressed.connect(self._on_progress)
        self.worker.logged.connect(self.log_view.appendPlainText)
        self.worker.finished.connect(self._on_finished)
        self._refresh_buttons()
        self._show_selected()
        self.runner.start()

    def _cancel(self) -> None:
        if self.worker:
            self.stage.setText("취소하는 중…")
            self.worker.cancel.cancel()

    def _on_progress(self, row: Row, stage: str, done: float) -> None:
        order = self.worker.rows.index(row) + 1
        self.stage.setText(f"{order}/{len(self.worker.rows)}  {stage} {done:.0%}")
        self.progress.setValue(int(done * 1000))
        self.table.item(self.rows.index(row), 3).setText(f"{stage} {done:.0%}")

    def _on_updated(self, row: Row, status: str, detail: str) -> None:
        row.status, row.detail = status, detail
        self._fill_row(self.rows.index(row))
        if row is self._selected():
            self._show_selected()

    def _on_finished(self) -> None:
        rows = self.worker.rows
        self.runner.quit()
        self.runner.wait()
        self.runner = self.worker = None
        counts = {}
        for row in rows:
            counts[row.status] = counts.get(row.status, 0) + 1
        self.stage.setText(" · ".join(f"{status} {count}개" for status, count in counts.items()))
        self.progress.setValue(0 if "취소됨" in counts else 1000)
        self._refresh_buttons()
        self._show_selected()

    def _refresh_buttons(self) -> None:
        busy = self.runner is not None
        for widget in (self.add_files, self.add_folder, self.remove_row, self.options_panel):
            widget.setEnabled(not busy)
        self.start_button.setEnabled(not busy and bool(self.rows))
        self.check_button.setEnabled(not busy and bool(self.rows))
        self.cancel_button.setEnabled(busy)
        self.open_button.setEnabled(any(row.output for row in self.rows))
        if not busy and self.rows and not any(row.detail for row in self.rows):
            self.stage.setText(f"영상 {len(self.rows)}개 준비됨")
        elif not self.rows:
            self.stage.setText("파일을 추가해 주세요")

    def _open_output(self) -> None:
        row = self._selected()
        output = row.output if row and row.output else next((r.output for r in self.rows if r.output), None)
        if output:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(output.parent)))

    def _open_logs(self) -> None:
        folder = log.log_dir()
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def closeEvent(self, event) -> None:
        if self.runner:
            answer = QMessageBox.question(self, "작업 중", "작업을 취소하고 닫을까요? 원본은 그대로 남습니다.")
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            if self.runner:  # 묻는 동안 작업이 끝났을 수 있다
                self.worker.cancel.cancel()
                self.runner.quit()
                self.runner.wait()
        self._save()
        event.accept()


def main(paths: list[Path] | None = None) -> int:
    app = QApplication.instance() or QApplication(sys.argv[:1])
    window = MainWindow()
    window.show()
    try:
        ffmpeg.tool("ffmpeg"), ffmpeg.tool("ffprobe")
    except VodccError as error:
        QMessageBox.warning(window, "FFmpeg가 필요합니다", str(error))
    if paths:
        window.add_paths(paths)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
