"""Application entry point: tray icon, dictation state machine, wiring."""
from __future__ import annotations

import hashlib
import logging
import logging.handlers
import os
import sys
import threading
import time
from pathlib import Path

# pythonw.exe has no console: sys.stdout/err are None and any library that prints
# (progress bars, warnings) would crash. Point them at the null device.
for _name in ("stdout", "stderr"):
    if getattr(sys, _name) is None:
        setattr(sys, _name, open(os.devnull, "w", encoding="utf-8"))

from PySide6.QtCore import QObject, Qt, QTimer, Signal  # noqa: E402
from PySide6.QtGui import QAction, QColor, QGuiApplication, QIcon, QPainter  # noqa: E402
from PySide6.QtNetwork import QLocalServer, QLocalSocket  # noqa: E402
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QPlainTextEdit, QSystemTrayIcon  # noqa: E402

from . import audio, config, downloads, gpu, textproc, win32  # noqa: E402
from .engine import Engine, pick_model  # noqa: E402
from .overlay import Overlay  # noqa: E402
from .ui import ASSETS, SettingsWindow  # noqa: E402

log = logging.getLogger("localvoice")

TAP_SECONDS = 0.35  # shorter press than this = tap = hands-free mode
MIN_AUDIO_SECONDS = 0.3


