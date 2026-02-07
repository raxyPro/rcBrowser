import os
import sys
import json
from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional, Callable

from PyQt6.QtCore import QUrl, Qt, QTimer
from PyQt6.QtGui import QAction, QKeySequence
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLineEdit, QPushButton, QLabel, QTextEdit, QTabWidget, QToolBar,
    QMessageBox, QDockWidget, QListWidget, QListWidgetItem, QSplitter,
    QFileDialog, QInputDialog
)

from PyQt6.QtWebEngineCore import QWebEngineProfile, QWebEnginePage
from PyQt6.QtWebEngineWidgets import QWebEngineView

from automation_hooks import load_hooks, HookAction


# -----------------------------
# Persistent paths
# -----------------------------

def get_profile_root() -> str:
    base_dir = os.getenv("LOCALAPPDATA", os.path.expanduser(r"~\\AppData\\Local"))
    root = os.path.join(base_dir, "rcBrowser")
    os.makedirs(root, exist_ok=True)
    os.makedirs(os.path.join(root, "storage"), exist_ok=True)
    os.makedirs(os.path.join(root, "cache"), exist_ok=True)
    os.makedirs(os.path.join(root, "data"), exist_ok=True)
    return root


ROOT = get_profile_root()
BOOKMARKS_FILE = os.path.join(ROOT, "data", "bookmarks.json")
HISTORY_FILE = os.path.join(ROOT, "data", "history.json")


# -----------------------------
# Storage helpers
# -----------------------------

def _read_json_list(path: str) -> List[dict]:
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict)]
    except Exception:
        return []
    return []


def _write_json_list(path: str, items: List[dict]):
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def load_bookmarks() -> List[dict]:
    return _read_json_list(BOOKMARKS_FILE)


def save_bookmarks(items: List[dict]):
    _write_json_list(BOOKMARKS_FILE, items)


def load_history() -> List[dict]:
    return _read_json_list(HISTORY_FILE)


def append_history(title: str, url: str):
    items = load_history()
    items.append({
        "title": title or "(untitled)",
        "url": url,
        "ts": datetime.now().isoformat(timespec="seconds")
    })
    _write_json_list(HISTORY_FILE, items[-500:])


# -----------------------------
# Hooks
# -----------------------------

def build_hook_actions(window: "MainWindow") -> List[QAction]:
    actions: List[QAction] = []
    url = window.current_view().url().toString().lower()
    for hook in window.hooks:
        if not hook.matches_url(url):
            continue
        for ha in hook.create_actions(window):
            act = QAction(ha.label, window)
            act.triggered.connect(ha.callback)
            actions.append(act)
    return actions


# -----------------------------
# Main App
# -----------------------------

