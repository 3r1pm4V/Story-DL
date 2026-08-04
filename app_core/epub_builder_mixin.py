"""Auto-split module — part of the StoryLoaderGUI refactor."""
from __future__ import annotations

import os
import re
import sys
import time
import json
import random
import shutil
import threading
import concurrent.futures
import logging
from pathlib import Path
from typing import List, Tuple, Optional, Set, Dict, Any
from urllib.parse import urljoin, urlparse, unquote

import requests
from requests.adapters import HTTPAdapter
try:
    from urllib3.util.retry import Retry
except ImportError:
    from requests.packages.urllib3.util.retry import Retry

from bs4 import BeautifulSoup
from tkinter import filedialog, messagebox
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException, NoSuchElementException, WebDriverException
from ebooklib import epub

from app_core.constants import (
    APP_VERSION, BASE_PATH, HISTORY_FILE, QUEUE_FILE, MAX_CONCURRENT_DOWNLOADS,
    CONFIG_FILE, SELECTORS_FILE, TOKEN_FILE, DEFAULT_OUTPUT_DIR, BASE_URL,
    MND_API_BASE, INVALID_FS_CHARS_RE, DEFAULT_SELECTORS, WATTPAD_API_BASE,
    WATTPAD_HEADERS, WATTPAD_IMPERSONATE, WATTPAD_CHAPTER_DELAY, GDRIVE_HEADERS, logger,
)


class EpubBuilderMixin:
    def create_epub(
        self,
        story_name: str,
        chapters: List[Tuple[str, str]],
        dest_dir: Path,
        cover_image_data: Optional[bytes] = None,
        author: str = "",
    ) -> None:
        try:
            book = epub.EpubBook()
            book.set_title(story_name)
            book.set_language('vi')
            if author:
                book.add_author(author)

            if cover_image_data:
                book.set_cover("cover.jpg", cover_image_data)

            epub_chaps = []
            for i, (title, content) in enumerate(chapters, 1):
                c = epub.EpubHtml(title=title, file_name=f'chap_{i}.xhtml', lang='vi')

                if content.strip().startswith("<") and ("</" in content or "/>" in content):
                    html_body = f"<h2>{title}</h2>{content}"
                else:
                    html_body = f"<h2>{title}</h2>"
                    for para in content.split('\n'):
                        if para.strip():
                            html_body += f"<p>{para.strip()}</p>"

                c.content = html_body
                book.add_item(c)
                epub_chaps.append(c)

            book.toc = tuple(epub_chaps)
            book.add_item(epub.EpubNcx())
            book.add_item(epub.EpubNav())
            book.spine = ["nav"] + epub_chaps

            safe_name = INVALID_FS_CHARS_RE.sub('_', story_name)
            epub.write_epub(dest_dir / f"{safe_name}.epub", book, {})
            self.log(f"   ✅ Đã tạo EPUB: {story_name}")
        except Exception as e:
            self.log(f"   ❌ Lỗi tạo EPUB: {str(e)[:50]}")

    def extract_text_with_pseudo_elements(self, element) -> str:
        script = """
        function extractFullText(node) {
            if (!node) return '';
            document.body.offsetHeight;
            var text = '';
            if (node.nodeType === 1) {
                var beforeStyle = window.getComputedStyle(node, '::before');
                var beforeContent = beforeStyle.content;
                if (beforeContent && beforeContent !== 'none' && beforeContent !== 'normal') {
                    text += beforeContent.replace(/^["']|["']$/g, '');
                }
            }
            if (node.nodeType === 3) {
                text += node.textContent;
            } else if (node.nodeType === 1) {
                for (var i = 0; i < node.childNodes.length; i++) {
                    text += extractFullText(node.childNodes[i]);
                }
            }
            if (node.nodeType === 1) {
                var afterStyle = window.getComputedStyle(node, '::after');
                var afterContent = afterStyle.content;
                if (afterContent && afterContent !== 'none' && afterContent !== 'normal') {
                    text += afterContent.replace(/^["']|["']$/g, '');
                }
            }
            return text;
        }
        return extractFullText(arguments[0]);
        """
        try:
            driver = self.get_valid_driver()
            return driver.execute_script(script, element).strip()
        except Exception:
            return element.text.strip()

    @staticmethod
    def _extract_visible_paragraphs(container) -> List[str]:
        paragraphs = []
        for p in container.find_all("p"):
            style = p.get("style", "").lower()
            if "display: none" in style or "display:none" in style \
               or "visibility: hidden" in style or "visibility:hidden" in style \
               or "height: 0" in style or "height:0" in style:
                continue
            text = p.get_text("\n", strip=True)
            if text:
                paragraphs.append(text)
        return paragraphs

    def _select_first(self, soup_or_el, selector_list: List[str]):
        for sel in selector_list:
            try:
                el = soup_or_el.select_one(sel)
                if el:
                    return el
            except Exception:
                continue
        return None
