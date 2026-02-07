# agent_win.py
# pip install PyQt6 PyQt6-WebEngine pillow google-genai
# Set API key (PowerShell):  setx GEMINI_API_KEY "YOUR_KEY"
# Run: python agent_win.py

import os
import json
import sys
from io import BytesIO

from PIL import Image

from PyQt6.QtCore import QUrl, Qt, QObject, pyqtSignal, QRunnable, QThreadPool, pyqtSlot
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
    QSplitter,
    QListWidget,
    QListWidgetItem,
)

from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineSettings
from PyQt6.QtWebEngineWidgets import QWebEngineView

from google import genai
from google.genai import types


# ----------------------------
# Helpers
# ----------------------------

def qpixmap_to_png_bytes(pixmap: QPixmap) -> bytes:
    """Convert QPixmap -> PNG bytes."""
    buffer = BytesIO()
    image = pixmap.toImage()
    width = image.width()
    height = image.height()
    ptr = image.bits()
    ptr.setsize(image.sizeInBytes())
    pil = Image.frombytes("RGBA", (width, height), bytes(ptr), "raw", "BGRA")
    pil.save(buffer, format="PNG")
    return buffer.getvalue()


def normalize_url(url_text: str) -> str:
    url_text = (url_text or "").strip()
    if not url_text:
        return ""
    if not (url_text.startswith("http://") or url_text.startswith("https://")):
        url_text = "https://" + url_text
    return url_text


def trim_text_for_tokens(text: str, max_chars: int = 15000) -> str:
    text = text or ""
    text = text.strip()
    if len(text) <= max_chars:
        return text
    return text[:max_chars]


# ----------------------------
# Worker infrastructure (no UI freeze)
# ----------------------------

class WorkerSignals(QObject):
    finished = pyqtSignal(str)     # result text
    error = pyqtSignal(str)        # error message
    status = pyqtSignal(str)       # status updates


class GeminiWorker(QRunnable):
    """
    Runs Gemini request in a background thread.
    mode: "text" or "image"
    """
    def __init__(self, client: genai.Client, model: str, prompt: str,
                 mode: str, page_url: str, page_text: str = "", image_png: bytes = b""):
        super().__init__()
        self.client = client
        self.model = model
        self.prompt = prompt
        self.mode = mode
        self.page_url = page_url
        self.page_text = page_text
        self.image_png = image_png
        self.signals = WorkerSignals()

    def run(self):
        try:
            self.signals.status.emit("Sending to Gemini…")

            if self.mode == "text":
                url_head = (self.page_url or "")[:200]
                text_payload = trim_text_for_tokens(self.page_text, 15000)

                contents = [
                    f"{self.prompt}\n\nURL: {url_head}\n\n--- PAGE TEXT START ---\n"
                    f"{text_payload}\n--- PAGE TEXT END ---"
                ]
                resp = self.client.models.generate_content(model=self.model, contents=contents)
                out = resp.text or "(No text returned)"
                self.signals.finished.emit(out)
                return

            if self.mode == "image":
                if not self.image_png:
                    self.signals.error.emit("No image provided to GeminiWorker.")
                    return
                contents = [
                    self.prompt,
                    types.Part.from_bytes(data=self.image_png, mime_type="image/png"),
                ]
                resp = self.client.models.generate_content(model=self.model, contents=contents)
                out = resp.text or "(No text returned)"
                self.signals.finished.emit(out)
                return

            self.signals.error.emit(f"Unknown mode: {self.mode}")

        except Exception as e:
            self.signals.error.emit(str(e))


# ----------------------------
# WebEngine Page (handle popups)
# ----------------------------

class BrowserPage(QWebEnginePage):
    def __init__(self, profile: QWebEngineProfile, view: QWebEngineView, popup_handler=None, parent=None):
        super().__init__(profile, parent)
        self._view = view
        self._popup_handler = popup_handler

    def createWindow(self, _type):
        # Many "Sign in" flows open a popup; open it in a new window.
        if self._popup_handler is None:
            return super().createWindow(_type)
        popup_view = self._popup_handler()
        popup_page = BrowserPage(self.profile(), popup_view, self._popup_handler, popup_view)
        popup_view.setPage(popup_page)
        return popup_page


