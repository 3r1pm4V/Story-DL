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


class ConfigMixin:
    def _load_config(self) -> Dict[str, Any]:
        if not CONFIG_FILE.exists():
            return {}
        try:
            return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception as exc:
            logging.warning(f"Không đọc được config: {exc}")
            return {}

    def _save_config(self) -> None:
        cfg: Dict[str, Any] = {}

        def _get(widget_name: str, default: Any = "") -> Any:
            w = getattr(self, widget_name, None)
            if w is None:
                return default
            try:
                if isinstance(w, ctk.CTkEntry):
                    return w.get()
                if isinstance(w, ctk.BooleanVar):
                    return w.get()
                if isinstance(w, ctk.StringVar):
                    return w.get()
            except Exception:
                # Widget đã bị destroy (ví dụ tab được rebuild khi đổi
                # source/mode) nhưng attribute Python vẫn còn tham chiếu tới
                # nó -> Tcl báo "invalid command name". Coi như không có giá
                # trị và dùng default thay vì làm sập app lúc đóng cửa sổ.
                return default
            return default

        cfg["output_path"]            = _get("entry_path")
        cfg["headless"]               = _get("headless_var", True)
        cfg["overwrite"]              = _get("overwrite_var", False)
        cfg["completed_only"]         = _get("completed_only_var", False)

        cfg["combined_url"]           = _get("entry_combined_url")
        cfg["source_option"]          = _get("source_option_var")
        cfg["download_mode"]          = _get("download_mode_var")
        cfg["genre_page_start"]       = _get("page_start", "1")
        cfg["genre_page_end"]         = _get("page_end", "1")

        cfg["wattpad_url"]            = _get("entry_wattpad_url")
        cfg["wattpad_chap_start"]     = _get("wattpad_chap_start", "1")
        cfg["wattpad_chap_end"]       = _get("wattpad_chap_end", "0")
        cfg["wattpad_proxy"]          = _get("entry_wattpad_proxy")

        raw_cookie = _get("entry_wattpad_cookie", "")
        if raw_cookie:
            self._keyring_set_cookie(raw_cookie)
        cfg["wattpad_cookie_saved"] = bool(raw_cookie)

        cfg["copy_genre_url"]         = _get("entry_copy_genre_url")
        cfg["copy_page_start"]        = _get("copy_page_start", "1")
        cfg["copy_page_end"]          = _get("copy_page_end", "1")
        cfg["copy_dest"]              = _get("entry_copy_dest")
        cfg["copy_src"]               = _get("entry_copy_src")
        cfg["copy_mode_copy"]         = _get("copy_mode_var", True)

        try:
            CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:
            logging.warning(f"Không ghi được config: {exc}")

    def _restore_config(self) -> None:
        cfg = self._config
        if not cfg:
            return

        def _set_entry(widget_name: str, key: str) -> None:
            w = getattr(self, widget_name, None)
            if w is None or key not in cfg:
                return
            val = cfg[key]
            if isinstance(w, ctk.CTkEntry):
                w.delete(0, "end")
                w.insert(0, str(val))
            elif isinstance(w, ctk.BooleanVar):
                w.set(bool(val))
            elif isinstance(w, ctk.StringVar):
                w.set(str(val))

        _set_entry("entry_path",             "output_path")
        _set_entry("headless_var",           "headless")
        _set_entry("overwrite_var",          "overwrite")
        _set_entry("completed_only_var",     "completed_only")

        _set_entry("entry_combined_url",     "combined_url")
        _set_entry("source_option_var",      "source_option")
        _set_entry("download_mode_var",      "download_mode")
        _set_entry("page_start",             "genre_page_start")
        _set_entry("page_end",               "genre_page_end")

        _set_entry("entry_wattpad_url",      "wattpad_url")
        _set_entry("wattpad_chap_start",     "wattpad_chap_start")
        _set_entry("wattpad_chap_end",       "wattpad_chap_end")
        _set_entry("entry_wattpad_proxy",    "wattpad_proxy")

        if cfg.get("wattpad_cookie_saved"):
            stored = self._keyring_get_cookie()
            if stored:
                w = getattr(self, "entry_wattpad_cookie", None)
                if w:
                    w.delete(0, "end")
                    w.insert(0, stored)

        _set_entry("entry_copy_genre_url",   "copy_genre_url")
        _set_entry("copy_page_start",        "copy_page_start")
        _set_entry("copy_page_end",          "copy_page_end")
        _set_entry("copy_dest",              "copy_dest")
        _set_entry("copy_src",               "copy_src")
        _set_entry("copy_mode_var",          "copy_mode_copy")

    def _ensure_selectors_file(self) -> None:
        if not SELECTORS_FILE.exists():
            try:
                SELECTORS_FILE.write_text(
                    json.dumps(DEFAULT_SELECTORS, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                self.log(f"📝 Đã tạo file selector: {SELECTORS_FILE.name}")
            except Exception as exc:
                logging.warning(f"Không tạo được selector file: {exc}")

    def _load_selectors(self) -> Dict[str, Any]:
        if not SELECTORS_FILE.exists():
            return DEFAULT_SELECTORS
        try:
            loaded = json.loads(SELECTORS_FILE.read_text(encoding="utf-8"))
            merged: Dict[str, Any] = {}
            for site, defaults in DEFAULT_SELECTORS.items():
                if isinstance(defaults, dict):
                    merged[site] = {**defaults, **(loaded.get(site) or {})}
                else:
                    merged[site] = loaded.get(site, defaults)
            return merged
        except Exception as exc:
            logging.warning(f"Không đọc được selector file ({exc}), dùng default.")
            return DEFAULT_SELECTORS

    def _sel(self, site: str, key: str) -> Any:
        return (self._selectors.get(site) or {}).get(key, "")

    def _check_keyring(self) -> bool:
        try:
            import keyring  # noqa: F401
            keyring.set_password(self._KEYRING_SERVICE, "__test__", "ok")
            val = keyring.get_password(self._KEYRING_SERVICE, "__test__")
            keyring.delete_password(self._KEYRING_SERVICE, "__test__")
            return val == "ok"
        except Exception:
            return False

    def _keyring_set_cookie(self, cookie: str) -> None:
        try:
            import keyring
            keyring.set_password(self._KEYRING_SERVICE, self._KEYRING_USER, cookie)
        except Exception:
            import base64
            obfuscated = base64.b64encode(cookie.encode()).decode()
            fallback_file = BASE_PATH / ".wattpad_cookie.b64"
            try:
                fallback_file.write_text(obfuscated, encoding="utf-8")
            except Exception as exc:
                logging.warning(f"Không lưu được cookie: {exc}")

    def _keyring_get_cookie(self) -> str:
        try:
            import keyring
            val = keyring.get_password(self._KEYRING_SERVICE, self._KEYRING_USER)
            if val:
                return val
        except Exception:
            pass
        import base64
        fallback_file = BASE_PATH / ".wattpad_cookie.b64"
        try:
            if fallback_file.exists():
                return base64.b64decode(fallback_file.read_text(encoding="utf-8").strip()).decode()
        except Exception:
            pass
        return ""