class BrowserTab(QWebEngineView):
    def __init__(self, profile: QWebEngineProfile, parent=None):
        super().__init__(parent)
        self.setPage(QWebEnginePage(profile, self))


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("rcBrowser")
        self.resize(1400, 860)

        # --- Shared persistent profile
        self.profile = QWebEngineProfile("rcProfile", self)
        self.profile.setPersistentStoragePath(os.path.join(ROOT, "storage"))
        self.profile.setCachePath(os.path.join(ROOT, "cache"))
        self.profile.downloadRequested.connect(self.on_download_requested)

        # --- Hooks
        self.hooks = load_hooks()

        # --- Tabs
        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.tabs.currentChanged.connect(self.on_tab_changed)

        central = QWidget()
        c_l = QVBoxLayout()
        c_l.addWidget(self.tabs)
        central.setLayout(c_l)
        self.setCentralWidget(central)

        # --- Status
        self.status_msg = QLabel("Ready.")
        self.status_bar = self.statusBar()
        self.status_bar.addWidget(self.status_msg)

        # --- Toolbars
        self.navbar = QToolBar("Navigation")
        self.addToolBar(self.navbar)

        self.address = QLineEdit()
        self.address.setPlaceholderText("Enter URL or search")
        self.address.returnPressed.connect(self.go_address)

        back_act = QAction("Back", self)
        back_act.triggered.connect(lambda: self.current_view().back())
        forward_act = QAction("Forward", self)
        forward_act.triggered.connect(lambda: self.current_view().forward())
        reload_act = QAction("Reload", self)
        reload_act.triggered.connect(lambda: self.current_view().reload())
        home_act = QAction("Home", self)
        home_act.triggered.connect(lambda: self.navigate("https://www.google.com"))
        newtab_act = QAction("New Tab", self)
        newtab_act.setShortcut(QKeySequence.StandardKey.AddTab)
        newtab_act.triggered.connect(lambda: self.add_tab("https://www.google.com", switch=True))

        self.navbar.addAction(back_act)
        self.navbar.addAction(forward_act)
        self.navbar.addAction(reload_act)
        self.navbar.addAction(home_act)
        self.navbar.addAction(newtab_act)
        self.navbar.addWidget(QLabel("  "))
        self.navbar.addWidget(self.address)

        # --- Bookmarks bar
        self.bookbar = QToolBar("Bookmarks")
        self.addToolBar(self.bookbar)
        self.bookmarks = load_bookmarks()
        self.render_bookmarks_bar()

        # --- Find bar (hidden by default)
        self.find_bar = QWidget()
        fb_l = QHBoxLayout()
        fb_l.setContentsMargins(4, 2, 4, 2)
        self.find_input = QLineEdit()
        self.find_input.setPlaceholderText("Find in page")
        self.find_input.returnPressed.connect(self.find_next)
        btn_next = QPushButton("Next")
        btn_prev = QPushButton("Prev")
        btn_close = QPushButton("Close")
        btn_next.clicked.connect(self.find_next)
        btn_prev.clicked.connect(self.find_prev)
        btn_close.clicked.connect(self.hide_find)
        fb_l.addWidget(self.find_input, 1)
        fb_l.addWidget(btn_prev)
        fb_l.addWidget(btn_next)
        fb_l.addWidget(btn_close)
        self.find_bar.setLayout(fb_l)
        self.find_bar.setVisible(False)
        c_l.addWidget(self.find_bar)

        # --- Menus
        self._build_menus()

        # --- initial tab
        self.add_tab("https://www.google.com", switch=True)

    # ---------------------
    # Tabs / Views
    # ---------------------

    def add_tab(self, url: str, switch: bool = True):
        view = BrowserTab(self.profile, self)
        view.setUrl(QUrl(url))

        i = self.tabs.addTab(view, "New Tab")
        view.urlChanged.connect(lambda u, v=view: self.on_url_changed(u, v))
        view.loadFinished.connect(lambda ok, v=view: self.on_load_finished(ok, v))
        view.titleChanged.connect(lambda t, v=view: self.on_title_changed(t, v))

        if switch:
            self.tabs.setCurrentIndex(i)

    def duplicate_tab(self):
        v = self.current_view()
        self.add_tab(v.url().toString(), switch=True)

    def close_tab(self, index: int):
        if self.tabs.count() <= 1:
            return
        w = self.tabs.widget(index)
        self.tabs.removeTab(index)
        if w:
            w.deleteLater()

    def current_view(self) -> QWebEngineView:
        w = self.tabs.currentWidget()
        assert isinstance(w, QWebEngineView)
        return w

    def on_tab_changed(self, _i: int):
        v = self.current_view()
        self.address.setText(v.url().toString())
        self.rebuild_hook_menu()

    def on_title_changed(self, title: str, view: QWebEngineView):
        idx = self.tabs.indexOf(view)
        if idx >= 0:
            self.tabs.setTabText(idx, (title or "Tab")[:22])
            append_history(title, view.url().toString())

    def on_url_changed(self, url: QUrl, view: QWebEngineView):
        if view == self.current_view():
            self.address.setText(url.toString())

    def on_load_finished(self, ok: bool, view: QWebEngineView):
        if view == self.current_view():
            self.status_msg.setText("Loaded." if ok else "Load failed.")
            self.rebuild_hook_menu()

    # ---------------------
    # Navigation
    # ---------------------

    def go_address(self):
        text = self.address.text().strip()
        if not text:
            return
        if text.startswith("http://") or text.startswith("https://"):
            url = text
        elif "." in text and " " not in text:
            url = "https://" + text
        else:
            query = QUrl.toPercentEncoding(text).data().decode("ascii")
            url = "https://www.google.com/search?q=" + query
        self.navigate(url)

    def navigate(self, url: str):
        self.current_view().setUrl(QUrl(url))

    # ---------------------
    # Bookmarks
    # ---------------------

    def render_bookmarks_bar(self):
        self.bookbar.clear()
        for bm in self.bookmarks:
            title = bm.get("title", "Bookmark")[:16]
            url = bm.get("url", "")
            act = QAction(title, self)
            act.triggered.connect(lambda _=False, u=url: self.add_tab(u, switch=True))
            self.bookbar.addAction(act)

        self.bookbar.addSeparator()
        add_act = QAction("Add Bookmark", self)
        add_act.triggered.connect(self.add_bookmark)
        manage_act = QAction("Manage Bookmarks", self)
        manage_act.triggered.connect(self.manage_bookmarks_dialog)
        self.bookbar.addAction(add_act)
        self.bookbar.addAction(manage_act)

    def add_bookmark(self):
        url = self.current_view().url().toString()
        title = self.tabs.tabText(self.tabs.currentIndex())
        if not url:
            return
        self.bookmarks.append({"title": title or "Bookmark", "url": url})
        save_bookmarks(self.bookmarks)
        self.render_bookmarks_bar()
        self.status_msg.setText("Added bookmark.")

    def manage_bookmarks_dialog(self):
        if not self.bookmarks:
            QMessageBox.information(self, "Bookmarks", "No bookmarks yet.")
            return
        items = [f"{i+1}. {b.get('title','Bookmark')} | {b.get('url','')}" for i, b in enumerate(self.bookmarks)]
        choice, ok = QInputDialog.getInt(self, "Remove Bookmark", "Enter bookmark number to remove (0 cancel):", 0, 0, len(items), 1)
        if not ok or choice == 0:
            return
        idx = choice - 1
        if 0 <= idx < len(self.bookmarks):
            self.bookmarks.pop(idx)
            save_bookmarks(self.bookmarks)
            self.render_bookmarks_bar()
            self.status_msg.setText("Bookmark removed.")

    # ---------------------
    # History
    # ---------------------

    def show_history(self):
        items = load_history()
        if not items:
            QMessageBox.information(self, "History", "No history yet.")
            return
        dlg = QMessageBox(self)
        dlg.setWindowTitle("History")
        dlg.setText("History is stored in:\n" + HISTORY_FILE)
        dlg.setIcon(QMessageBox.Icon.Information)
        dlg.exec()

        # open picker
        labels = [f"{i+1}. {x.get('title','(untitled)')} | {x.get('url','')}" for i, x in enumerate(items[-200:])]
        choice, ok = QInputDialog.getInt(self, "Open History Item", "Enter history number to open (0 cancel):", 0, 0, len(labels), 1)
        if not ok or choice == 0:
            return
        idx = choice - 1
        if 0 <= idx < len(labels):
            url = items[-200:][idx].get("url", "")
            if url:
                self.add_tab(url, switch=True)

    def clear_history(self):
        _write_json_list(HISTORY_FILE, [])
        self.status_msg.setText("History cleared.")

    # ---------------------
    # Find in page
    # ---------------------

    def show_find(self):
        self.find_bar.setVisible(True)
        self.find_input.setFocus()
        self.find_input.selectAll()

    def hide_find(self):
        self.find_bar.setVisible(False)
        self.current_view().findText("")

    def find_next(self):
        text = self.find_input.text()
        if text:
            self.current_view().findText(text)

    def find_prev(self):
        text = self.find_input.text()
        if text:
            self.current_view().findText(text, QWebEnginePage.FindFlag.FindBackward)

    # ---------------------
    # Zoom
    # ---------------------

    def zoom_in(self):
        v = self.current_view()
        v.setZoomFactor(min(3.0, v.zoomFactor() + 0.1))

    def zoom_out(self):
        v = self.current_view()
        v.setZoomFactor(max(0.25, v.zoomFactor() - 0.1))

    def zoom_reset(self):
        self.current_view().setZoomFactor(1.0)

    # ---------------------
    # Downloads
    # ---------------------

    def on_download_requested(self, download):
        default_path = download.path()
        path, _ = QFileDialog.getSaveFileName(self, "Save File", default_path)
        if not path:
            download.cancel()
            return
        download.setPath(path)
        download.accept()
        self.status_msg.setText(f"Downloading: {os.path.basename(path)}")

    # ---------------------
    # Automation hooks
    # ---------------------

    def rebuild_hook_menu(self):
        self.hook_menu.clear()
        actions = build_hook_actions(self)
        if not actions:
            placeholder = QAction("No hooks available", self)
            placeholder.setEnabled(False)
            self.hook_menu.addAction(placeholder)
            return
        for act in actions:
            self.hook_menu.addAction(act)

    def reload_hooks(self):
        self.hooks = load_hooks()
        self.rebuild_hook_menu()
        self.status_msg.setText("Hooks reloaded.")

    # ---------------------
    # Menus
    # ---------------------

    def _build_menus(self):
        menubar = self.menuBar()

        file_menu = menubar.addMenu("File")
        new_tab = QAction("New Tab", self)
        new_tab.setShortcut(QKeySequence.StandardKey.AddTab)
        new_tab.triggered.connect(lambda: self.add_tab("https://www.google.com", switch=True))
        dup_tab = QAction("Duplicate Tab", self)
        dup_tab.setShortcut(QKeySequence("Ctrl+Shift+D"))
        dup_tab.triggered.connect(self.duplicate_tab)
        close_tab = QAction("Close Tab", self)
        close_tab.setShortcut(QKeySequence.StandardKey.Close)
        close_tab.triggered.connect(lambda: self.close_tab(self.tabs.currentIndex()))
        exit_act = QAction("Exit", self)
        exit_act.setShortcut(QKeySequence.StandardKey.Quit)
        exit_act.triggered.connect(self.close)
        file_menu.addAction(new_tab)
        file_menu.addAction(dup_tab)
        file_menu.addAction(close_tab)
        file_menu.addSeparator()
        file_menu.addAction(exit_act)

        edit_menu = menubar.addMenu("Edit")
        find_act = QAction("Find in Page", self)
        find_act.setShortcut(QKeySequence.StandardKey.Find)
        find_act.triggered.connect(self.show_find)
        edit_menu.addAction(find_act)

        view_menu = menubar.addMenu("View")
        zoom_in = QAction("Zoom In", self)
        zoom_in.setShortcut(QKeySequence.StandardKey.ZoomIn)
        zoom_in.triggered.connect(self.zoom_in)
        zoom_out = QAction("Zoom Out", self)
        zoom_out.setShortcut(QKeySequence.StandardKey.ZoomOut)
        zoom_out.triggered.connect(self.zoom_out)
        zoom_reset = QAction("Reset Zoom", self)
        zoom_reset.setShortcut(QKeySequence("Ctrl+0"))
        zoom_reset.triggered.connect(self.zoom_reset)
        view_menu.addAction(zoom_in)
        view_menu.addAction(zoom_out)
        view_menu.addAction(zoom_reset)

        history_menu = menubar.addMenu("History")
        hist_show = QAction("Show History", self)
        hist_show.triggered.connect(self.show_history)
        hist_clear = QAction("Clear History", self)
        hist_clear.triggered.connect(self.clear_history)
        history_menu.addAction(hist_show)
        history_menu.addAction(hist_clear)

        bookmarks_menu = menubar.addMenu("Bookmarks")
        bm_add = QAction("Add Bookmark", self)
        bm_add.setShortcut(QKeySequence("Ctrl+D"))
        bm_add.triggered.connect(self.add_bookmark)
        bm_manage = QAction("Manage Bookmarks", self)
        bm_manage.triggered.connect(self.manage_bookmarks_dialog)
        bookmarks_menu.addAction(bm_add)
        bookmarks_menu.addAction(bm_manage)

        self.hook_menu = menubar.addMenu("Automation")
        reload_hooks = QAction("Reload Hooks", self)
        reload_hooks.triggered.connect(self.reload_hooks)
        self.hook_menu.addAction(reload_hooks)
        self.hook_menu.addSeparator()

        help_menu = menubar.addMenu("Help")
        about_act = QAction("About", self)
        about_act.triggered.connect(lambda: QMessageBox.information(self, "About", "rcBrowser - simple Chrome-like PyQt browser"))
        help_menu.addAction(about_act)

        self.rebuild_hook_menu()


def main():
    app = QApplication(sys.argv)
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
