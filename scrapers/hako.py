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


class HakoMixin:
    def process_hako_story(self, url, idx, total, dest_dir, cache=None):
        try:
            driver = self.get_valid_driver()
            driver.get(url)
            time.sleep(2)
            if not self.wait_for_cloudflare(): return

            self.log(f"[{idx}/{total}] Hako: {url}")
            story_title = ""
            try:
                story_title = driver.find_element(By.CSS_SELECTOR, "h1.series-name, .series-name, h1").text.strip()
                story_name = INVALID_FS_CHARS_RE.sub('', story_title)
            except Exception:
                story_name_raw = url.split('/')[-1].replace('.html', '').replace('-', ' ').title()
                story_name = INVALID_FS_CHARS_RE.sub('', story_name_raw)

            if not self.overwrite_var.get() and self.check_epub_exists(dest_dir, story_name, cache):
                self.log(f"[{idx}/{total}] Bỏ qua: {story_name} (Đã có file)")
                self.save_history(url)
                return

            try:
                genres_elements = driver.find_elements(By.CSS_SELECTOR, ".series-gernes a, .genre a, a[href*='the-loai']")
                genres = [g.text.strip().lower() for g in genres_elements if g.text.strip()]
                if any("đam mỹ" in g for g in genres):
                    self.log(f"[{idx}/{total}] Bỏ qua: Thể loại Đam mỹ (Hako).")
                    return
            except Exception:
                pass

            cover_data = None
            try:
                img_selectors = [".series-cover img", ".novel-cover img", ".cover img", "img[src*='series']"]
                cover_url = None
                for sel in img_selectors:
                    try:
                        img_el = driver.find_element(By.CSS_SELECTOR, sel)
                        cover_url = img_el.get_attribute("src")
                        if cover_url: break
                    except Exception:
                        continue
                if cover_url:
                    if cover_url.startswith("//"): cover_url = "https:" + cover_url
                    resp = self.http_session.get(cover_url, timeout=(5, 15))
                    if resp.status_code == 200: cover_data = resp.content
            except Exception:
                pass

            self.log("   📑 Đang trích xuất danh sách chương Hako...")
            
            driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
            time.sleep(1)

            try:
                see_more_buttons = driver.find_elements(By.CSS_SELECTOR, ".see_more, .see-more, .mobile-more")
                for btn in see_more_buttons:
                    if btn.is_displayed():
                        driver.execute_script("arguments[0].click();", btn)
                        time.sleep(0.5)
            except Exception:
                pass

            chapter_links = []
            processed_urls = set()
            
            chapters_elements = driver.find_elements(By.CSS_SELECTOR, "a.chapter-name, .list-chapters a[href*='/c'], a[href*='/chuong-']")
            for link in chapters_elements:
                try:
                    c_url = link.get_attribute("href")
                    if c_url and c_url not in processed_urls and any(kw in c_url.lower() for kw in ['chuong', 'chapter', '/c']):
                        c_title = link.text.strip() or f"Chương {len(chapter_links) + 1}"
                        chapter_links.append((c_title, c_url))
                        processed_urls.add(c_url)
                except Exception:
                    continue

            if not chapter_links:
                return self.log(f"   - ⚠️ Không tìm thấy chương nào")

            self.log(f"   - Tìm thấy {len(chapter_links)} chương. Đang cào nội dung...")
            
            chapters_data = []
            self.queue_add(url)
            for i, (c_title, c_url) in enumerate(chapter_links, 1):
                if not self.is_running: break
                
                driver.get(c_url)
                time.sleep(random.uniform(1.5, 2.5))
                if not self.wait_for_cloudflare(): continue
                
                try:
                    content_elem = None
                    for selector in ['#chapter-content', '.chapter-content', '.content']:
                        try:
                            content_elem = driver.find_element(By.CSS_SELECTOR, selector)
                            if content_elem: break
                        except Exception:
                            continue
                    
                    if content_elem:
                        try:
                            driver.execute_script("""
                                document.querySelectorAll('h6.title-item, a[href*="shopee.vn"], .ads-container, script, ins').forEach(el => el.remove());
                            """)
                        except Exception:
                            pass
                        
                        html_content = content_elem.get_attribute('innerHTML')
                        chapters_data.append((c_title, html_content))
                    else:
                        chapters_data.append((c_title, "[Không tìm thấy nội dung]"))
                except Exception:
                    chapters_data.append((c_title, "[Lỗi cào nội dung]"))
                
                if i % 10 == 0 or i == len(chapter_links): self.log(f"   ↳ {i}/{len(chapter_links)}...")
                self.progress.set(((idx - 1) / total) + ((i / len(chapter_links)) * (1 / total)))

            if chapters_data:
                if not self.is_running:
                    self.log(f"⏹ Đã dừng — '{story_name}' vẫn còn trong queue.txt để tải lại sau.")
                else:
                    self.create_epub(story_name, chapters_data, dest_dir, cover_data)
                    self.save_history(url)
                    self.queue_remove(url)
                    self.log(f"   ✅ Hoàn thành: {story_name}")

        except Exception as e:
            self.log(f"   - ❌ Lỗi Hako: {str(e)[:50]}")
