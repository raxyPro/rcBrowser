import json

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QTextEdit,
    QListWidget, QListWidgetItem, QLabel, QLineEdit
)
from PyQt6.QtCore import Qt


def _clear_layout(container: QWidget):
    layout = container.layout()
    if layout is None:
        layout = QVBoxLayout()
        container.setLayout(layout)
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.deleteLater()


def setup_linkedin_panel(main_window, webview, container: QWidget, gen_comment_cb):
    if getattr(container, "_linkedin_ready", False):
        return

    _clear_layout(container)
    layout = container.layout()

    title = QLabel("LinkedIn Automation")
    status = QLabel("Ready.")
    status.setWordWrap(True)

    btn_get = QPushButton("Get Feed")
    btn_scroll = QPushButton("Scroll Down")
    btn_like = QPushButton("Like Selected")
    btn_generate = QPushButton("Generate Comment")
    btn_comment = QPushButton("Post Comment")

    feed_list = QListWidget()
    feed_list.setMinimumHeight(160)

    detail = QTextEdit()
    detail.setReadOnly(True)
    detail.setPlaceholderText("Selected feed details will appear here.")

    comment_input = QLineEdit()
    comment_input.setPlaceholderText("Type comment to post…")

    layout.addWidget(title)
    layout.addWidget(status)
    layout.addWidget(btn_get)
    layout.addWidget(btn_scroll)
    layout.addWidget(QLabel("Feed Items:"))
    layout.addWidget(feed_list, 2)
    layout.addWidget(QLabel("Details:"))
    layout.addWidget(detail, 2)
    layout.addWidget(QLabel("Comment:"))
    layout.addWidget(comment_input)
    layout.addWidget(btn_generate)
    layout.addWidget(btn_like)
    layout.addWidget(btn_comment)

    container._linkedin_ready = True
    container._linkedin_data = []

    def _set_status(text: str):
        status.setText(text)

    def _render_items(items):
        container._linkedin_data = items
        feed_list.clear()
        for item in items:
            title_text = (item.get("actor") or "Post").strip()
            snippet = (item.get("text") or "").strip().replace("\n", " ")
            snippet = snippet[:120]
            lw_item = QListWidgetItem(f"{title_text}: {snippet}")
            lw_item.setData(Qt.ItemDataRole.UserRole, item)
            feed_list.addItem(lw_item)

    def _on_get_feed():
        js = """
        (() => {
          const nodes = document.querySelectorAll('div.feed-shared-update-v2, div.occludable-update');
          const items = [];
          nodes.forEach((el, idx) => {
            const id = el.getAttribute('data-urn') || el.getAttribute('data-id') || `idx-${idx}`;
            const actorEl = el.querySelector('span.update-components-actor__name, span.feed-shared-actor__name');
            const actor = actorEl ? actorEl.innerText.trim() : '';
            const textEl = el.querySelector('div.update-components-update-v2__commentary, div.feed-shared-update-v2__description, span.break-words');
            let text = textEl ? textEl.innerText : el.innerText;
            text = (text || '').trim();
            items.push({ id, idx, actor, text: text.slice(0, 2000) });
          });
          return items;
        })();
        """
        _set_status("Fetching feed...")
        webview.page().runJavaScript(js, lambda res: (_render_items(res or []), _set_status("Feed loaded.")))

    def _on_select(item: QListWidgetItem):
        data = item.data(Qt.ItemDataRole.UserRole) or {}
        text = data.get("text", "")
        actor = data.get("actor", "")
        detail.setPlainText(f"{actor}\n\n{text}".strip())
        idx = data.get("idx", -1)
        if idx >= 0:
            js = f"""
            (() => {{
              const nodes = document.querySelectorAll('div.feed-shared-update-v2, div.occludable-update');
              const el = nodes[{idx}];
              if (!el) return 'Post not found';
              el.scrollIntoView({{ behavior: 'smooth', block: 'center' }});
              el.style.outline = '2px solid #4f9cff';
              setTimeout(() => el.style.outline = '', 1200);
              return 'Scrolled';
            }})();
            """
            webview.page().runJavaScript(js, lambda _res: None)

    def _on_scroll():
        js = """
        (() => {
          window.scrollBy({ top: 900, left: 0, behavior: 'smooth' });
          return 'Scrolled';
        })();
        """
        webview.page().runJavaScript(js, lambda res: _set_status(str(res)))

    def _on_like():
        item = feed_list.currentItem()
        if item is None:
            _set_status("Select a feed item first.")
            return
        data = item.data(Qt.ItemDataRole.UserRole) or {}
        idx = data.get("idx", -1)
        if idx < 0:
            _set_status("Invalid feed item.")
            return
        js = f"""
        (() => {{
          const nodes = document.querySelectorAll('div.feed-shared-update-v2, div.occludable-update');
          const el = nodes[{idx}];
          if (!el) return 'Post not found';
          const btn = Array.from(el.querySelectorAll('button')).find(b => {{
            const label = (b.getAttribute('aria-label') || '').toLowerCase();
            return label.includes('like');
          }});
          if (!btn) return 'Like button not found';
          const pressed = (btn.getAttribute('aria-pressed') || '').toLowerCase() === 'true';
          const label = (btn.getAttribute('aria-label') || '').toLowerCase();
          if (pressed || label.includes('unlike')) return 'Already liked';
          btn.click();
          return 'Liked';
        }})();
        """
        _set_status("Liking...")
        webview.page().runJavaScript(js, lambda res: _set_status(str(res)))

    def _on_comment():
        item = feed_list.currentItem()
        if item is None:
            _set_status("Select a feed item first.")
            return
        text = comment_input.text().strip()
        if not text:
            _set_status("Enter a comment first.")
            return
        data = item.data(Qt.ItemDataRole.UserRole) or {}
        idx = data.get("idx", -1)
        if idx < 0:
            _set_status("Invalid feed item.")
            return
        js = f"""
        (async () => {{
          const nodes = document.querySelectorAll('div.feed-shared-update-v2, div.occludable-update');
          const el = nodes[{idx}];
          if (!el) return 'Post not found';
          const youComment = Array.from(el.querySelectorAll('span.comments-post-meta__name-text, span.comments-post-meta__name-text span'))
            .some(s => (s.innerText || '').trim().toLowerCase() === 'you');
          if (youComment) return 'Already commented';
          const commentBtn = Array.from(el.querySelectorAll('button')).find(b => {{
            const label = (b.getAttribute('aria-label') || '').toLowerCase();
            return label.includes('comment');
          }});
          if (!commentBtn) return 'Comment button not found';
          commentBtn.click();
          await new Promise(r => setTimeout(r, 400));
          const editor = el.querySelector('div.comments-comment-box__editor, div.ql-editor[contenteditable="true"]');
          if (!editor) return 'Comment box not found';
          editor.focus();
          editor.innerText = {json.dumps(text)};
          editor.dispatchEvent(new Event('input', {{ bubbles: true }}));
          const postBtn = Array.from(el.querySelectorAll('button')).find(b => {{
            const label = (b.getAttribute('aria-label') || '').toLowerCase();
            return label.includes('post') || label.includes('comment');
          }});
          if (!postBtn) return 'Post button not found';
          postBtn.click();
          return 'Comment posted';
        }})();
        """
        _set_status("Posting comment...")
        webview.page().runJavaScript(js, lambda res: _set_status(str(res)))

    def _on_generate():
        item = feed_list.currentItem()
        if item is None:
            _set_status("Select a feed item first.")
            return
        data = item.data(Qt.ItemDataRole.UserRole) or {}
        text = data.get("text", "")
        if not text:
            _set_status("No feed text found.")
            return
        _set_status("Generating comment...")
        gen_comment_cb(text, lambda out, err: _on_gen_done(out, err))

    def _on_gen_done(out: str, err: str):
        if err:
            _set_status(err)
            return
        comment_input.setText(out.strip())
        _set_status("Comment generated.")

    btn_get.clicked.connect(_on_get_feed)
    btn_scroll.clicked.connect(_on_scroll)
    btn_like.clicked.connect(_on_like)
    btn_generate.clicked.connect(_on_generate)
    btn_comment.clicked.connect(_on_comment)
    feed_list.itemClicked.connect(_on_select)
