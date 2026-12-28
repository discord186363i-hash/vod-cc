import os

import pytest
from conftest import SRT, make_video

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtCore = pytest.importorskip("PySide6.QtCore")
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from vodcc.gui import MainWindow  # noqa: E402
from vodcc.options import OPTIONS  # noqa: E402


@pytest.fixture
def window(tmp_path):
    app = QApplication.instance() or QApplication([])
    store = QtCore.QSettings(str(tmp_path / "settings.ini"), QtCore.QSettings.Format.IniFormat)
    window = MainWindow(store)
    window.show()
    yield window
    window.close()
    app.processEvents()


def wait_until(condition, seconds=60):
    timer = QtCore.QElapsedTimer()
    timer.start()
    while not condition():
        assert timer.elapsed() < seconds * 1000, "시간 초과"
        QApplication.processEvents(QtCore.QEventLoop.ProcessEventsFlag.AllEvents, 50)


def test_description_follows_choice(window):
    for option in OPTIONS:
        row = window.option_rows[option.key]
        for choice in option.choices:
            row.set_value(choice.key)
            assert row.help.text() == choice.description
    window.option_rows["mode"].set_value("merge")
    assert not window.compress_box.isVisible()
    window.option_rows["mode"].set_value("both")
    assert window.compress_box.isVisible()


def test_merge_from_window(window, tmp_path):
    folder = tmp_path / "영상"
    video = make_video(folder / "쇼 1화.mp4")
    window.add_paths([video])
    subtitle = folder / "쇼 1화.srt"
    subtitle.write_text(SRT, encoding="utf-8")
    window.add_paths([subtitle])  # 자막을 나중에 넣어도 짝이 맞는다
    window.add_paths([video, subtitle])  # 두 번 넣어도 늘어나지 않는다
    assert len(window.rows) == 1 and len(window.rows[0].job.subtitles) == 1
    window.start_button.click()
    assert not window.start_button.isEnabled() and window.cancel_button.isEnabled()
    wait_until(lambda: window.runner is None)
    assert window.rows[0].status == "완료", window.rows[0].detail
    assert (folder / "쇼 1화_자막포함.mkv").exists()
    assert "→" in window.table.item(0, 2).text()
    assert "용량:" in window.log_view.toPlainText()
    window.start_button.click()  # 같은 설정이면 다시 만들지 않는다
    assert window.runner is None
    window.rows[0].job.subtitles[0].offset_ms = 500  # 싱크를 바꾸면 다시 만든다
    window.start_button.click()
    wait_until(lambda: window.runner is None)
    assert (folder / "쇼 1화_자막포함 (2).mkv").exists()


def test_cancel_and_check(window, tmp_path):
    window.option_rows["mode"].set_value("compress")
    window.option_rows["speed"].set_value("fast")
    window.add_paths([make_video(tmp_path / "a.mp4")])
    window.check_button.click()
    wait_until(lambda: window.runner is None)
    assert window.rows[0].status == "확인됨" and "감소" in window.rows[0].detail
    window.start_button.click()
    wait_until(lambda: window.table.item(0, 3).text() != "대기")
    window.cancel_button.click()
    wait_until(lambda: window.runner is None)
    assert window.rows[0].status == "취소됨"
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".vodcc")]


def test_unmatched_subtitle_is_reported(window, tmp_path, monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "information", lambda *args: shown.append(args[2]))
    for name in ("A 01.mp4", "B 01.mp4", "C 01.srt"):
        (tmp_path / name).write_bytes(b"x")
    window.add_paths([tmp_path])
    assert "C 01.srt" in shown[0]
    assert len(window.rows) == 2


def test_settings_are_remembered(window, tmp_path):
    window.option_rows["codec"].set_value("av1")
    window.close()
    assert MainWindow(window.store).option_rows["codec"].value() == "av1"
