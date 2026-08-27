"""
Koan Desktop Popup — компактное окно поверх всех окон (Windows).

Возможности:
 • Поле ввода + кнопка "Отправить" → POST /api/chat (SSE-стриминг).
 • Кнопка Mic — запись аудио (sounddevice → WAV) и отправка в чат.
 • Кнопка Cam — снимок с веб-камеры (OpenCV → PNG) и отправка в чат.
 • Область с последним ответом Koan — обновляется по мере стриминга.
 • Окно безрамочное, всегда поверх, draggable за заголовок.

Запуск: `koan.exe popup [--port 3000]`
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Optional


# ── Конфиг по умолчанию ─────────────────────────────────────────────
DEFAULT_PORT = 3000
WINDOW_W = 360
WINDOW_H = 360
WINDOW_MARGIN = 24  # отступ от правого/нижнего края экрана


def _http_post_stream(url: str, payload: dict, on_token, on_done, on_error):
    """Отправить POST с JSON и читать SSE-стрим (data: {...}) построчно.

    Каждое событие парсится как JSON. ``on_token(text)`` вызывается с
    инкрементом; ``on_done()`` — по завершению; ``on_error(msg)`` — при сбое.
    """
    try:
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
            },
        )
        with urllib.request.urlopen(req, timeout=600) as resp:
            buffer = b""
            while True:
                chunk = resp.read(1024)
                if not chunk:
                    break
                buffer += chunk
                # Разделяем по \n\n (SSE event boundary)
                while b"\n\n" in buffer:
                    raw, buffer = buffer.split(b"\n\n", 1)
                    for line in raw.split(b"\n"):
                        if not line.startswith(b"data:"):
                            continue
                        data = line[5:].strip()
                        if not data:
                            continue
                        try:
                            evt = json.loads(data.decode("utf-8", "replace"))
                        except Exception:
                            continue
                        if evt.get("token"):
                            on_token(evt["token"])
                        if evt.get("done"):
                            on_done()
                            return
        on_done()
    except Exception as e:
        on_error(f"{type(e).__name__}: {e}")


def _record_audio(duration_s: float, out_path: Path) -> Optional[str]:
    """Записать аудио заданной длительности → WAV. Возвращает None или текст ошибки."""
    try:
        import sounddevice as sd  # type: ignore
        import numpy as np  # type: ignore
        import wave
    except Exception as e:
        return f"sounddevice/numpy не установлен: {e}"

    try:
        sample_rate = 16000
        frames = int(duration_s * sample_rate)
        audio = sd.rec(frames, samplerate=sample_rate, channels=1, dtype="int16")
        sd.wait()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(out_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(audio.tobytes())
        return None
    except Exception as e:
        return f"Ошибка записи: {type(e).__name__}: {e}"


def _capture_camera(out_path: Path) -> Optional[str]:
    """Снимок с камеры по индексу 0 → PNG. Возвращает None или текст ошибки."""
    try:
        import cv2  # type: ignore
    except Exception as e:
        return f"opencv-python не установлен: {e}"

    cap = None
    try:
        cap = cv2.VideoCapture(0, cv2.CAP_DSHOW)
        if not cap.isOpened():
            return "Камера недоступна (cv2.VideoCapture(0))"
        # Прогрев — первые кадры часто чёрные
        for _ in range(5):
            cap.read()
        ok, frame = cap.read()
        if not ok or frame is None:
            return "Не удалось прочитать кадр"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(out_path), frame)
        return None
    except Exception as e:
        return f"Ошибка камеры: {type(e).__name__}: {e}"
    finally:
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass


def run_popup(port: int = DEFAULT_PORT):
    """Запустить PyQt6-окно. Блокирующий вызов (event loop)."""
    try:
        from PyQt6.QtCore import Qt, QPoint, QTimer, pyqtSignal
        from PyQt6.QtGui import QFont, QCursor, QGuiApplication
        from PyQt6.QtWidgets import (
            QApplication, QWidget, QVBoxLayout, QHBoxLayout,
            QLabel, QLineEdit, QPushButton, QTextEdit, QFrame,
        )
    except ImportError as e:
        print(f"[popup] PyQt6 не установлен: {e}")
        print("       pip install PyQt6")
        return 1

    # Папка для аудио/фото снимков
    if getattr(sys, "frozen", False):
        data_root = Path(sys.executable).resolve().parent.parent.parent / "data"
    else:
        data_root = Path.cwd() / "build" / "data"
    capture_dir = data_root / "_popup_captures"

    chat_url = f"http://127.0.0.1:{port}/api/chat"

    class PopupWindow(QWidget):
        token_received = pyqtSignal(str)
        stream_done = pyqtSignal()
        stream_error = pyqtSignal(str)
        status_signal = pyqtSignal(str)

        def __init__(self):
            super().__init__()
            self.setWindowTitle("Koan")
            self.setWindowFlags(
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.Tool
            )
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
            self.resize(WINDOW_W, WINDOW_H)

            # Позиция: нижний правый угол основного экрана
            screen = QGuiApplication.primaryScreen()
            if screen is not None:
                geom = screen.availableGeometry()
                self.move(
                    geom.right() - WINDOW_W - WINDOW_MARGIN,
                    geom.bottom() - WINDOW_H - WINDOW_MARGIN,
                )

            self._drag_pos: Optional[QPoint] = None
            self._streaming = False
            self._answer_buf: list[str] = []

            self._build_ui()

            # Сигналы из фонового потока → main thread
            self.token_received.connect(self._on_token)
            self.stream_done.connect(self._on_done)
            self.stream_error.connect(self._on_error)
            self.status_signal.connect(self._set_status)

        def _build_ui(self):
            self.setStyleSheet(
                "QWidget#root { background: #14191e; border: 1px solid #00c8b4; border-radius: 12px; }"
                "QLabel { color: #e6eef5; }"
                "QLabel#title { color: #00e6d2; font-weight: bold; font-size: 14px; }"
                "QLabel#status { color: #7e8a96; font-size: 11px; }"
                "QTextEdit { background: #0d1115; color: #d8e0e7; border: 1px solid #1f2730; "
                "  border-radius: 8px; padding: 6px; font-size: 12px; }"
                "QLineEdit { background: #0d1115; color: #e6eef5; border: 1px solid #1f2730; "
                "  border-radius: 8px; padding: 6px 8px; font-size: 13px; }"
                "QPushButton { background: #1f2730; color: #e6eef5; border: 1px solid #2a3540; "
                "  border-radius: 8px; padding: 6px 10px; font-size: 12px; }"
                "QPushButton:hover { background: #263240; border-color: #00c8b4; }"
                "QPushButton:pressed { background: #0d1115; }"
                "QPushButton#close { background: transparent; border: none; color: #7e8a96; }"
                "QPushButton#close:hover { color: #ff5060; }"
            )

            root = QFrame(self)
            root.setObjectName("root")
            root.setGeometry(0, 0, WINDOW_W, WINDOW_H)

            layout = QVBoxLayout(root)
            layout.setContentsMargins(10, 8, 10, 10)
            layout.setSpacing(6)

            # ── Header (drag area) ──
            header = QHBoxLayout()
            title = QLabel("🧠 Koan")
            title.setObjectName("title")
            header.addWidget(title)
            header.addStretch(1)
            self.status_label = QLabel("готов")
            self.status_label.setObjectName("status")
            header.addWidget(self.status_label)
            close_btn = QPushButton("✕")
            close_btn.setObjectName("close")
            close_btn.setFixedSize(22, 22)
            close_btn.clicked.connect(self.close)
            header.addWidget(close_btn)
            layout.addLayout(header)

            # ── Last answer area ──
            self.answer_view = QTextEdit()
            self.answer_view.setReadOnly(True)
            self.answer_view.setPlaceholderText("Последний ответ Koan появится здесь…")
            layout.addWidget(self.answer_view, 1)

            # ── Input row ──
            input_row = QHBoxLayout()
            input_row.setSpacing(4)
            self.input = QLineEdit()
            self.input.setPlaceholderText("Сообщение…")
            self.input.returnPressed.connect(self._send_text)
            input_row.addWidget(self.input, 1)
            send_btn = QPushButton("➤")
            send_btn.setToolTip("Отправить (Enter)")
            send_btn.setFixedWidth(36)
            send_btn.clicked.connect(self._send_text)
            input_row.addWidget(send_btn)
            layout.addLayout(input_row)

            # ── Action buttons ──
            actions = QHBoxLayout()
            actions.setSpacing(4)
            self.mic_btn = QPushButton("🎙 Mic")
            self.mic_btn.setToolTip("Записать 5 сек и отправить")
            self.mic_btn.clicked.connect(self._on_mic)
            actions.addWidget(self.mic_btn, 1)
            self.cam_btn = QPushButton("📷 Cam")
            self.cam_btn.setToolTip("Снимок с веб-камеры")
            self.cam_btn.clicked.connect(self._on_cam)
            actions.addWidget(self.cam_btn, 1)
            layout.addLayout(actions)

        # ── Window dragging (frameless) ──
        def mousePressEvent(self, event):
            if event.button() == Qt.MouseButton.LeftButton and event.position().y() < 32:
                self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                event.accept()

        def mouseMoveEvent(self, event):
            if self._drag_pos and event.buttons() & Qt.MouseButton.LeftButton:
                self.move(event.globalPosition().toPoint() - self._drag_pos)
                event.accept()

        def mouseReleaseEvent(self, event):
            self._drag_pos = None

        # ── Streaming logic ──
        def _set_status(self, text: str):
            self.status_label.setText(text)

        def _send_message(self, msg: str):
            if self._streaming:
                self._set_status("занято…")
                return
            if not msg.strip():
                return
            self._streaming = True
            self._answer_buf = []
            self.answer_view.clear()
            self._set_status("отправка…")
            self.input.clear()

            def worker():
                _http_post_stream(
                    chat_url,
                    {"message": msg},
                    on_token=lambda t: self.token_received.emit(t),
                    on_done=lambda: self.stream_done.emit(),
                    on_error=lambda m: self.stream_error.emit(m),
                )

            threading.Thread(target=worker, daemon=True, name="popup-chat").start()

        def _send_text(self):
            self._send_message(self.input.text())

        def _on_token(self, token: str):
            self._answer_buf.append(token)
            self.answer_view.setPlainText("".join(self._answer_buf))
            cursor = self.answer_view.textCursor()
            cursor.movePosition(cursor.MoveOperation.End)
            self.answer_view.setTextCursor(cursor)
            self._set_status("ответ…")

        def _on_done(self):
            self._streaming = False
            self._set_status("готов")

        def _on_error(self, msg: str):
            self._streaming = False
            self.answer_view.setPlainText(f"[Ошибка] {msg}")
            self._set_status("ошибка")

        # ── Mic / Cam ──
        def _on_mic(self):
            if self._streaming:
                self._set_status("занято…")
                return
            self.mic_btn.setEnabled(False)
            self._set_status("запись 5 сек…")
            ts = time.strftime("%Y%m%d_%H%M%S")
            out = capture_dir / f"mic_{ts}.wav"

            def worker():
                err = _record_audio(5.0, out)
                if err:
                    self.stream_error.emit(err)
                    self.status_signal.emit("микрофон ошибка")
                else:
                    self.status_signal.emit("отправка аудио…")
                    self._send_audio_message(out)
                # restore button
                QTimer.singleShot(0, lambda: self.mic_btn.setEnabled(True))

            threading.Thread(target=worker, daemon=True, name="popup-mic").start()

        def _on_cam(self):
            if self._streaming:
                self._set_status("занято…")
                return
            self.cam_btn.setEnabled(False)
            self._set_status("снимок…")
            ts = time.strftime("%Y%m%d_%H%M%S")
            out = capture_dir / f"cam_{ts}.png"

            def worker():
                err = _capture_camera(out)
                if err:
                    self.stream_error.emit(err)
                    self.status_signal.emit("камера ошибка")
                else:
                    self.status_signal.emit("отправка фото…")
                    self._send_capture_message(out, "Снимок с веб-камеры")
                QTimer.singleShot(0, lambda: self.cam_btn.setEnabled(True))

            threading.Thread(target=worker, daemon=True, name="popup-cam").start()

        def _send_audio_message(self, path: Path):
            text = (
                f"[Голосовое сообщение, файл: {path}]\n"
                "Расшифруй (если есть Whisper или подобный инструмент) и ответь."
            )
            # На главном потоке через сигнал
            QTimer.singleShot(0, lambda: self._send_message(text))

        def _send_capture_message(self, path: Path, hint: str):
            text = (
                f"[{hint}, файл: {path}]\n"
                "Опиши, что на изображении, и при необходимости предложи действие."
            )
            QTimer.singleShot(0, lambda: self._send_message(text))

    app = QApplication.instance() or QApplication(sys.argv)
    win = PopupWindow()
    win.show()
    app.exec()
    return 0


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Koan Desktop Popup (always-on-top)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args()
    return run_popup(port=args.port)


if __name__ == "__main__":
    sys.exit(main())
