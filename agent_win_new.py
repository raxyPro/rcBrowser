import os
import sys
import json
import hashlib
from dataclasses import dataclass
from typing import List, Optional, Dict, Any

from PyQt6.QtCore import (
    QUrl, Qt, QObject, pyqtSignal, QRunnable, QThreadPool, QTimer
)
from PyQt6.QtGui import QAction, QKeySequence
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLineEdit, QPushButton, QLabel, QTextEdit, QTabWidget, QToolBar,
    QMessageBox, QDockWidget, QListWidget, QListWidgetItem, QSplitter,
    QInputDialog
)

from PyQt6.QtWebEngineCore import QWebEngineProfile, QWebEnginePage
from PyQt6.QtWebEngineWidgets import QWebEngineView

from google import genai


# -----------------------------
# Persistent paths (keep your LinkedIn login)
# -----------------------------

def get_profile_root() -> str:
    base_dir = os.getenv("LOCALAPPDATA", os.path.expanduser(r"~\AppData\Local"))
    root = os.path.join(base_dir, "rcBrowser")  # SAME root you used earlier
    os.makedirs(root, exist_ok=True)
    os.makedirs(os.path.join(root, "storage"), exist_ok=True)
    os.makedirs(os.path.join(root, "cache"), exist_ok=True)
    return root


FAV_FILE = os.path.join(get_profile_root(), "favorites.json")


# -----------------------------
# LinkedIn Parser (separate class)
# -----------------------------

@dataclass
class LinkedInPost:
    key: str
    author: str
    url: str
    text: str