# ----------------------------
# Main Window
# ----------------------------

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Embedded Browser → Gemini Analyzer (Windows)")
        self.resize(1280, 820)

        # ---- API key (ENV ONLY; do NOT hardcode) ----
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            QMessageBox.critical(
                self,
                "Missing API key",
                "GEMINI_API_KEY environment variable not found.\n\n"
                "PowerShell:\n  setx GEMINI_API_KEY \"YOUR_KEY\"\n\n"
                "Close & re-open terminal, then run again."
            )
            raise SystemExit(1)

        self.client = genai.Client(api_key=api_key)
        self.model_name = "gemini-2.5-flash"

        self.threadpool = QThreadPool.globalInstance()

        # ---- Top toolbar ----
        self.url_bar = QLineEdit()
        self.url_bar.setPlaceholderText("Enter URL (e.g., https://example.com)")

        self.go_btn = QPushButton("Go")

        self.analyze_text_btn = QPushButton("Analyze Text")
        self.analyze_img_btn = QPushButton("Analyze Image")
        self.analyze_auto_btn = QPushButton("Analyze Auto")

        self.clear_cookies_btn = QPushButton("Clear Cookies")
        self.add_fav_btn = QPushButton("Add Favorite")

        top = QHBoxLayout()
        top.addWidget(QLabel("URL:"))
        top.addWidget(self.url_bar, 1)
        top.addWidget(self.go_btn)
        top.addWidget(self.add_fav_btn)
        top.addWidget(self.analyze_text_btn)
        top.addWidget(self.analyze_img_btn)
        top.addWidget(self.analyze_auto_btn)
        top.addWidget(self.clear_cookies_btn)

        # ---- Persistent browser profile ----
        base_dir = os.getenv("LOCALAPPDATA", os.path.expanduser("~\\AppData\\Local"))
        profile_root = os.path.join(base_dir, "rcBrowser")
        os.makedirs(profile_root, exist_ok=True)
        storage_path = os.path.join(profile_root, "storage")
        cache_path = os.path.join(profile_root, "cache")
        os.makedirs(storage_path, exist_ok=True)
        os.makedirs(cache_path, exist_ok=True)
        print(f"[rcBrowser] profile_root: {profile_root}")
        print(f"[rcBrowser] storage:      {storage_path}")
        print(f"[rcBrowser] cache:        {cache_path}")
        self.fav_path = os.path.join(profile_root, "favorites.json")

        self.web_profile = QWebEngineProfile("rcProfile", self)
        self.web_profile.setPersistentStoragePath(storage_path)
        self.web_profile.setCachePath(cache_path)
        self.web_profile.setPersistentCookiesPolicy(
            QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies
        )
        self.web_profile.setHttpUserAgent(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/122.0.0.0 Safari/537.36"
        )
        self.web_profile.setHttpAcceptLanguage("en-US,en;q=0.9")
        
        self.web = QWebEngineView()
        self.popups = []
        self.web.setPage(BrowserPage(self.web_profile, self.web, self._create_popup_window, self.web))
        self.web.setUrl(QUrl("https://example.com"))
        self.web.setMinimumWidth(650)

        # Allow JS to open windows (needed for OAuth/sign-in popups).
        self.web.settings().setAttribute(
            QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, True
        )
        self.web.settings().setAttribute(
            QWebEngineSettings.WebAttribute.JavascriptCanAccessClipboard, True
        )
        self.web.settings().setAttribute(
            QWebEngineSettings.WebAttribute.LocalStorageEnabled, True
        )

        # ---- Favorites (left bar) ----
        self.fav_list = QListWidget()
        self.fav_list.setMaximumWidth(240)
        self.fav_list.itemDoubleClicked.connect(self.on_fav_open)

        # ---- Right panel ----
        self.prompt = QTextEdit()
        self.prompt.setPlaceholderText("Enter analysis prompt…")
        self.prompt.setText(
            "Describe what you see. If it’s a table, summarize key rows/columns. "
            "If it’s a chart, explain the trend. If action is needed, list steps."
        )

        self.status = QLabel("Ready.")
        self.status.setWordWrap(True)

        self.output = QTextEdit()
        self.output.setReadOnly(True)
        self.output.setPlaceholderText("Gemini response will appear here…")
        self.output.setMinimumHeight(220)

        side = QVBoxLayout()
        side.addWidget(QLabel("Analysis prompt:"))
        side.addWidget(self.prompt, 1)
        side.addWidget(QLabel("Status:"))
        side.addWidget(self.status)
        side.addWidget(QLabel("Output:"))
        side.addWidget(self.output, 2)

        side_widget = QWidget()
        side_widget.setLayout(side)

        # ---- Splitter (resizable divider) ----
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self.web)
        splitter.addWidget(side_widget)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)

        # ---- Final layout ----
        wrapper = QVBoxLayout()
        wrapper.addLayout(top)
        main_row = QHBoxLayout()
        main_row.addWidget(self.fav_list)
        main_row.addWidget(splitter, 1)
        wrapper.addLayout(main_row)

        container = QWidget()
        container.setLayout(wrapper)
        self.setCentralWidget(container)

        # ---- Signals ----
        self.go_btn.clicked.connect(self.on_go)
        self.url_bar.returnPressed.connect(self.on_go)

        self.analyze_text_btn.clicked.connect(self.on_analyze_text)
        self.analyze_img_btn.clicked.connect(self.on_analyze_image)
        self.analyze_auto_btn.clicked.connect(self.on_analyze_auto)

        self.clear_cookies_btn.clicked.connect(self.on_clear_cookies)
        self.add_fav_btn.clicked.connect(self.on_add_favorite)

        self.web.urlChanged.connect(lambda u: self.url_bar.setText(u.toString()))

        self.favorites = []
        self.load_favorites()

    def closeEvent(self, event):
        try:
            # Ensure the page is detached so the profile can be released cleanly.
            page = self.web.page()
            self.web.setPage(None)
            if page is not None:
                page.deleteLater()
            for w in self.popups:
                w.close()
                w.deleteLater()
            self.web_profile.deleteLater()
        finally:
            super().closeEvent(event)

    # ----------------------------
    # Favorites
    # ----------------------------

    def load_favorites(self):
        self.favorites = []
        if os.path.exists(self.fav_path):
            try:
                with open(self.fav_path, "r", encoding="utf-8") as f:
                    self.favorites = json.load(f) or []
            except Exception:
                self.favorites = []
        self.render_favorites()

    def save_favorites(self):
        try:
            with open(self.fav_path, "w", encoding="utf-8") as f:
                json.dump(self.favorites, f, indent=2)
        except Exception:
            pass

    def render_favorites(self):
        self.fav_list.clear()
        for fav in self.favorites:
            self._add_fav_item(fav.get("title", fav.get("url", "")), fav.get("url", ""))

    def _add_fav_item(self, title: str, url: str):
        item = QListWidgetItem()
        item.setData(Qt.ItemDataRole.UserRole, url)

        row = QWidget()
        row_layout = QHBoxLayout()
        row_layout.setContentsMargins(6, 2, 6, 2)
        title_lbl = QLabel(title or url)
        title_lbl.setToolTip(url)
        remove_btn = QPushButton("X")
        remove_btn.setFixedWidth(28)
        remove_btn.clicked.connect(lambda _=None, i=item: self.on_remove_favorite(i))
        row_layout.addWidget(title_lbl, 1)
        row_layout.addWidget(remove_btn)
        row.setLayout(row_layout)

        self.fav_list.addItem(item)
        self.fav_list.setItemWidget(item, row)

    def on_add_favorite(self):
        url = self.web.url().toString().strip()
        if not url:
            return
        title = self.web.title().strip() if self.web.title() else url
        if any(f.get("url") == url for f in self.favorites):
            return
        self.favorites.append({"title": title, "url": url})
        self.save_favorites()
        self._add_fav_item(title, url)

    def on_remove_favorite(self, item: QListWidgetItem):
        url = item.data(Qt.ItemDataRole.UserRole)
        self.favorites = [f for f in self.favorites if f.get("url") != url]
        self.save_favorites()
        self.render_favorites()

    def on_fav_open(self, item: QListWidgetItem):
        url = item.data(Qt.ItemDataRole.UserRole) or ""
        if url:
            self.web.setUrl(QUrl(url))

    def _create_popup_window(self) -> QWebEngineView:
        win = QMainWindow(self)
        win.setWindowTitle("Popup")
        view = QWebEngineView(win)
        view.settings().setAttribute(
            QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, True
        )
        view.settings().setAttribute(
            QWebEngineSettings.WebAttribute.JavascriptCanAccessClipboard, True
        )
        view.settings().setAttribute(
            QWebEngineSettings.WebAttribute.LocalStorageEnabled, True
        )
        win.setCentralWidget(view)
        win.resize(900, 700)
        win.show()
        self.popups.append(win)
        return view

    # ----------------------------
    # Browser actions
    # ----------------------------

    def on_go(self):
        url_text = normalize_url(self.url_bar.text())
        if not url_text:
            return
        self.web.setUrl(QUrl(url_text))

    def on_clear_cookies(self):
        try:
            store = self.web_profile.cookieStore()
            store.deleteAllCookies()
            self.web_profile.clearHttpCache()
            self.output.setPlainText("Cookies and cache cleared.")
            self.status.setText("Cleared cookies/cache.")
        except Exception as e:
            self.output.setPlainText(f"Error clearing cookies: {e}")
            self.status.setText("Error while clearing cookies/cache.")

    # ----------------------------
    # Extract / Capture
    # ----------------------------

    def extract_page_text(self, callback):
        js = "document.body ? document.body.innerText : ''"
        self.web.page().runJavaScript(js, callback)

    def capture_viewport_png(self) -> bytes:
        pixmap = self.web.grab()
        if pixmap.isNull():
            return b""
        return qpixmap_to_png_bytes(pixmap)

    # ----------------------------
    # Gemini invocation (threaded)
    # ----------------------------

    def run_gemini_text(self, page_text: str):
        prompt = self.prompt.toPlainText().strip() or "Describe what you see."
        page_url = self.web.url().toString()

        worker = GeminiWorker(
            client=self.client,
            model=self.model_name,
            prompt=prompt,
            mode="text",
            page_url=page_url,
            page_text=page_text,
        )
        worker.signals.status.connect(self.status.setText)
        worker.signals.finished.connect(self.on_worker_success)
        worker.signals.error.connect(self.on_worker_error)

        self.status.setText("Sending text to Gemini…")
        self.threadpool.start(worker)

    def run_gemini_image(self, png_bytes: bytes):
        prompt = self.prompt.toPlainText().strip() or "Describe what you see."
        page_url = self.web.url().toString()

        worker = GeminiWorker(
            client=self.client,
            model=self.model_name,
            prompt=prompt,
            mode="image",
            page_url=page_url,
            image_png=png_bytes,
        )
        worker.signals.status.connect(self.status.setText)
        worker.signals.finished.connect(self.on_worker_success)
        worker.signals.error.connect(self.on_worker_error)

        self.status.setText("Sending image to Gemini…")
        self.threadpool.start(worker)

    def on_worker_success(self, result: str):
        self.output.setPlainText(result)
        self.status.setText("Done.")

    def on_worker_error(self, err: str):
        self.output.setPlainText(f"Error: {err}")
        self.status.setText("Error.")

    # ----------------------------
    # Buttons: Analyze Text / Image / Auto
    # ----------------------------

    def on_analyze_text(self):
        self.output.setPlainText("")
        self.status.setText("Extracting page text…")

        def _cb(text):
            text = (text or "").strip()
            if len(text) < 50:
                self.output.setPlainText(
                    "No/very little text found on the page.\n"
                    "Try 'Analyze Image' for charts/UI-heavy pages."
                )
                self.status.setText("No usable text found.")
                return
            self.run_gemini_text(text)

        self.extract_page_text(_cb)

    def on_analyze_image(self):
        self.output.setPlainText("")
        self.status.setText("Capturing screenshot…")
        png_bytes = self.capture_viewport_png()
        if not png_bytes:
            self.output.setPlainText("Failed to capture screenshot.")
            self.status.setText("Capture failed.")
            return
        self.run_gemini_image(png_bytes)

    def on_analyze_auto(self):
        """
        Auto:
        1) Extract DOM text first.
        2) If too short (<300 chars), fallback to image.
        """
        self.output.setPlainText("")
        self.status.setText("Auto: extracting page text…")

        def _cb(text):
            text = (text or "").strip()
            if len(text) < 300:
                self.status.setText("Auto: text too short → capturing image…")
                png_bytes = self.capture_viewport_png()
                if not png_bytes:
                    self.output.setPlainText("Auto fallback failed: could not capture screenshot.")
                    self.status.setText("Auto failed.")
                    return
                self.run_gemini_image(png_bytes)
                return

            # Send text (cheaper)
            self.run_gemini_text(text)

        self.extract_page_text(_cb)


def main():
    app = QApplication(sys.argv)
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