def _setup_logging():
    """Events and errors only. Transcribed text is never written to the log."""
    handler = logging.handlers.RotatingFileHandler(
        config.data_dir() / "app.log", maxBytes=512_000, backupCount=1, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    for noisy in ("faster_whisper", "huggingface_hub", "httpx", "httpx2", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    def hook(exc_type, exc, tb):
        log.critical("Unhandled error", exc_info=(exc_type, exc, tb))
    sys.excepthook = hook
    threading.excepthook = lambda a: log.critical("Unhandled thread error", exc_info=(a.exc_type, a.exc_value, a.exc_traceback))


def _pipe_name() -> str:
    user = os.environ.get("USERNAME", "") + os.environ.get("USERDOMAIN", "")
    return "LocalVoice-" + hashlib.sha256(user.encode()).hexdigest()[:16]


def _tray_icon(base: QIcon, recording: bool) -> QIcon:
    if not recording:
        return base
    pm = base.pixmap(64, 64)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QColor(18, 20, 26))
    p.setBrush(QColor("#FF4D5E"))
    p.drawEllipse(36, 36, 26, 26)
    p.end()
    return QIcon(pm)


class Controller(QObject):
    # Emitted from background threads, delivered on the UI thread.
    sig_press = Signal()
    sig_release = Signal(float)
    sig_cancel = Signal()
    sig_registered = Signal(bool, str)
    sig_engine = Signal(str, str)
    sig_result = Signal(int, str, str)  # job id, text, error
    sig_typed = Signal(int, bool, str)  # word count, ok, message
    sig_job = Signal(object)  # downloads.Job snapshot
    sig_loaded = Signal()
    sig_move = Signal(str, int, int)  # phase, done, total

    IDLE, RECORDING, HANDSFREE, TRANSCRIBING, FINISHING, WAITING = range(6)
    WAIT_SECONDS = 20  # how long finished text waits for you to click a text box
    TAIL_MS = 300  # keep recording briefly after release: people let go on the last syllable

    def __init__(self, app: QApplication, show: bool = True):
        super().__init__()
        self.app = app
        self.store = config.SettingsStore()
        self.s = self.store.load()
        self.state = self.IDLE
        self.job = 0
        self.last_text = ""  # memory only, for "Copy last dictation"
        self.engine_state = ("loading", "Starting…")

        self.icon = QIcon(str(ASSETS / "icon.png"))
        self.recorder = audio.Recorder()
        self.overlay = Overlay(level_source=lambda: self.recorder.level)
        self.gpu_info = gpu.detect()
        self.window = SettingsWindow(self.s, self.icon, self.gpu_info)
        self.window.changed.connect(self._on_settings)
        self.window.hotkey_capturing.connect(self._on_capturing)
        self.window.download_action.connect(self._on_download_action)
        self.window.storage_requested.connect(self._on_storage_requested)
        self.window.retry_gpu.connect(self._retry_gpu)

        self.engine = Engine()
        self._load_lock = threading.Lock()
        self._load_target = None  # (model name, device) the loader thread should reach
        self._loader = None
        self._gpu_failed: dict[str, str] = {}  # model -> reason (this session)
        self._gpu_dlls_loaded = False
        self._model_note = ""
        self._moving = False

        self._build_tray()
        for sig, slot in ((self.sig_press, self._on_press), (self.sig_release, self._on_release),
                          (self.sig_cancel, self._on_cancel), (self.sig_registered, self._on_registered),
                          (self.sig_engine, self._on_engine), (self.sig_result, self._on_result),
                          (self.sig_typed, self._on_typed), (self.sig_job, self._on_job),
                          (self.sig_loaded, self._update_processor_status), (self.sig_move, self._on_move)):
            sig.connect(slot, Qt.QueuedConnection)

        self.dl = downloads.DownloadManager(
            lambda: config.storage_root(self.s), on_update=self.sig_job.emit)

        self.hotkeys = None
        if win32.IS_WINDOWS:
            self.hotkeys = win32.HotkeyListener(
                self.s.hotkey_vk, self.s.hotkey_mods,
                on_press=self.sig_press.emit, on_release=self.sig_release.emit,
                on_cancel=self.sig_cancel.emit, on_registered=self.sig_registered.emit)
            self.hotkeys.start()
            # Keep the registry entry in sync with the setting (e.g. after reinstall).
            try:
                if self.s.autostart != win32.get_autostart(config.APP_NAME):
                    win32.set_autostart(config.APP_NAME, self.s.autostart)
            except OSError:
                log.exception("Autostart sync failed")

        self._max_timer = QTimer(self, interval=500, timeout=self._check_length)
        self._wait_timer = QTimer(self, interval=150, timeout=self._poll_target)
        self._wait_until = 0.0
        self._pending_text = ""
        self._forget_timer = QTimer(self, singleShot=True, interval=5 * 60 * 1000, timeout=self._forget_last)

        for key in self.dl.keys():
            self.window.update_job(self.dl.job(key), None)
        self._refresh_storage_label()
        if not self.dl.installed_models() and self.dl.job(self._wanted_key()).state == "missing":
            self.dl.start(self._wanted_key())  # first run: nothing to work with yet
        self._reconsider()

        if show or self.s.first_run:
            self.show_window()

    # ---------------- tray ----------------
    def _build_tray(self):
        self.tray = QSystemTrayIcon(self.icon, self)
        menu = QMenu()
        menu.setStyleSheet("QMenu{background:#161920;color:#E9ECF2;border:1px solid #2A303C;padding:6px;}"
                           "QMenu::item{padding:7px 22px;border-radius:6px;}"
                           "QMenu::item:selected{background:#26304F;}"
                           "QMenu::item:disabled{color:#5D6575;}"
                           "QMenu::separator{height:1px;background:#2A303C;margin:5px 8px;}")
        self.act_open = QAction("Open LocalVoice", self, triggered=self.show_window)
        self.act_copy = QAction("Copy last dictation", self, triggered=self._copy_last)
        self.act_copy.setEnabled(False)
        self.act_pause = QAction("Pause shortcut", self, checkable=True, toggled=self._on_pause)
        self.act_quit = QAction("Quit", self, triggered=self.quit)
        menu.addAction(self.act_open)
        menu.addAction(self.act_copy)
        menu.addAction(self.act_pause)
        menu.addSeparator()
        menu.addAction(self.act_quit)
        self._menu = menu
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda reason: self.show_window() if reason == QSystemTrayIcon.Trigger else None)
        self.tray.show()
        self._update_tooltip()

    def _update_tooltip(self):
        kind, msg = self.engine_state
        if self.act_pause.isChecked():
            msg = "Paused"
        elif kind == "ready":
            msg = f"Ready: hold {self.s.hotkey_label}"
        self.tray.setToolTip(f"LocalVoice: {msg}")

    def show_window(self):
        self.window.show()
        self.window.raise_()
        self.window.activateWindow()

    def _copy_last(self):
        if self.last_text:
            QGuiApplication.clipboard().setText(self.last_text.strip())
            self.overlay.flash("success", "Copied to clipboard", ms=1200)

    def _forget_last(self):
        self.last_text = ""
        self.act_copy.setEnabled(False)

    def _on_pause(self, paused):
        if self.hotkeys:
            self.hotkeys.paused = paused
        self.window.set_status(*(("paused", "Paused") if paused else self.engine_state))
        self._update_tooltip()

    def quit(self):
        if self.recorder.active:
            self.recorder.cancel()
        if self.hotkeys:
            self.hotkeys.stop()
        self.overlay.hide_now()
        self.tray.hide()
        self.app.quit()

    # ---------------- model ----------------
    def _wanted_key(self) -> str:
        return f"model:{config.model_name(self.s.quality, self.s.language)}"

    def _device_for(self, name: str) -> str:
        if (self.s.device == "gpu" and self.gpu_info and self.dl.gpu_installed()
                and name not in self._gpu_failed):
            return "gpu"
        return "cpu"

    def _reconsider(self):
        """Pick the best installed model + processor and load it in the background."""
        if self._moving:
            return
        name, note = pick_model(self.s, self.dl.installed_models())
        self._model_note = note
        self._usable = name is not None
        self.window.set_model_note(note if name else "")
        if name is None:
            job = self.dl.job(self._wanted_key())
            if job.state in ("running", "queued", "verifying"):
                self._on_engine("loading", "Downloading the speech model…")
            elif self.s.language != "en":
                self._on_engine("error", "Model needed: download the multilingual (Bangla) model under Downloads.")
            else:
                self._on_engine("error", "Model needed: download one under Downloads.")
            self._update_processor_status()
            return
        target = (name, self._device_for(name))
        with self._load_lock:
            self._load_target = target
            if self._loader is None or not self._loader.is_alive():
                self._loader = threading.Thread(target=self._loader_loop, name="model-load", daemon=True)
                self._loader.start()
        if self.engine.loaded == target:
            self._on_engine("ready", self._ready_text())
        self._update_processor_status()

    def _ready_text(self) -> str:
        if not self.engine.loaded:
            return "Ready"
        name, device = self.engine.loaded
        return f"Ready · {'GPU' if device == 'gpu' else 'CPU'}"

    def _loader_loop(self):
        while True:
            with self._load_lock:
                target = self._load_target
                if target is None or self.engine.loaded == target:
                    self._loader = None
                    self.sig_loaded.emit()
                    if target is not None:
                        self.sig_engine.emit("ready", self._ready_text())
                    return
            name, device = target
            model_dir = self.dl.models_root() / name
            gdir = self.dl.gpu_root()
            try:
                if device == "gpu":
                    self.sig_engine.emit("loading", "Testing the GPU…")
                    ok, msg = gpu.selftest(gdir, model_dir, self.gpu_info)
                    if not ok:
                        self._gpu_fail(name, msg)
                        continue
                    self._gpu_dlls_loaded = True
                self.sig_engine.emit("loading", f"Loading {name} on the {device.upper()}…")
                self.engine.load(name, model_dir, device, gdir)
            except Exception as exc:
                log.exception("Loading %s on %s failed", name, device)
                if device == "gpu":
                    self._gpu_fail(name, f"GPU error: {str(exc).splitlines()[0][:120] if str(exc) else type(exc).__name__}")
                    continue
                with self._load_lock:
                    if self._load_target == target:
                        self._load_target = None
                        self._loader = None
                self.sig_engine.emit("error", "Couldn't load the speech model. Try deleting and re-downloading it.")
                self.sig_loaded.emit()
                return

    def _gpu_fail(self, name, msg):
        self._gpu_failed[name] = msg
        with self._load_lock:
            if self._load_target and self._load_target[0] == name:
                self._load_target = (name, "cpu")  # fall back, keep dictation working
        self.sig_loaded.emit()

    def _retry_gpu(self):
        self._gpu_failed.clear()
        gpu.forget()
        self._reconsider()

    def _update_processor_status(self):
        loaded = self.engine.loaded
        name = loaded[0] if loaded else None
        if self.s.device == "cpu":
            kind, text = "muted", "Running on the CPU." if loaded else "Will run on the CPU."
        elif not self.gpu_info:
            kind, text = "warn", "No NVIDIA GPU found. Using the CPU."
        elif not self.dl.gpu_installed():
            kind, text = "warn", "Download the GPU support files below to use the GPU. Using the CPU until then."
        elif name and name in self._gpu_failed:
            self.window.set_processor_status("error", f"{self._gpu_failed[name]} Using the CPU instead.", True)
            return
        elif loaded and loaded[1] == "gpu":
            kind, text = "ok", f"✓ Running on the GPU ({name})."
        else:
            kind, text = "warn", "Starting on the GPU…"
        self.window.set_processor_status(kind, text)

    def _on_engine(self, kind, message):
        self.engine_state = (kind, message)
        if not self.act_pause.isChecked():
            self.window.set_status(kind, message)
        self._update_tooltip()
        if kind == "ready" and self.s.first_run:
            self.tray.showMessage("LocalVoice is ready",
                                  f"Hold {self.s.hotkey_label} in any app and speak.", self.icon, 5000)
            self.s.first_run = False
            self._save()
        if kind == "error":
            self.tray.showMessage("LocalVoice", message, QSystemTrayIcon.Warning, 8000)

    # ---------------- downloads ----------------
    def _on_job(self, job):
        active = self.engine.loaded[0] if self.engine.loaded else None
        self.window.update_job(job, active)
        if job.state in ("done", "missing", "error", "paused"):
            self._refresh_storage_label()
        if job.state == "done" or (job.state == "missing" and job.key.startswith("model:")):
            self._reconsider()
        if job.key == self._wanted_key() and job.state == "running" and not self.engine.loaded:
            pct = int(job.done * 100 / job.total) if job.total else 0
            self.window.set_status("loading", f"Downloading model… {pct}%")

    def _on_download_action(self, key, verb):
        if verb == "start":
            self.dl.start(key)
        elif verb == "pause":
            self.dl.pause(key)
        elif verb == "cancel":
            self.dl.cancel(key)
        elif verb == "delete":
            self._delete(key)

    def _delete(self, key):
        job = self.dl.job(key)
        if key == "gpu" and self._gpu_dlls_loaded:
            QMessageBox.information(
                self.window, config.APP_NAME,
                "Windows keeps the GPU files locked while LocalVoice has used them.\n\n"
                "Switch Processor to CPU, then Quit LocalVoice from the tray icon, open it again, and delete.")
            return
        name = "GPU support files" if key == "gpu" else key.split(":", 1)[1]
        size = downloads.human(job.installed_bytes) if job.installed_bytes else ""
        answer = QMessageBox.question(
            self.window, config.APP_NAME,
            f"Delete {name}{' (' + size + ')' if size else ''}?\n\nYou can download it again later.")
        if answer != QMessageBox.Yes:
            return
        try:
            self.dl.delete(key)
        except OSError:
            log.exception("Delete failed")
            QMessageBox.warning(self.window, config.APP_NAME, "Couldn't delete it (file in use). Restart LocalVoice and try again.")
        self._reconsider()

    def _refresh_storage_label(self):
        root = config.storage_root(self.s)
        try:
            root.mkdir(parents=True, exist_ok=True)
            free = downloads.shutil.disk_usage(root).free
        except OSError:
            free = None
        self.window.set_storage(str(root), free)

    def _on_storage_requested(self, path):
        new_root = Path(os.path.normpath(path))
        old_root = config.storage_root(self.s)
        if not config.is_valid_storage_dir(str(new_root)):
            QMessageBox.warning(self.window, config.APP_NAME, "Please choose a folder on a local drive (not a network share).")
            return
        try:
            same = os.path.realpath(new_root) == os.path.realpath(old_root)
        except OSError:
            same = False
        if same:
            return
        try:  # must be writable by us
            new_root.mkdir(parents=True, exist_ok=True)
            probe = new_root / ".localvoice-write-test"
            probe.write_bytes(b"ok")
            probe.unlink()
        except OSError:
            QMessageBox.warning(self.window, config.APP_NAME, "LocalVoice can't write to that folder. Choose another one.")
            return

        to_move = 0
        for sub in ("models", "gpu"):
            src = old_root / sub
            if src.exists() and os.path.realpath(src) != os.path.realpath(new_root / sub):
                to_move += downloads.dir_size(src)
        move = False
        if to_move:
            box = QMessageBox(self.window)
            box.setWindowTitle(config.APP_NAME)
            box.setText(f"Move your downloaded files ({downloads.human(to_move)}) to the new folder?")
            box.setInformativeText("Recommended. If you don't move them, they stay in the old folder and "
                                   "the models must be downloaded again.")
            move_btn = box.addButton("Move files", QMessageBox.AcceptRole)
            box.addButton("Don't move", QMessageBox.DestructiveRole)
            cancel_btn = box.addButton(QMessageBox.Cancel)
            box.exec()
            if box.clickedButton() is cancel_btn:
                return
            move = box.clickedButton() is move_btn
            if move and downloads.shutil.disk_usage(new_root).free < to_move * 1.05:
                QMessageBox.warning(self.window, config.APP_NAME, "There isn't enough free space in that folder.")
                return
            if move and self._gpu_dlls_loaded and (old_root / "gpu").exists():
                QMessageBox.information(
                    self.window, config.APP_NAME,
                    "The GPU files are in use, so they'll be copied but the old copy can only be removed "
                    "after you restart LocalVoice.")

        self.dl.pause_all()
        self._moving = True
        self.window.set_move_progress("Getting ready…")

        def work():
            try:
                self.dl.wait_idle(60)
                if move:
                    self.engine.unload()  # model files must not be in use while moving
                    downloads.move_storage(old_root, new_root,
                                           lambda d, t: self.sig_move.emit("progress", d, t))
                self.sig_move.emit("done:" + str(new_root), 0, 0)
            except Exception as exc:
                log.exception("Moving downloads failed")
                self.sig_move.emit("error:" + downloads._friendly(exc), 0, 0)
        threading.Thread(target=work, name="move", daemon=True).start()

    def _on_move(self, phase, done, total):
        if phase == "progress":
            self.window.set_move_progress(
                f"Moving downloads… {downloads.human(done)} of {downloads.human(total)}", done, total)
            return
        self._moving = False
        self.window.set_move_progress(None)
        if phase.startswith("error:"):
            QMessageBox.warning(self.window, config.APP_NAME,
                                f"Moving failed, so nothing was changed.\n\n{phase[6:]}")
        else:
            new_root = phase[5:]
            self.s.storage_dir = "" if os.path.normcase(new_root) == os.path.normcase(str(config.default_storage())) else new_root
            self._save()
        self.dl.refresh()
        for key in self.dl.keys():
            self.window.update_job(self.dl.job(key), None)
        self._refresh_storage_label()
        self._reconsider()

    # ---------------- settings ----------------
    def _save(self):
        try:
            self.store.save(self.s)
        except OSError:
            log.exception("Saving settings failed")

    def _on_settings(self, s, changed):
        self._save()
        if "hotkey" in changed and self.hotkeys:
            self.hotkeys.set_hotkey(s.hotkey_vk, s.hotkey_mods)
        if changed & {"quality", "language", "device"}:
            self.window.update_job(self.dl.job(self._wanted_key()),
                                   self.engine.loaded[0] if self.engine.loaded else None)
            self._reconsider()
        if "autostart" in changed:
            try:
                win32.set_autostart(config.APP_NAME, s.autostart)
            except OSError:
                log.exception("Autostart change failed")
        self._update_tooltip()

    def _on_capturing(self, active):
        # Let the settings window receive the old shortcut while choosing a new one.
        if self.hotkeys:
            self.hotkeys.paused = active or self.act_pause.isChecked()

    def _on_registered(self, ok, message):
        self.window.set_hotkey_error("" if ok else message)
        if not ok:
            self.tray.showMessage("LocalVoice", message, QSystemTrayIcon.Warning, 8000)
            log.warning("Hotkey registration failed")

    # ---------------- dictation state machine ----------------
    def _on_press(self):
        if self.state == self.WAITING:  # start a new dictation; the old text stays copyable
            self._wait_timer.stop()
            self._pending_text = ""
            self._to_idle()
        if self.state == self.IDLE:
            self._start_recording()
        elif self.state == self.HANDSFREE:
            self._finish()
        elif self.state == self.TRANSCRIBING:
            self.overlay.busy("Still transcribing…", "Esc to cancel")

    def _on_release(self, held):
        if self.state != self.RECORDING:
            return
        if held < TAP_SECONDS:
            self.state = self.HANDSFREE
            self.overlay.listening("Tap the shortcut to finish · Esc cancels", title="Hands-free", restart=False)
        else:
            self._finish()

    def _on_cancel(self):
        if self.state == self.WAITING:
            self._wait_timer.stop()
            self._pending_text = ""
            self._to_idle()
            self.overlay.flash("info", "Not typed. Text kept in tray › Copy last dictation", ms=3000)
            return
        if self.state in (self.RECORDING, self.HANDSFREE, self.FINISHING):
            self.recorder.cancel()
        elif self.state != self.TRANSCRIBING:
            return
        self.job += 1  # any transcription in flight is discarded
        self._to_idle()
        self.overlay.flash("info", "Cancelled", ms=900)

    def _start_recording(self):
        if not getattr(self, "_usable", True):
            self.overlay.flash("info", "This language needs a model download",
                               "Open LocalVoice › Downloads", ms=3000)
            return
        if not self.engine.ready and self._loader is None:
            job = self.dl.job(self._wanted_key())
            hint = (f"Downloading: {int(job.done * 100 / job.total)}%" if job.state == "running" and job.total
                    else "Open LocalVoice and download a model under Downloads")
            self.overlay.flash("info", "No speech model yet", hint, ms=3000)
            return
        try:
            self.recorder.start(self.s.microphone)
        except audio.MicrophoneError as exc:
            self.overlay.flash("error", str(exc), "Check Windows Settings › Privacy › Microphone", ms=3500)
            return
        self.state = self.RECORDING
        self._sound("start")
        if self.hotkeys:
            self.hotkeys.enable_escape(True)
        self.tray.setIcon(_tray_icon(self.icon, True))
        self.overlay.listening("Release to type · Esc cancels")
        self._max_timer.start()

    def _check_length(self):
        if self.state in (self.RECORDING, self.HANDSFREE) and self.recorder.seconds >= audio.MAX_SECONDS:
            self._finish()

    def _finish(self):
        if self.state not in (self.RECORDING, self.HANDSFREE):
            return
        self.state = self.FINISHING
        self._max_timer.stop()
        self._finish_token = getattr(self, "_finish_token", 0) + 1
        token = self._finish_token
        QTimer.singleShot(self.TAIL_MS, lambda: self._finish_now(token))

    def _finish_now(self, token=None):
        if self.state != self.FINISHING or token != self._finish_token:
            return  # cancelled during the tail
        samples = self.recorder.stop()
        self._sound("stop")
        self.tray.setIcon(self.icon)
        if samples.size < MIN_AUDIO_SECONDS * audio.TARGET_RATE:
            self._to_idle()
            self.overlay.flash("info", "Too short", "Hold the shortcut while you speak", ms=1400)
            return
        self.state = self.TRANSCRIBING
        self.job += 1
        job = self.job
        if self.engine_state[0] == "ready":
            self.overlay.busy("Transcribing…", "Esc to cancel")
        else:
            self.overlay.busy("Waiting for the speech model…", self.engine_state[1])
        settings = config.Settings.from_dict(self.s.to_dict())  # snapshot

        def work():
            try:
                deadline = time.monotonic() + 180
                while not self.engine.ready and self._loader is not None and time.monotonic() < deadline:
                    time.sleep(0.1)  # a model is still loading: wait for it
                if not self.engine.ready:
                    self.sig_result.emit(job, "", "No speech model yet. Open LocalVoice › Downloads")
                    return
                result = self.engine.transcribe(samples, settings)
                text = textproc.finalize(result.text, fillers=settings.remove_fillers,
                                         trailing_space=settings.trailing_space)
                self.sig_result.emit(job, text, "")
            except Exception:
                log.exception("Transcription failed")
                self.sig_result.emit(job, "", "Transcription failed. See app.log")
            finally:
                samples.fill(0)
        threading.Thread(target=work, name="transcribe", daemon=True).start()

    def _on_result(self, job, text, error):
        if job != self.job or self.state != self.TRANSCRIBING:
            return  # cancelled
        self._to_idle()
        if error:
            self.overlay.flash("error", error, ms=3000)
            return
        if not text.strip():
            self.overlay.flash("info", "No speech detected", "Speak a bit louder or closer to the mic", ms=1800)
            return
        self.last_text = text
        self.act_copy.setEnabled(True)
        self._forget_timer.start()  # forget the last dictation after 5 minutes
        blocker = self._typing_blocker()
        if blocker:
            # Don't lose the text: wait for the user to click into a normal text box.
            self.state = self.WAITING
            self._pending_text = text
            self._wait_until = time.monotonic() + self.WAIT_SECONDS
            title = {"admin": "Can't type into an admin window",
                     "own": "Click where the text should go",
                     "shell": "Click where the text should go",
                     "none": "Click where the text should go"}[blocker]
            self.overlay.hold("info", title, f"Click a text box · {self.WAIT_SECONDS} s · Esc cancels")
            if self.hotkeys:
                self.hotkeys.enable_escape(True)
            self._wait_timer.start()
            return
        self._type_now(text)

    def _typing_blocker(self):
        if not win32.IS_WINDOWS:
            return None
        if win32.foreground_pid() == os.getpid() and isinstance(QApplication.focusWidget(), QPlainTextEdit):
            return None  # dictating into LocalVoice's own Custom words box is fine
        return win32.typing_blocker()

    def _poll_target(self):
        if self.state != self.WAITING:
            self._wait_timer.stop()
            return
        if self._typing_blocker() is None:
            self._wait_timer.stop()
            text, self._pending_text = self._pending_text, ""
            self._type_now(text)
            return
        left = int(self._wait_until - time.monotonic())
        if left <= 0:
            self._wait_timer.stop()
            self._pending_text = ""
            self._to_idle()
            self.overlay.flash("info", "Text kept: tray › Copy last dictation", ms=3500)
        else:
            self.overlay.set_hint(f"Click a text box · {left} s · Esc cancels")

    def _type_now(self, text):
        self.state = self.TRANSCRIBING  # busy until typing completes
        if self.hotkeys:
            self.hotkeys.enable_escape(False)

        def work():
            win32.wait_for_modifiers_released()
            ok = win32.type_text(text)
            self.sig_typed.emit(textproc.word_count(text), ok, "")
        threading.Thread(target=work, name="type", daemon=True).start()

    def _on_typed(self, words, ok, _msg):
        self._to_idle()
        if ok:
            self.overlay.flash("success", f"Typed {words} word{'s' if words != 1 else ''}", ms=1100)
        else:
            self.overlay.flash("error", "Windows blocked typing here", "Use tray › Copy last dictation", ms=3500)

    def _to_idle(self):
        self.state = self.IDLE
        self._max_timer.stop()
        self.tray.setIcon(self.icon)
        if self.hotkeys:
            self.hotkeys.enable_escape(False)

    def _sound(self, which):
        if self.s.sounds:
            win32.play_sound(str(ASSETS / f"{which}.wav"))