class LinkedInParser:
    """
    Best-effort LinkedIn feed parser:
    - scrolls and extracts post text via injected JS
    - returns list of LinkedInPost
    """

    def __init__(self, view: QWebEngineView):
        self.view = view

    def is_linkedin(self) -> bool:
        u = self.view.url().toString().lower()
        return "linkedin.com" in u

    def is_feed_like(self) -> bool:
        u = self.view.url().toString().lower()
        return any(x in u for x in [
            "linkedin.com/feed",
            "linkedin.com/search/results/content",
            "linkedin.com/company",
            "linkedin.com/in/"
        ])

    def collect_posts(self, target_count: int, done_cb, max_scrolls: int = 12, delay_ms: int = 900):
        state = {"scrolls": 0, "posts": [], "seen": set()}

        def step():
            self._extract_posts_js(lambda posts: self._on_extract(posts, state, target_count, done_cb, max_scrolls, delay_ms))

        step()

    def get_current_post_near_top(self, done_cb):
        """
        Attempts to grab the post currently near top of viewport (first visible post container).
        """
        js = r"""
        (function(){
          function txt(el){ return (el && el.innerText) ? el.innerText.trim() : ""; }
          function attr(el, a){ return (el && el.getAttribute) ? el.getAttribute(a) : ""; }

          const candidates = [
            ...document.querySelectorAll("div.feed-shared-update-v2"),
            ...document.querySelectorAll("div.occludable-update"),
            ...document.querySelectorAll("div[data-urn]")
          ];

          // find first candidate whose top is within viewport
          let chosen = null;
          for (const c of candidates) {
            const r = c.getBoundingClientRect();
            if (r.top >= 0 && r.top <= (window.innerHeight * 0.55)) { chosen = c; break; }
          }
          if (!chosen && candidates.length) chosen = candidates[0];
          if (!chosen) return null;

          let body =
            chosen.querySelector("div.update-components-text") ||
            chosen.querySelector("span.break-words") ||
            chosen.querySelector("div.feed-shared-update-v2__description-wrapper") ||
            chosen.querySelector("div.update-components-text-view") ||
            chosen;

          const text = txt(body);
          if (!text || text.length < 40) return null;

          const urn = attr(chosen, "data-urn") || attr(chosen, "data-id") || "";
          const linkEl = chosen.querySelector('a[href*="/feed/update/"]') || chosen.querySelector('a[href*="/posts/"]');
          const url = linkEl ? (new URL(linkEl.getAttribute("href"), location.origin)).toString() : "";

          const authorEl =
            chosen.querySelector("span.update-components-actor__name") ||
            chosen.querySelector("span.feed-shared-actor__name") ||
            chosen.querySelector("a.app-aware-link span[aria-hidden='true']");
          const author = txt(authorEl);

          const key = (urn || url || (author + "|" + text.slice(0,120))).replace(/\s+/g," ").trim();
          return { key, author, url, text };
        })();
        """
        self.view.page().runJavaScript(js, done_cb)

    # ---- internal ----

    def _on_extract(self, new_posts, state, target_count, done_cb, max_scrolls, delay_ms):
        for p in (new_posts or []):
            key = p.get("key") if isinstance(p, dict) else None
            if not key or key in state["seen"]:
                continue
            text = (p.get("text") or "").strip()
            if len(text) < 40:
                continue
            state["seen"].add(key)
            state["posts"].append(p)

        if len(state["posts"]) >= target_count:
            done_cb(self._to_posts(state["posts"][:target_count]))
            return

        state["scrolls"] += 1
        if state["scrolls"] >= max_scrolls:
            done_cb(self._to_posts(state["posts"]))
            return

        self._scroll_js()
        QTimer.singleShot(delay_ms, lambda: self._extract_posts_js(
            lambda posts: self._on_extract(posts, state, target_count, done_cb, max_scrolls, delay_ms)
        ))

    def _scroll_js(self):
        js = "(function(){ window.scrollBy(0, Math.floor(window.innerHeight * 0.85)); return true; })();"
        self.view.page().runJavaScript(js, lambda _: None)

    def _extract_posts_js(self, cb):
        js = r"""
        (function() {
          function txt(el){ return (el && el.innerText) ? el.innerText.trim() : ""; }
          function attr(el, a){ return (el && el.getAttribute) ? el.getAttribute(a) : ""; }

          const containers = [
            ...document.querySelectorAll("div.feed-shared-update-v2"),
            ...document.querySelectorAll("div.occludable-update"),
            ...document.querySelectorAll("div[data-urn]"),
          ];

          const posts = [];
          const seen = new Set();

          for (const c of containers) {
            let body =
              c.querySelector("div.update-components-text") ||
              c.querySelector("span.break-words") ||
              c.querySelector("div.feed-shared-update-v2__description-wrapper") ||
              c.querySelector("div.update-components-text-view") ||
              c;

            let text = txt(body);
            if (!text || text.length < 40) continue;

            const urn = attr(c, "data-urn") || attr(c, "data-id") || "";
            const linkEl = c.querySelector('a[href*="/feed/update/"]') || c.querySelector('a[href*="/posts/"]');
            const url = linkEl ? (new URL(linkEl.getAttribute("href"), location.origin)).toString() : "";

            const authorEl =
              c.querySelector("span.update-components-actor__name") ||
              c.querySelector("span.feed-shared-actor__name") ||
              c.querySelector("a.app-aware-link span[aria-hidden='true']");
            const author = txt(authorEl);

            const key = (urn || url || (author + "|" + text.slice(0,120))).replace(/\s+/g," ").trim();
            if (seen.has(key)) continue;
            seen.add(key);

            posts.push({ key, author, url, text });
            if (posts.length >= 25) break;
          }
          return posts;
        })();
        """
        self.view.page().runJavaScript(js, cb)

    def _to_posts(self, dicts: List[Dict[str, Any]]) -> List[LinkedInPost]:
        out: List[LinkedInPost] = []
        for d in dicts:
            out.append(LinkedInPost(
                key=str(d.get("key", "")),
                author=str(d.get("author", ""))[:120],
                url=str(d.get("url", ""))[:500],
                text=str(d.get("text", ""))[:1400],  # trim each post for cost
            ))
        return out


# -----------------------------
# Gemini worker (background)
# -----------------------------

class WorkerSignals(QObject):
    status = pyqtSignal(str)
    done = pyqtSignal(str)
    error = pyqtSignal(str)


class GeminiTextWorker(QRunnable):
    def __init__(self, client: genai.Client, model: str, prompt: str):
        super().__init__()
        self.client = client
        self.model = model
        self.prompt = prompt
        self.signals = WorkerSignals()

    def run(self):
        try:
            self.signals.status.emit("Sending to Gemini…")
            resp = self.client.models.generate_content(
                model=self.model,
                contents=[self.prompt]
            )
            self.signals.done.emit(resp.text or "(No text returned)")
        except Exception as e:
            self.signals.error.emit(str(e))


# -----------------------------
# Favorites
# -----------------------------

def load_favorites() -> List[Dict[str, str]]:
    if not os.path.exists(FAV_FILE):
        return []
    try:
        with open(FAV_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict) and "url" in x]
    except Exception:
        pass
    return []


