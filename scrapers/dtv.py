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


class DtvMixin:
    def get_dtv_story_info(self, book_url: str) -> Tuple[str, str]:
        try:
            resp = self.http_session.get(book_url, timeout=(5, 10))
            if resp.status_code == 200 and "cloudflare" not in resp.text.lower():
                soup = BeautifulSoup(resp.content, "html.parser")
                
                title_el = soup.select_one("h1.title-detail, h1, .tensanpham h1")
                title = title_el.get_text(strip=True) if title_el else ""
                
                author = ""
                for row in soup.select("table tr, .thongtin-sach tr"):
                    row_text = row.get_text()
                    if "Tác giả" in row_text or "Tác Giả" in row_text:
                        cols = row.select("td")
                        if len(cols) >= 2:
                            author = cols[1].get_text(strip=True)
                        elif len(cols) == 1:
                            author = re.sub(r'Tác giả:\s*', '', cols[0].get_text(), flags=re.IGNORECASE).strip()
                        break
                return title, author
        except Exception:
            pass

        try:
            driver = self.get_valid_driver()
            if self.normalize_url(driver.current_url) != self.normalize_url(book_url):
                driver.get(book_url)
                if not self.wait_for_cloudflare(): 
                    return "", ""

            title = driver.execute_script("""
                let el = document.querySelector('h1.title-detail, h1, .tensanpham h1');
                return el ? el.innerText.trim() : '';
            """) or ""

            author = driver.execute_script("""
                let rows = document.querySelectorAll('table tr, .thongtin-sach tr');
                for (let row of rows) {
                    if (row.innerText.includes('Tác giả') || row.innerText.includes('Tác Giả')) {
                        let cols = row.querySelectorAll('td');
                        if (cols.length >= 2) return cols[1].innerText.trim();
                        if (cols.length === 1) return cols[0].innerText.replace(/Tác giả:/i, '').trim();
                    }
                }
                return '';
            """) or ""

            return title, author
        except Exception as e:
            self.log(f"   ⚠️ Không lấy được thông tin chi tiết DTV: {str(e)[:50]}")
            return "", ""