def main() -> int:
    _setup_logging()
    if win32.IS_WINDOWS:  # own taskbar identity/icon instead of Python's
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("LocalVoice.App")
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName(config.APP_NAME)
    app.setQuitOnLastWindowClosed(False)

    # Started by Windows at sign-in ("Start with Windows"): stay quietly in the tray.
    # Started by you (shortcut / Start menu): open the window so you can see it's running.
    background = "--background" in sys.argv

    pipe = _pipe_name()
    if not win32.acquire_single_instance(config.APP_NAME):
        # Already running: ask that copy to show its window, then exit. Retry for a few
        # seconds in case the first copy is still starting up.
        for _ in range(20):
            sock = QLocalSocket()
            sock.connectToServer(pipe)
            if sock.waitForConnected(400):
                sock.write(b"show")
                sock.waitForBytesWritten(1000)
                sock.disconnectFromServer()
                break
            time.sleep(0.4)
        return 0

    if not QSystemTrayIcon.isSystemTrayAvailable():
        QMessageBox.critical(None, config.APP_NAME, "No system tray available.")
        return 1

    # Listen before the (slower) controller start-up so a second click is never lost.
    state = {"controller": None, "show_pending": False}
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.UserAccessOption)  # only this Windows user may connect
    QLocalServer.removeServer(pipe)
    server.listen(pipe)

    def on_conn():
        conn = server.nextPendingConnection()
        if conn is None:
            return

        def on_read():
            if bytes(conn.read(16)) == b"show":  # the only command we accept
                if state["controller"]:
                    state["controller"].show_window()
                else:
                    state["show_pending"] = True
            conn.disconnectFromServer()
        conn.readyRead.connect(on_read)
        QTimer.singleShot(2000, conn.abort)
    server.newConnection.connect(on_conn)

    controller = Controller(app, show=not background)
    state["controller"] = controller
    if state["show_pending"]:
        controller.show_window()

    log.info("LocalVoice %s started", config.APP_VERSION)
    code = app.exec()
    log.info("LocalVoice stopped")
    logging.shutdown()
    # Exit immediately. A normal exit waits for background threads, and an unfinished
    # model download would keep an invisible copy of the app alive, blocking the next
    # start. The download resumes from where it stopped next time.
    os._exit(code)
