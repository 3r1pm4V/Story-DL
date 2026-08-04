"""Auto-split module — part of the StoryLoaderGUI refactor."""
from __future__ import annotations

import undetected_chromedriver as uc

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


class DriverMixin:
    def get_valid_driver(self):
        if self.driver:
            try:
                _ = self.driver.title
                return self.driver
            except Exception:
                self.log("⚠️ Trình duyệt gặp sự cố, đang khởi tạo lại Driver mới...")
                try:
                    self.driver.quit()
                except Exception:
                    pass
                self.driver = None

        self.driver = self.init_driver()
        return self.driver

    def init_driver(self):
        def create_options():
            opt = uc.ChromeOptions()
            if self.headless_var.get():
                opt.add_argument('--headless=new')
            opt.add_argument('--no-sandbox')
            opt.add_argument('--disable-dev-shm-usage')
            opt.add_argument('--disable-notifications')
            opt.add_argument('--lang=vi-VN,vi;q=0.9')
            opt.add_argument('--disable-popup-blocking')
            opt.add_argument('--disable-extensions')
            opt.add_argument('--disable-plugins')
            opt.add_argument('--dns-prefetch-disable')
            opt.add_argument('--disable-background-networking')
            opt.add_argument('--disable-sync')

            opt.page_load_strategy = 'eager'
            opt.add_experimental_option(
                "prefs", {"profile.managed_default_content_settings.images": 2}
            )
            return opt

        def clear_uc_cache():
            import tempfile
            try:
                uc_path = Path(tempfile.gettempdir()) / "undetected_chromedriver"
                if uc_path.exists():
                    shutil.rmtree(uc_path, ignore_errors=True)
            except Exception:
                pass

        try:
            self.log(f"⚙️ Khởi tạo trình duyệt (Ẩn: {'Bật' if self.headless_var.get() else 'Tắt'})...")
            driver = uc.Chrome(options=create_options(), use_subprocess=True)
            driver.set_page_load_timeout(30)
            if not self.headless_var.get():
                try: driver.set_window_position(3000, 3000)
                except Exception:
                    pass
            return driver
        except Exception as e:
            error_msg = str(e)
            if "session not created" in error_msg.lower():
                self.log("⚠️ Lỗi phiên bản Driver. Đang tự sửa...")
                clear_uc_cache()
                match = re.search(r"browser version is ([\d.]+)", error_msg)
                v_main = int(match.group(1).split('.')[0]) if match else None
                try:
                    return uc.Chrome(options=create_options(), version_main=v_main, use_subprocess=True)
                except Exception as e2:
                    self.log(f"❌ THẤT BẠI: {str(e2)[:100]}")
            raise e

    def wait_for_cloudflare(self):
        try:
            check_interval = 1.5
            wait_time = 0

            while self.is_running and wait_time < 30:
                try:
                    driver = self.get_valid_driver()
                    page_title = driver.title.lower()
                    is_cf_page = False
                    cf_ids = ["challenge-running", "challenge-stage", "challenge-form", "cf-wrapper"]
                    for cid in cf_ids:
                        if driver.find_elements(By.ID, cid):
                            is_cf_page = True
                            break

                    if not is_cf_page:
                        if any(x in page_title for x in ["just a moment", "cloudflare", "checking your browser", "xác minh bảo mật", "xác minh bạn là con người"]):
                            is_cf_page = True

                    if is_cf_page:
                        if not self.headless_var.get():
                            try:
                                driver.set_window_position(100, 100)
                                driver.maximize_window()
                            except Exception:
                                pass

                        if wait_time % 10 == 0:
                            self.log("🛑 PHÁT HIỆN CLOUDFLARE! Đang đưa trình duyệt lên để bạn xác minh...")

                        time.sleep(check_interval)
                        wait_time += check_interval
                    else:
                        if not self.headless_var.get():
                            try:
                                driver.set_window_position(3000, 3000)
                            except Exception:
                                pass
                        return len(driver.page_source) > 800 and "cloudflare" not in driver.title.lower()
                except Exception:
                    return False
            return False
        except Exception:
            return True

    def _sync_driver_cookies_to_session(self, domain_hint: str = "") -> None:
        if not self.driver:
            return
        try:
            for c in self.driver.get_cookies():
                if domain_hint and domain_hint not in c.get("domain", ""):
                    continue
                self.http_session.cookies.set(
                    c["name"], c["value"], domain=c.get("domain"), path=c.get("path", "/")
                )
            try:
                ua = self.driver.execute_script("return navigator.userAgent;")
                if ua:
                    self.http_session.headers["User-Agent"] = ua
            except Exception:
                pass
        except Exception:
            pass
