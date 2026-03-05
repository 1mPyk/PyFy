import os
import shutil
import subprocess
import sys
import re

from PyQt5.QtCore import QTimer, QThread, pyqtSignal
from PyQt5.QtWidgets import QMessageBox

from utils.sanitize import sanitize_filename, remove_files_if_exist
from utils.logger import logger
from utils.files import ensure_dir
from ui.dialogs import DownloadHistoryDialog, DownloadProgressDialog
from config.constants import SONGS_DIR, COVERS_DIR


def get_ytdlp_path():
    return "yt-dlp.exe"


class DownloadWorker(QThread):

    success = pyqtSignal(str, str, object, object)
    error = pyqtSignal(str)
    progress = pyqtSignal(int)
    status = pyqtSignal(str)

    def __init__(self, url):
        super().__init__()
        self.url = url
        self._is_cancelled = False
        self.process = None

    def cancel(self):
        self._is_cancelled = True
        if self.process:
            try:
                self.process.kill()
            except Exception:
                pass
        self.status.emit("cancel_requested")

    def run(self):
        try:

            def progress_hook(pct):
                self.progress.emit(pct)
                self.status.emit("downloading")

            file_path, title, timeline, cover = audio_download(
                self.url,
                progress_hook=progress_hook,
                cancel_check=lambda: self._is_cancelled,
                worker=self,
            )

            if self._is_cancelled:
                self.error.emit("Cancelled")
                return

            self.success.emit(file_path, title, timeline, cover)

        except Exception as e:
            self.error.emit(str(e))


def audio_download(
    url_video_youtube, progress_hook=None, cancel_check=None, worker=None
):
    ensure_dir(SONGS_DIR)
    ensure_dir(COVERS_DIR)

    ytdlp = get_ytdlp_path()

    cmd = [
        ytdlp,
        "-U",
        "-f",
        "bestaudio[ext=webm]/bestaudio",
        "--concurrent-fragments",
        "8",
        "--write-thumbnail",
        "--newline",
        "-o",
        os.path.join(SONGS_DIR, "%(title)s.%(ext)s"),
        url_video_youtube,
    ]

    logger.info("Running yt-dlp: %s", " ".join(cmd))

    process = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )

    if worker:
        worker.process = process

    title = None

    for line in process.stdout:

        if cancel_check and cancel_check():
            process.kill()
            raise Exception("Download cancelled")

        m = re.search(r"\[download\]\s+(\d+\.?\d*)%", line)
        if m and progress_hook:
            pct = int(float(m.group(1)))
            progress_hook(pct)

        if "[download] Destination:" in line:
            try:
                title = line.split("Destination:")[-1].strip()
            except Exception:
                pass

    process.wait()

    if process.returncode != 0:
        raise Exception("yt-dlp failed")

    files = sorted(
        os.listdir(SONGS_DIR),
        key=lambda f: os.path.getmtime(os.path.join(SONGS_DIR, f)),
        reverse=True,
    )

    if not files:
        raise Exception("Download failed")

    file_name = files[0]

    audio_title = sanitize_filename(os.path.splitext(file_name)[0])

    webp_path = os.path.join(SONGS_DIR, f"{audio_title}.webp")
    cover_path = None

    if os.path.exists(webp_path):
        cover_path = os.path.join(COVERS_DIR, f"{audio_title}.webp")

        try:
            if os.path.exists(cover_path):
                os.remove(cover_path)

            shutil.move(webp_path, cover_path)
            logger.info("Cover moved to: %s", cover_path)
        except Exception:
            logger.exception("Error moving cover")

    logger.info("Download audio successful: %s", audio_title)

    return (
        os.path.join(SONGS_DIR, file_name),
        audio_title,
        None,
        cover_path,
    )


def download_from_youtube(self):
    url = self.topbar.url_input.text().strip()

    if not url:
        return

    if hasattr(self, "download_thread") and self.download_thread.isRunning():
        return

    self.last_download_url = url

    try:
        self.download_history.append(
            {"url": url, "title": None, "status": "started", "message": None}
        )
    except Exception:
        pass

    self.download_progress = DownloadProgressDialog(
        self,
        title=self._t("msg_downloading_title"),
        label=self._t("msg_downloading_text"),
    )

    self.download_thread = DownloadWorker(url)

    self.download_thread.progress.connect(
        lambda v: self.download_progress.set_progress(v)
    )

    self.download_thread.status.connect(lambda s: self.download_progress.set_status(s))

    self.download_progress.cancel_btn.clicked.connect(self.download_thread.cancel)

    self.download_thread.success.connect(self._on_download_finished)
    self.download_thread.error.connect(self._on_download_error)

    self.download_thread.finished.connect(lambda: self.download_progress.close())

    self.download_progress.show()
    self.download_thread.start()


def _on_download_finished(self, file_path, title, timeline, cover):
    self._force_close_download_msg()

    try:
        self.download_history.append(
            {
                "url": getattr(self, "last_download_url", None),
                "title": title,
                "status": "success",
                "message": None,
            }
        )
    except Exception:
        pass

    self.topbar.url_input.clear()
    self._scan_songs_dir()

    try:
        if hasattr(self, "download_history_dialog") and self.download_history_dialog:
            self.download_history_dialog.reload()
    except Exception:
        pass

    QMessageBox.information(self, self._t("download_done"), self._t("download_done"))


def _on_download_error(self, error_text):
    self._force_close_download_msg()

    try:
        self.download_history.append(
            {
                "url": getattr(self, "last_download_url", None),
                "title": None,
                "status": (
                    "error"
                    if error_text and "cancel" not in (error_text or "").lower()
                    else "cancelled"
                ),
                "message": str(error_text),
            }
        )

        if hasattr(self, "download_history_dialog") and self.download_history_dialog:
            self.download_history_dialog.reload()

    except Exception:
        pass

    if error_text and "cancel" in (error_text or "").lower():
        QMessageBox.information(
            self, self._t("msg_downloading_title"), "Download cancelled"
        )
        return

    try:
        res = QMessageBox.question(
            self,
            self._t("msg_error_title"),
            self._t("msg_error_download_hint") + "\n\nRetry?",
            QMessageBox.Retry | QMessageBox.Cancel,
        )

        if res == QMessageBox.Retry:
            if getattr(self, "last_download_url", None):
                self.topbar.url_input.setText(self.last_download_url)
                QTimer.singleShot(250, lambda: self.download_from_youtube())
            return

    except Exception:
        logger.exception("Error showing retry dialog")

    QMessageBox.critical(
        self, self._t("msg_error_title"), self._t("msg_error_download_hint")
    )


def _force_close_download_msg(self):
    logger.debug("HIDE DOWNLOAD MSG")

    if hasattr(self, "download_msg") and self.download_msg:
        try:
            self.download_msg.hide()
            self.download_msg.deleteLater()
        except Exception:
            pass

    if hasattr(self, "download_progress") and self.download_progress:
        try:
            self.download_progress.close()
            self.download_progress.deleteLater()
        except Exception:
            pass


def show_download_history(self):
    try:
        if (
            not hasattr(self, "download_history_dialog")
            or not self.download_history_dialog
        ):
            self.download_history_dialog = DownloadHistoryDialog(
                self, self.download_history
            )
        else:
            self.download_history_dialog.reload()

        self.download_history_dialog.show()
        self.download_history_dialog.raise_()
        self.download_history_dialog.activateWindow()

    except Exception as e:
        logger.exception("Error showing download history: %s", e)
        QMessageBox.critical(self, self._t("msg_error_title"), str(e))
        self.download_msg = None
