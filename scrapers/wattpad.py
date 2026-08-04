"""Auto-split module — part of the StoryLoaderGUI refactor."""
from __future__ import annotations

import customtkinter as ctk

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


class WattpadMixin:
    def _setup_wattpad_tab(self) -> None:
        tab = self.tab_wattpad
        tab.grid_columnconfigure(0, weight=1)

        info = ctk.CTkLabel(
            tab,
            text=(
                "Tải truyện Wattpad qua API ẩn — không cần browser, không bị Cloudflare chặn.\n"
                "Nhập URL truyện (ví dụ: https://www.wattpad.com/story/123456789-ten-truyen)"
            ),
            text_color=self.TEXT_MUTED,
            justify="center",
            font=("Inter", 11)
        )
        info.grid(row=0, column=0, pady=(20, 10), padx=20)

        ctk.CTkLabel(tab, text="URL Truyện Wattpad:", font=("Inter", 11, "bold")).grid(
            row=1, column=0, sticky="w", padx=30, pady=(8, 0)
        )
        self.entry_wattpad_url = ctk.CTkEntry(
            tab,
            placeholder_text="https://www.wattpad.com/story/123456789-ten-truyen",
            height=42,
            font=("Inter", 11),
            fg_color=self.BG_INPUT,
            border_width=1,
            border_color=self.BORDER_COLOR
        )
        self.entry_wattpad_url.grid(row=2, column=0, sticky="ew", padx=30, pady=6)

        range_frame = ctk.CTkFrame(tab, fg_color="transparent")
        range_frame.grid(row=3, column=0, pady=8)

        ctk.CTkLabel(range_frame, text="Chapter bắt đầu:").pack(side="left", padx=5)
        self.wattpad_chap_start = ctk.CTkEntry(range_frame, width=65, justify="center", fg_color=self.BG_INPUT, border_width=1, border_color=self.BORDER_COLOR)
        self.wattpad_chap_start.insert(0, "1")
        self.wattpad_chap_start.pack(side="left", padx=5)

        ctk.CTkLabel(range_frame, text="Chapter kết thúc (0 = tất cả):").pack(side="left", padx=5)
        self.wattpad_chap_end = ctk.CTkEntry(range_frame, width=65, justify="center", fg_color=self.BG_INPUT, border_width=1, border_color=self.BORDER_COLOR)
        self.wattpad_chap_end.insert(0, "0")
        self.wattpad_chap_end.pack(side="left", padx=5)

        proxy_label_frame = ctk.CTkFrame(tab, fg_color="transparent")
        proxy_label_frame.grid(row=4, column=0, sticky="ew", padx=30, pady=(10, 0))
        ctk.CTkLabel(
            proxy_label_frame,
            text="Proxy (GoodbyeDPI / SOCKS5 / HTTP):",
            font=("Inter", 10, "bold"),
        ).pack(side="left")
        ctk.CTkLabel(
            proxy_label_frame,
            text="  tự detect từ Windows nếu để trống",
            font=("Inter", 9),
            text_color=self.TEXT_MUTED,
        ).pack(side="left")

        proxy_input_frame = ctk.CTkFrame(tab, fg_color="transparent")
        proxy_input_frame.grid(row=5, column=0, sticky="ew", padx=30, pady=3)
        proxy_input_frame.grid_columnconfigure(0, weight=1)

        self.entry_wattpad_proxy = ctk.CTkEntry(
            proxy_input_frame,
            placeholder_text="socks5://127.0.0.1:1080  hoặc  http://127.0.0.1:8080  (để trống = auto-detect)",
            height=38,
            font=("Inter", 10),
            fg_color=self.BG_INPUT,
            border_width=1,
            border_color=self.BORDER_COLOR
        )
        self.entry_wattpad_proxy.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        ctk.CTkButton(
            proxy_input_frame,
            text="Detect",
            width=80,
            height=38,
            fg_color=self.BG_INPUT,
            hover_color=self.BORDER_COLOR,
            font=("Inter", 10, "bold"),
            command=self._wattpad_detect_proxy_ui,
        ).grid(row=0, column=1)

        ctk.CTkLabel(
            tab,
            text="Cookie (tuỳ chọn — cần cho truyện 18+ hoặc yêu cầu đăng nhập):",
            font=("Inter", 10),
            text_color=self.TEXT_MUTED,
        ).grid(row=6, column=0, sticky="w", padx=30, pady=(10, 0))
        self.entry_wattpad_cookie = ctk.CTkEntry(
            tab,
            placeholder_text="Dán chuỗi cookie từ browser vào đây (để trống nếu không cần)",
            height=38,
            font=("Inter", 10),
            fg_color=self.BG_INPUT,
            border_width=1,
            border_color=self.BORDER_COLOR
        )
        self.entry_wattpad_cookie.grid(row=7, column=0, sticky="ew", padx=30, pady=4)

        self.wattpad_status_label = ctk.CTkLabel(
            tab, text="", font=("Inter", 11), text_color=self.TEAL_PRIMARY
        )
        self.wattpad_status_label.grid(row=8, column=0, pady=4)

        ctk.CTkButton(
            tab,
            text="⬇️  TẢI TRUYỆN WATTPAD",
            height=44,
            font=("Inter", 13, "bold"),
            fg_color=self.TEAL_PRIMARY,
            hover_color=self.TEAL_HOVER,
            command=lambda: self.start_thread("wattpad"),
        ).grid(row=9, column=0, padx=30, pady=20, sticky="ew")

    def _wattpad_detect_system_proxy(self) -> Optional[str]:
        try:
            import winreg
            reg_path = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, reg_path) as key:
                proxy_enable, _ = winreg.QueryValueEx(key, "ProxyEnable")
                if not proxy_enable:
                    return None
                proxy_server, _ = winreg.QueryValueEx(key, "ProxyServer")
                if not proxy_server:
                    return None
                if "=" in proxy_server:
                    for scheme in ("https", "http"):
                        for part in proxy_server.split(";"):
                            if part.strip().startswith(scheme + "="):
                                addr = part.strip().split("=", 1)[1]
                                return f"http://{addr}"
                    addr = proxy_server.split(";")[0].split("=")[-1]
                    return f"http://{addr}"
                else:
                    return f"http://{proxy_server}"
        except Exception:
            return None

    def _wattpad_detect_proxy_ui(self) -> None:
        proxy = self._wattpad_detect_system_proxy()
        self.entry_wattpad_proxy.delete(0, "end")
        if proxy:
            self.entry_wattpad_proxy.insert(0, proxy)
            self.log(f"🔍 [Wattpad] Phát hiện system proxy: {proxy}")
        else:
            self.log("🔍 [Wattpad] Không tìm thấy system proxy trong Windows registry.")

    def _wattpad_parse_story_id(self, url: str) -> Optional[str]:
        m = re.search(r"/story/(\d+)", url)
        if m:
            return m.group(1)
        m = re.search(r"wattpad\.com/(\d+)-", url)
        if m:
            return m.group(1)
        return None

    def _wattpad_build_session(self):
        try:
            self._ensure_curl_cffi()
        except ImportError as exc:
            self.log(f"❌ {exc}")
            raise

        from curl_cffi import requests as cffi_requests
        session = cffi_requests.Session(impersonate=WATTPAD_IMPERSONATE)
        session.headers.update(WATTPAD_HEADERS)

        proxy_url: Optional[str] = self.entry_wattpad_proxy.get().strip() or None
        if not proxy_url:
            proxy_url = self._wattpad_detect_system_proxy()
            if proxy_url:
                self.log(f"🌐 [Wattpad] Auto-detect proxy: {proxy_url}")
        if proxy_url:
            session.proxies = {"http": proxy_url, "https": proxy_url}
        else:
            self.log("🌐 [Wattpad] Không có proxy — kết nối trực tiếp.")

        raw_cookie = self.entry_wattpad_cookie.get().strip()
        if raw_cookie:
            for pair in raw_cookie.split(";"):
                pair = pair.strip()
                if "=" in pair:
                    k, _, v = pair.partition("=")
                    session.cookies.set(k.strip(), v.strip(), domain=".wattpad.com")

        return session

    def _wattpad_fetch_story_meta(self, session, story_id: str) -> Optional[Dict]:
        base_url = f"{WATTPAD_API_BASE}/stories/{story_id}"
        params = {
            "fields": (
                "id,title,url,cover,description,"
                "user(name,username),"
                "numParts,completed,"
                "mainCategory,categories,tags,"
                "parts(id,title,url,text_url)"
            ),
            "limit": 50,
            "offset": 0,
        }
        try:
            resp = session.get(base_url, params=params, timeout=20)
            resp.raise_for_status()
            meta = resp.json()
        except Exception as e:
            self.log(f"   ❌ Lỗi lấy metadata: {str(e)[:100]}")
            return None

        total_parts: int = meta.get("numParts", 0)
        fetched_parts: List[Dict] = meta.get("parts", [])

        offset = 50
        while len(fetched_parts) < total_parts and self.is_running:
            try:
                p_params = {
                    "fields": "parts(id,title,url,text_url)",
                    "limit": 50,
                    "offset": offset,
                }
                r = session.get(base_url, params=p_params, timeout=20)
                r.raise_for_status()
                batch = r.json().get("parts", [])
                if not batch:
                    break
                fetched_parts.extend(batch)
                offset += 50
                self.log(f"   📄 Đang lấy danh sách chapter: {len(fetched_parts)}/{total_parts}")
            except Exception as e:
                self.log(f"   ⚠️ Lỗi paginate parts offset={offset}: {str(e)[:80]}")
                break

        meta["parts"] = fetched_parts
        return meta

    def _wattpad_fetch_chapter_html(self, session, text_url: str) -> str:
        try:
            resp = session.get(text_url, timeout=20)
            resp.raise_for_status()

            content_type = resp.headers.get("Content-Type", "").lower()

            if "application/json" in content_type:
                data = resp.json()
                if isinstance(data, dict):
                    return (
                        data.get("text")
                        or (data.get("data") or {}).get("text")
                        or ""
                    )
                return ""
            else:
                text = resp.text.strip()
                if text and not text.startswith("<"):
                    text = f"<p>{text}</p>"
                return text

        except Exception as e:
            self.log(f"   ⚠️ Lỗi lấy chapter ({type(e).__name__}): {str(e)[:100]}")
            return ""

    def _wattpad_fetch_cover(self, session, cover_url: str) -> Optional[bytes]:
        if not cover_url:
            return None
        try:
            resp = session.get(cover_url, timeout=15)
            resp.raise_for_status()
            return resp.content
        except Exception as e:
            self.log(f"   ⚠️ Không tải được ảnh bìa: {str(e)[:60]}")
            return None

    def process_wattpad_story(self, raw_url: str, dest_dir: Path) -> None:
        story_id = self._wattpad_parse_story_id(raw_url)
        if not story_id:
            self.log("❌ Không nhận dạng được Story ID từ URL này.")
            return

        self.log(f"🔍 Story ID: {story_id}")
        session = self._wattpad_build_session()

        self.log("📡 Đang gọi Wattpad API để lấy thông tin truyện...")
        meta = self._wattpad_fetch_story_meta(session, story_id)
        if not meta:
            self.log("❌ Không lấy được metadata. Dừng.")
            return

        story_title: str = meta.get("title", f"wattpad_{story_id}").strip()
        author_name: str = (meta.get("user") or {}).get("name", "Unknown")
        cover_url: str   = meta.get("cover", "")
        all_parts: List[Dict] = meta.get("parts", [])
        is_completed: bool = meta.get("completed", False)

        dam_my_keywords = {"đam mỹ", "danmei", "boys love", "bl", "yaoi", "shounen ai"}
        _category_texts: List[str] = []
        main_cat = meta.get("mainCategory") or {}
        if isinstance(main_cat, dict):
            _category_texts.append(main_cat.get("name", "").lower())
        elif isinstance(main_cat, str):
            _category_texts.append(main_cat.lower())
        for cat in (meta.get("categories") or []):
            if isinstance(cat, dict):
                _category_texts.append(cat.get("name", "").lower())
            elif isinstance(cat, str):
                _category_texts.append(cat.lower())
        for tag in (meta.get("tags") or []):
            _category_texts.append(str(tag).lower())

        if any(kw in txt for txt in _category_texts for kw in dam_my_keywords):
            matched = next(
                (txt for txt in _category_texts if any(kw in txt for kw in dam_my_keywords)), ""
            )
            self.log(f"🚫 Bỏ qua: Phát hiện tag Đam mỹ/BL ('{matched}') — Wattpad.")
            return

        dest_dir_path = Path(self.entry_path.get())
        if not self.overwrite_var.get() and self.check_epub_exists(dest_dir_path, story_title):
            self.log(f"⏭️ Bỏ qua: {story_title} (File đã có, bật 'Overwrite Existing' để tải lại)")
            return

        self.log(f"📖 Truyện  : {story_title}")
        self.log(f"✍️  Tác giả : {author_name}")
        self.log(f"📑 Chapters: {len(all_parts)} ({'Hoàn thành' if is_completed else 'Đang ra'})")

        if not all_parts:
            self.log("⚠️ Truyện không có chapter nào hoặc bị khoá. Dừng.")
            return

        try:
            chap_start = max(1, int(self.wattpad_chap_start.get()))
            chap_end   = int(self.wattpad_chap_end.get())
        except ValueError:
            chap_start, chap_end = 1, 0

        if chap_end <= 0 or chap_end > len(all_parts):
            chap_end = len(all_parts)

        selected_parts = all_parts[chap_start - 1 : chap_end]
        self.log(f"🎯 Sẽ tải: chapter {chap_start} → {chap_end} ({len(selected_parts)} chương)")

        chapters_data: List[Tuple[str, str]] = []
        self.queue_add(raw_url)

        for idx, part in enumerate(selected_parts, 1):
            if not self.is_running:
                self.log("⏹ Đã dừng theo yêu cầu.")
                return

            chap_title: str = part.get("title", f"Chapter {idx}")
            text_url_obj = part.get("text_url") or {}
            text_url: str = text_url_obj.get("text", "")

            self.progress.set(idx / len(selected_parts))
            self.log(f"   [{idx}/{len(selected_parts)}] {chap_title}")

            if not text_url:
                self.log(f"   ⚠️ Không có text_url cho chapter này (bị khoá?)")
                chapters_data.append((chap_title, "<p><em>[Nội dung bị khoá hoặc không có]</em></p>"))
            else:
                html_content = self._wattpad_fetch_chapter_html(session, text_url)
                chapters_data.append((chap_title, html_content if html_content else "<p><em>[Không tải được nội dung]</em></p>"))

            time.sleep(random.uniform(*WATTPAD_CHAPTER_DELAY))

        if not chapters_data:
            self.log("⚠️ Không có chapter nào được tải. EPUB sẽ không được tạo.")
            return

        if not self.is_running:
            self.log(f"⏹ Đã dừng — '{story_title}' vẫn còn trong queue.txt để tải lại sau.")
            return

        self.log("🖼️  Đang tải ảnh bìa...")
        cover_data: Optional[bytes] = self._wattpad_fetch_cover(session, cover_url)

        self.log("📦 Đang tạo file EPUB...")
        self.create_epub(story_title, chapters_data, dest_dir, cover_data, author=author_name)
        self.save_history(raw_url)
        self.queue_remove(raw_url)
        self.log(f"✅ Hoàn tất: {story_title}")