def save_favorites(favs: List[Dict[str, str]]):
    try:
        with open(FAV_FILE, "w", encoding="utf-8") as f:
            json.dump(favs, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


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
        self.setWindowTitle("rcBrowser Agent (Tabs + Favorites + LinkedIn Assistant)")
        self.resize(1400, 860)

        # --- Gemini client (ENV ONLY)
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            QMessageBox.critical(
                self, "Missing GEMINI_API_KEY",
                "Set GEMINI_API_KEY and restart.\n\nPowerShell:\n  setx GEMINI_API_KEY \"YOUR_KEY\""
            )
            raise SystemExit(1)
        self.gemini = genai.Client(api_key=api_key)
        self.gemini_model = "gemini-2.5-flash"
        self.pool = QThreadPool.globalInstance()

        # --- Shared persistent profile (keeps LinkedIn login)
        root = get_profile_root()
        self.profile = QWebEngineProfile("rcProfile", self)
        self.profile.setPersistentStoragePath(os.path.join(root, "storage"))
        self.profile.setCachePath(os.path.join(root, "cache"))

        # --- Tabs
        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.tabs.currentChanged.connect(self.on_tab_changed)

        # --- Right panel: prompt/output/status
        self.prompt = QTextEdit()
        self.prompt.setText(
            "You are my LinkedIn assistant.\n"
            "For each post:\n"
            "1) Decide Like? (Yes/No) based on value and professionalism.\n"
            "2) Suggest one thoughtful comment (1-2 sentences).\n"
            "Keep it professional. Avoid excessive emojis.\n"
            "Return numbered list."
        )

        self.status = QLabel("Ready.")
        self.status.setWordWrap(True)

        self.output = QTextEdit()
        self.output.setReadOnly(True)

        right = QWidget()
        right_l = QVBoxLayout()
        right_l.addWidget(QLabel("Prompt:"))
        right_l.addWidget(self.prompt, 1)
        right_l.addWidget(QLabel("Status:"))
        right_l.addWidget(self.status)
        right_l.addWidget(QLabel("Output:"))
        right_l.addWidget(self.output, 2)
        right.setLayout(right_l)

        # --- Splitter center
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self.tabs)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)

        central = QWidget()
        c_l = QVBoxLayout()
        c_l.addWidget(splitter)
        central.setLayout(c_l)
        self.setCentralWidget(central)

        # --- Toolbars
        self.navbar = QToolBar("Navigation")
        self.addToolBar(self.navbar)

        self.address = QLineEdit()
        self.address.setPlaceholderText("Enter URL…")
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

        # Favorites toolbar
        self.favbar = QToolBar("Favorites")
        self.addToolBar(self.favbar)
        self.favorites = load_favorites()
        self.render_favorites_bar()

        fav_add = QAction("★ Add Favorite", self)
        fav_add.triggered.connect(self.add_favorite)
        fav_manage = QAction("⚙ Manage Favorites", self)
        fav_manage.triggered.connect(self.manage_favorites_dialog)
        self.favbar.addSeparator()
        self.favbar.addAction(fav_add)
        self.favbar.addAction(fav_manage)

        # --- Sidebar (Dock) actions
        self.dock = QDockWidget("Agent Menu", self)
        self.dock.setAllowedAreas(Qt.DockWidgetArea.LeftDockWidgetArea | Qt.DockWidgetArea.RightDockWidgetArea)

        dock_widget = QWidget()
        dock_layout = QVBoxLayout()

        self.btn_li_feed = QPushButton("Open LinkedIn Feed")
        self.btn_li_review10 = QPushButton("LinkedIn: Review 10 Posts")
        self.btn_li_current = QPushButton("LinkedIn: Suggest Comment (Current Post)")
        self.btn_clear_cookies = QPushButton("Clear Cookies/Cache (Profile)")
        self.btn_li_refresh_links = QPushButton("LinkedIn: Refresh Post Links")

        self.li_posts_list = QListWidget()
        self.li_posts_list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.li_posts_list.itemDoubleClicked.connect(self.open_post_from_list)

        self.btn_li_feed.clicked.connect(lambda: self.navigate("https://www.linkedin.com/feed/"))
        self.btn_li_review10.clicked.connect(self.linkedin_review_10)
        self.btn_li_current.clicked.connect(self.linkedin_comment_current)
        self.btn_clear_cookies.clicked.connect(self.clear_profile_data)
        self.btn_li_refresh_links.clicked.connect(self.linkedin_refresh_links)

        dock_layout.addWidget(QLabel("LinkedIn"))
        dock_layout.addWidget(self.btn_li_feed)
        dock_layout.addWidget(self.btn_li_review10)
        dock_layout.addWidget(self.btn_li_current)
        dock_layout.addWidget(self.btn_li_refresh_links)
        dock_layout.addWidget(QLabel("Post Links"))
        dock_layout.addWidget(self.li_posts_list, 1)
        dock_layout.addSpacing(12)
        dock_layout.addWidget(QLabel("Profile"))
        dock_layout.addWidget(self.btn_clear_cookies)
        dock_layout.addStretch(1)

        dock_widget.setLayout(dock_layout)
        self.dock.setWidget(dock_widget)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.dock)

        # --- initial tab
        self.add_tab("https://www.linkedin.com/feed/", switch=True)
        self._last_posts: List[LinkedInPost] = []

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

    def on_title_changed(self, title: str, view: QWebEngineView):
        idx = self.tabs.indexOf(view)
        if idx >= 0:
            self.tabs.setTabText(idx, (title or "Tab")[:22])

    def on_url_changed(self, url: QUrl, view: QWebEngineView):
        if view == self.current_view():
            self.address.setText(url.toString())

    def on_load_finished(self, ok: bool, view: QWebEngineView):
        if view == self.current_view():
            self.status.setText("Loaded." if ok else "Load failed.")

    # ---------------------
    # Navigation
    # ---------------------

    def go_address(self):
        url = self.address.text().strip()
        if not url:
            return
        if not (url.startswith("http://") or url.startswith("https://")):
            url = "https://" + url
        self.navigate(url)

    def navigate(self, url: str):
        self.current_view().setUrl(QUrl(url))

    # ---------------------
    # Favorites
    # ---------------------

    def render_favorites_bar(self):
        # clear existing (keep the last two actions added later by caller)
        # easiest: rebuild whole toolbar except the last "add/manage" we add after
        # Here: remove all and re-add later in __init__ already; so we only add dynamic buttons before separator.
        # We'll just clear and re-add everything dynamically here.
        self.favbar.clear()
        for fav in self.favorites:
            title = fav.get("title", "Fav")[:16]
            url = fav.get("url", "")
            act = QAction(title, self)
            act.triggered.connect(lambda _=False, u=url: self.add_tab(u, switch=True))
            self.favbar.addAction(act)

        # Re-add management actions at the end
        self.favbar.addSeparator()
        fav_add = QAction("★ Add Favorite", self)
        fav_add.triggered.connect(self.add_favorite)
        fav_manage = QAction("⚙ Manage Favorites", self)
        fav_manage.triggered.connect(self.manage_favorites_dialog)
        self.favbar.addAction(fav_add)
        self.favbar.addAction(fav_manage)

    def add_favorite(self):
        url = self.current_view().url().toString()
        title = self.tabs.tabText(self.tabs.currentIndex())
        if not url:
            return
        self.favorites.append({"title": title or "Favorite", "url": url})
        save_favorites(self.favorites)
        self.render_favorites_bar()
        self.status.setText("Added to favorites.")

    def manage_favorites_dialog(self):
        dlg = QMessageBox(self)
        dlg.setWindowTitle("Favorites")
        dlg.setText("Favorites are stored in:\n" + FAV_FILE + "\n\nTo remove, choose one below.")
        dlg.setIcon(QMessageBox.Icon.Information)

        # crude simple removal prompt
        items = [f"{i+1}. {f.get('title','Fav')}  |  {f.get('url','')}" for i, f in enumerate(self.favorites)]
        if not items:
            dlg.setText(dlg.text() + "\n\n(No favorites yet)")
            dlg.exec()
            return

        choice, ok = QInputDialog.getInt(self, "Remove Favorite", "Enter favorite number to remove (0 cancel):", 0, 0, len(items), 1)
        if not ok or choice == 0:
            return

        idx = choice - 1
        if 0 <= idx < len(self.favorites):
            self.favorites.pop(idx)
            save_favorites(self.favorites)
            self.render_favorites_bar()
            self.status.setText("Favorite removed.")

    # ---------------------
    # Profile management
    # ---------------------

    def clear_profile_data(self):
        try:
            self.profile.cookieStore().deleteAllCookies()
            self.profile.clearHttpCache()
            self.status.setText("Cleared cookies/cache. (You may need to login again.)")
        except Exception as e:
            self.status.setText(f"Error clearing profile: {e}")

    # ---------------------
    # LinkedIn Agent Actions
    # ---------------------

    def linkedin_review_10(self):
        view = self.current_view()
        li = LinkedInParser(view)

        if not li.is_linkedin():
            self.output.setPlainText("Open LinkedIn first, then run this command.")
            self.status.setText("Not on LinkedIn.")
            return

        self.output.setPlainText("")
        self.status.setText("Collecting 10 posts (scrolling)…")

        def done(posts: List[LinkedInPost]):
            if not posts:
                self.output.setPlainText("No posts extracted. Try scrolling a little manually and retry.")
                self.status.setText("No posts found.")
                return
            self._last_posts = posts[:10]
            self.render_post_links(self._last_posts)

            prompt = self.prompt.toPlainText().strip()
            # Build one batch prompt (cheaper: 1 call for 10 posts)
            lines = []
            lines.append(prompt)
            lines.append("")
            lines.append("Task:")
            lines.append("For each post, output:")
            lines.append("1) Like? Yes/No")
            lines.append("2) One professional comment (1-2 sentences).")
            lines.append("Return as numbered list 1..N. Keep concise.")
            lines.append("")

            for i, p in enumerate(posts[:10], start=1):
                lines.append(f"POST {i}")
                lines.append(f"Author: {p.author or 'Unknown'}")
                if p.url:
                    lines.append(f"URL: {p.url}")
                lines.append(f"Text: {p.text[:1200]}")
                lines.append("")

            full_prompt = "\n".join(lines)
            self.run_gemini(full_prompt)

        li.collect_posts(target_count=10, done_cb=done, max_scrolls=12, delay_ms=900)

    def linkedin_comment_current(self):
        view = self.current_view()
        li = LinkedInParser(view)

        if not li.is_linkedin():
            self.output.setPlainText("Open LinkedIn first, then run this command.")
            self.status.setText("Not on LinkedIn.")
            return

        self.output.setPlainText("")
        self.status.setText("Extracting current post…")

        def got(post_dict):
            if not post_dict or not isinstance(post_dict, dict):
                self.output.setPlainText("Could not detect a current post. Scroll so a post is visible, then retry.")
                self.status.setText("No current post detected.")
                return

            p = LinkedInPost(
                key=str(post_dict.get("key", "")),
                author=str(post_dict.get("author", "")),
                url=str(post_dict.get("url", "")),
                text=str(post_dict.get("text", ""))[:1400],
            )

            prompt = self.prompt.toPlainText().strip()
            full_prompt = (
                f"{prompt}\n\n"
                "Task:\n"
                "Suggest Like? (Yes/No) and ONE professional comment (1-2 sentences).\n"
                "Return:\n"
                "Like?: <Yes/No>\n"
                "Comment: <text>\n\n"
                f"Author: {p.author or 'Unknown'}\n"
                f"URL: {p.url}\n"
                f"Post: {p.text}"
            )
            self.run_gemini(full_prompt)

        li.get_current_post_near_top(got)

    def linkedin_refresh_links(self):
        view = self.current_view()
        li = LinkedInParser(view)

        if not li.is_linkedin():
            self.output.setPlainText("Open LinkedIn first, then run this command.")
            self.status.setText("Not on LinkedIn.")
            return

        self.status.setText("Refreshing post linksâ€¦")

        def done(posts: List[LinkedInPost]):
            if not posts:
                self.status.setText("No posts found.")
                return
            self._last_posts = posts
            self.render_post_links(posts)
            self.status.setText(f"Loaded {len(posts)} post links.")

        li.collect_posts(target_count=20, done_cb=done, max_scrolls=8, delay_ms=700)

    def render_post_links(self, posts: List[LinkedInPost]):
        self.li_posts_list.clear()
        for p in posts:
            title = (p.author or "Unknown").strip()[:60]
            preview = (p.text or "").strip().replace("\n", " ")
            preview = preview[:80] + ("â€¦" if len(preview) > 80 else "")
            label = f"{title} â€” {preview}"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, p.url)
            self.li_posts_list.addItem(item)

    def open_post_from_list(self, item: QListWidgetItem):
        url = item.data(Qt.ItemDataRole.UserRole) or ""
        if url:
            self.add_tab(url, switch=True)
        else:
            self.status.setText("No URL for this post.")

    # ---------------------
    # Gemini runner
    # ---------------------

    def run_gemini(self, prompt_text: str):
        self.status.setText("Starting Gemini request…")

        worker = GeminiTextWorker(self.gemini, self.gemini_model, prompt_text)
        worker.signals.status.connect(self.status.setText)
        worker.signals.done.connect(self.on_gemini_done)
        worker.signals.error.connect(self.on_gemini_error)

        self.pool.start(worker)

    def on_gemini_done(self, text: str):
        self.output.setPlainText(text)
        self.status.setText("Done.")

    def on_gemini_error(self, err: str):
        self.output.setPlainText("Error: " + err)
        self.status.setText("Error.")


def main():
    app = QApplication(sys.argv)
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
