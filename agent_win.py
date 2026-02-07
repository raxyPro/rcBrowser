#building browsesr step by step
import sys
import os
import json

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QLineEdit, QVBoxLayout, QWidget,
    QHBoxLayout, QListWidget, QListWidgetItem, QLabel, QPushButton, QSplitter
)
from PyQt6.QtCore import QUrl, Qt, QObject, pyqtSignal, QRunnable, QThreadPool
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWebEngineCore import QWebEngineProfile, QWebEnginePage, QWebEngineSettings

import module_linked

try:
    from google import genai
except Exception:
    genai = None


class WorkerSignals(QObject):
    finished = pyqtSignal(str)
    error = pyqtSignal(str)


class GeminiWorker(QRunnable):
    def __init__(self, client, model: str, prompt: str):
        super().__init__()
        self.client = client
        self.model = model
        self.prompt = prompt
        self.signals = WorkerSignals()

    def run(self):
        try:
            resp = self.client.models.generate_content(model=self.model, contents=[self.prompt])
            out = resp.text or ""
            self.signals.finished.emit(out)
        except Exception as e:
            self.signals.error.emit(str(e))


class SimpleBrowser(QMainWindow):
    def __init__(self):
        super().__init__()

        self.setWindowTitle("My Persistent Browser")
        self.setGeometry(100, 100, 1200, 800)

        # ---------- Persistent Profile ----------
        profile_path = os.path.join(os.getcwd(), "browser_profile")
        os.makedirs(profile_path, exist_ok=True)
        self.fav_path = os.path.join(profile_path, "favorites.json")
        print(f"[rcBrowser] profile_path: {profile_path}")

        self.profile = QWebEngineProfile("LinkedInProfile", self)
        self.profile.setPersistentStoragePath(profile_path)
        self.profile.setCachePath(profile_path)
        self.profile.setPersistentCookiesPolicy(
            QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies
        )
        self.profile.setHttpUserAgent(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/122.0.0.0 Safari/537.36"
        )
        self.profile.setHttpAcceptLanguage("en-US,en;q=0.9")
        self.config = self.load_config()
        self.threadpool = QThreadPool.globalInstance()
        self.gemini_client = None
        self.gemini_model = "gemini-2.5-flash"
        api_key = os.getenv("GEMINI_API_KEY")
        if api_key and genai is not None:
            try:
                self.gemini_client = genai.Client(api_key=api_key)
            except Exception:
                self.gemini_client = None

        # ---------- Web View ----------
        self.browser = QWebEngineView()
        page = QWebEnginePage(self.profile, self.browser)
        self.browser.setPage(page)
        self.browser.settings().setAttribute(
            QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, True
        )
        self.browser.settings().setAttribute(
            QWebEngineSettings.WebAttribute.JavascriptCanAccessClipboard, True
        )
        self.browser.settings().setAttribute(
            QWebEngineSettings.WebAttribute.LocalStorageEnabled, True
        )

        # ---------- Address Bar / Actions ----------
        self.url_bar = QLineEdit()
        self.url_bar.setPlaceholderText("Enter URL and press Enter")
        self.url_bar.returnPressed.connect(self.load_url)
        self.add_fav_btn = QPushButton("Add Favorite")
        self.add_fav_btn.clicked.connect(self.add_favorite)

        top_bar = QHBoxLayout()
        top_bar.addWidget(self.url_bar, 1)
        top_bar.addWidget(self.add_fav_btn)

        # ---------- Favorites (Left Bar) ----------
        self.fav_list = QListWidget()
        self.fav_list.setMaximumWidth(240)
        self.fav_list.itemDoubleClicked.connect(self.open_favorite)
        self.favorites = []
        self.load_favorites()

        # ---------- Layout ----------
        self.automation_panel = QWidget()
        self.automation_panel.setLayout(QVBoxLayout())

        browser_split = QSplitter()
        browser_split.setOrientation(Qt.Orientation.Horizontal)
        browser_split.addWidget(self.browser)
        browser_split.addWidget(self.automation_panel)
        browser_split.setStretchFactor(0, 3)
        browser_split.setStretchFactor(1, 2)
        browser_split.setSizes([850, 350])

        right_layout = QVBoxLayout()
        right_layout.addLayout(top_bar)
        right_layout.addWidget(browser_split)

        right_container = QWidget()
        right_container.setLayout(right_layout)

        main_layout = QHBoxLayout()
        main_layout.addWidget(self.fav_list)
        main_layout.addWidget(right_container, 1)

        container = QWidget()
        container.setLayout(main_layout)
        self.setCentralWidget(container)

        self.state_path = os.path.join(profile_path, "window_state.json")
        self.load_window_state()

        # Load default page
        self.browser.setUrl(QUrl("https://www.linkedin.com"))
        self.browser.urlChanged.connect(self.on_url_changed)

    # ---------- Favorites ----------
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
        item.setData(0x0100, url)  # Qt.UserRole

        row = QWidget()
        row_layout = QHBoxLayout()
        row_layout.setContentsMargins(6, 2, 6, 2)
        title_lbl = QLabel(title or url)
        title_lbl.setToolTip(url)
        remove_btn = QPushButton("X")
        remove_btn.setFixedWidth(28)
        remove_btn.clicked.connect(lambda _=None, i=item: self.remove_favorite(i))
        row_layout.addWidget(title_lbl, 1)
        row_layout.addWidget(remove_btn)
        row.setLayout(row_layout)

        self.fav_list.addItem(item)
        self.fav_list.setItemWidget(item, row)

    def add_favorite(self):
        url = self.browser.url().toString().strip()
        if not url:
            return
        title = self.browser.title().strip() if self.browser.title() else url
        if any(f.get("url") == url for f in self.favorites):
            return
        self.favorites.append({"title": title, "url": url})
        self.save_favorites()
        self._add_fav_item(title, url)

    def remove_favorite(self, item: QListWidgetItem):
        url = item.data(0x0100)
        self.favorites = [f for f in self.favorites if f.get("url") != url]
        self.save_favorites()
        self.render_favorites()

    def open_favorite(self, item: QListWidgetItem):
        url = item.data(0x0100) or ""
        if url:
            self.browser.setUrl(QUrl(url))

    def load_url(self):
        url_text = self.url_bar.text().strip()

        if not url_text.startswith("http"):
            url_text = "https://" + url_text

        self.browser.setUrl(QUrl(url_text))

    # ---------- Config / Automation ----------
    def load_config(self):
        config_path = os.path.join(os.getcwd(), "browser.config")
        alt_config_path = os.path.join(os.getcwd(), "browser_config")
        if not os.path.exists(config_path) and os.path.exists(alt_config_path):
            config_path = alt_config_path
        if not os.path.exists(config_path):
            return {}
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                return json.load(f) or {}
        except Exception:
            return {}

    def is_linkedin_enabled(self):
        linkedin = self.config.get("linkedin", {})
        return bool(linkedin.get("enabled"))

    def clear_automation_panel(self):
        layout = self.automation_panel.layout()
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def on_url_changed(self, url: QUrl):
        host = url.host().lower()
        if host.endswith("linkedin.com") and self.is_linkedin_enabled():
            module_linked.setup_linkedin_panel(self, self.browser, self.automation_panel, self.generate_comment)
        else:
            self.clear_automation_panel()

    def generate_comment(self, feed_text: str, callback):
        if self.gemini_client is None:
            callback("", "GEMINI_API_KEY not set or google-genai not installed.")
            return
        prompt = (
            "Write a short, friendly LinkedIn comment in simple English. "
            "Use 1-2 relevant emojis. Keep it under 30 words. "
            "Do not use hashtags. Base it on this post:\n\n"
            f"{feed_text}"
        )
        worker = GeminiWorker(self.gemini_client, self.gemini_model, prompt)
        worker.signals.finished.connect(lambda text: callback(text, ""))
        worker.signals.error.connect(lambda err: callback("", err))
        self.threadpool.start(worker)

    # ---------- Window State ----------
    def load_window_state(self):
        if not os.path.exists(self.state_path):
            return
        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                data = json.load(f) or {}
            x = int(data.get("x", 100))
            y = int(data.get("y", 100))
            w = int(data.get("w", 1200))
            h = int(data.get("h", 800))
            self.setGeometry(x, y, w, h)
        except Exception:
            pass

    def save_window_state(self):
        try:
            g = self.geometry()
            data = {"x": g.x(), "y": g.y(), "w": g.width(), "h": g.height()}
            with open(self.state_path, "w", encoding="utf-8") as f:
                json.dump(data, f)
        except Exception:
            pass

    def resizeEvent(self, event):
        self.save_window_state()
        super().resizeEvent(event)

    def moveEvent(self, event):
        self.save_window_state()
        super().moveEvent(event)

    def closeEvent(self, event):
        self.save_window_state()
        super().closeEvent(event)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = SimpleBrowser()
    window.show()
    sys.exit(app.exec())
