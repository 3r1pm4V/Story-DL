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


class OrchestratorMixin:
    def run_process(self, mode: str, run_gen: int = 0) -> None:
        self.is_running = True
        self.log("🚀 Bắt đầu quá trình...")
        self.after(0, lambda: self.tabview.set("📋 Activity Logs"))
        
        # Khởi tạo trước để tránh NameError trong khối finally nếu hàm return sớm
        khosachmnd_executor: Optional[concurrent.futures.ThreadPoolExecutor] = None
        khosachmnd_futures: List[concurrent.futures.Future] = []
        truyenfull_executor: Optional[concurrent.futures.ThreadPoolExecutor] = None
        truyenfull_futures: List[concurrent.futures.Future] = []

        try:
            dest_dir = Path(self.entry_path.get())
            dest_dir.mkdir(parents=True, exist_ok=True)

            self.log("📂 Đang quét cache thư mục đầu ra (bao gồm thư mục con)...")
            files_cache = {f.name.lower() for f in dest_dir.rglob("*.epub")}
            self.log(f"📊 Đã cache {len(files_cache)} file.")
            
            target_items = []
            if mode == "genre":
                base_genre = getattr(self, 'entry_genre_url', getattr(self, 'entry_combined_url', None)).get().strip()
                try:
                    start = int(self.page_start.get())
                    end = int(self.page_end.get())
                except Exception:
                    start, end = 1, 1
                
                is_trichtinhlau = "trichtinhlau.com" in base_genre
                is_monkeyd = "monkeydd.com" in base_genre
                is_khosachmnd = "khosach.mnd.vn" in base_genre
                is_truyenfull = "truyenfull" in base_genre
                is_metruyenchu = "metruyenchu.com" in base_genre or "metruyencv.com" in base_genre
                is_tangthuvien = "tangthuvien.vn" in base_genre
                
                for p in range(start, end + 1):
                    if not self.is_running: break
                    if is_trichtinhlau or is_monkeyd or is_khosachmnd:
                        if p > 1:
                            connector = "&" if "?" in base_genre else "?"
                            url = f"{base_genre}{connector}page={p}"
                            if is_monkeyd:
                                url = url.replace("www.", "")
                        else:
                            url = base_genre
                    elif is_truyenfull or is_metruyenchu or is_tangthuvien:
                        clean_base = base_genre.rstrip("/")
                        url = clean_base if p == 1 else f"{clean_base}/trang-{p}/"
                    else:
                        clean_base = base_genre.replace(".html", "")
                        url = f"{clean_base}/{p}.html"
                    
                    target_items.extend(self.get_book_links_with_titles(url))
            elif mode == "monkeyd":
                url = getattr(self, 'entry_monkeyd_url', getattr(self, 'entry_combined_url', None)).get().strip()
                if not url: return self.log("❌ Enter a MonkeyD URL")
                if "/the-loai/" in url or "page=" in url:
                    try:
                        start = int(self.page_start.get())
                        end = int(self.page_end.get())
                    except Exception:
                        start, end = 1, 1
                    for p in range(start, end + 1):
                        if not self.is_running: break
                        if p > 1:
                            p_url = f"{url.split('?')[0]}?page={p}"
                            if "monkeydd.com" in p_url:
                                p_url = p_url.replace("www.", "")
                        else:
                            p_url = url
                        target_items.extend(self.get_book_links_with_titles(p_url))
                else: target_items = [{'url': url, 'title': '', 'author': ''}]
            elif mode == "hako":
                target_items = [{'url': getattr(self, 'entry_hako_url', getattr(self, 'entry_combined_url', None)).get().strip(), 'title': '', 'author': ''}]
            elif mode == "khosachmnd":
                url = getattr(self, 'entry_khosachmnd_url', getattr(self, 'entry_combined_url', None)).get().strip()
                if not url: return self.log("❌ Vui lòng nhập URL Kho Sách MND")
                if any(k in url for k in ["/categories/", "/category/", "/tag/"]):
                    try:
                        start = int(self.khosachmnd_page_start.get())
                        end = int(self.khosachmnd_page_end.get())
                    except Exception:
                        start, end = 1, 1
                    
                    for p in range(start, end + 1):
                        if not self.is_running: break
                        connector = "&" if "?" in url else "?"
                        p_url = f"{url}{connector}page={p}" if p > 1 else url
                        target_items.extend(self.get_book_links_with_titles(p_url))
                else:
                    target_items = [{'url': url, 'title': '', 'author': ''}]
            else:
                target_items = [{'url': getattr(self, 'entry_single_url', getattr(self, 'entry_combined_url', None)).get().strip(), 'title': '', 'author': ''}]

            seen_urls = set()
            unique_items = []
            for item in target_items:
                norm_u = self.normalize_url(item['url'])
                if norm_u and norm_u not in seen_urls:
                    seen_urls.add(norm_u)
                    unique_items.append(item)
            
            if not self.overwrite_var.get():
                initial_count = len(unique_items)
                filtered_items = []
                for item in unique_items:
                    norm_u = self.normalize_url(item['url'])
                    in_history = norm_u in self.downloaded_urls
                    
                    if in_history:
                        pre_t = item.get('title', '')
                        if not pre_t:
                            book_id = item['url'].rstrip("/").split("/")[-1].replace(".html", "")
                            pre_t = book_id
                        
                        file_exists_on_disk = self.is_story_already_downloaded(
                            item['url'], dest_dir, pre_t, cache=files_cache
                        )
                        if not file_exists_on_disk:
                            self.log(f"⚠️ URL có trong lịch sử nhưng mất file trên ổ đĩa, tiến hành tải lại: {pre_t}")
                            filtered_items.append(item)
                        else:
                            continue
                    else:
                        filtered_items.append(item)

                skipped = initial_count - len(filtered_items)
                unique_items = filtered_items
                if skipped > 0:
                    self.log(f"♻️ Tự động lọc: Bỏ qua {skipped} truyện đã tải (theo lịch sử và còn file).")

            total = len(unique_items)
            if total == 0:
                self.log("✨ Không có truyện mới nào cần tải.")
                return

            self.log(f"📋 Thực tế cần xử lý: {total} truyện.")

            khosachmnd_executor = concurrent.futures.ThreadPoolExecutor(max_workers=MAX_CONCURRENT_DOWNLOADS)
            truyenfull_executor = concurrent.futures.ThreadPoolExecutor(max_workers=MAX_CONCURRENT_DOWNLOADS)

            for i, item in enumerate(unique_items, 1):
                if not self.is_running: break
                
                link = item['url']
                pre_title = item.get('title', '')
                pre_author = item.get('author', '')
                self.progress.set(i / total)
                
                domain = urlparse(link).netloc.lower()
                if "khosach.mnd.vn" in domain:
                    khosachmnd_futures.append(khosachmnd_executor.submit(
                        self.process_khosachmnd_story, link, i, total, dest_dir, files_cache, pre_title, pre_author
                    ))
                    continue
                elif "trichtinhlau.com" in domain:
                    self.process_trichtinhlau_story(link, i, total, dest_dir)
                    continue
                elif "monkeydd.com" in domain or "monkeyd.net.vn" in domain:
                    if not self.overwrite_var.get() and self.normalize_url(link) in self.downloaded_urls:
                        continue

                    driver = self.get_valid_driver()
                    driver.get(link)
                    time.sleep(1)
                    if not self.wait_for_cloudflare(): continue
                    
                    m_genres = self.extract_monkeyd_genres()
                    m_genres_lower = [sg.lower() for sg in m_genres]
                    
                    if any("đam mỹ" in g for g in m_genres_lower):
                        self.log(f"[{i}/{total}] Bỏ qua: Phát hiện Đam mỹ (MonkeyD).")
                        continue

                    selected = [g for g, v in self.monkeyd_genre_checkboxes.items() if v.get()]
                    if selected:
                        has_match = any(g in m_genres_lower for g in selected)
                        if (self.monkeyd_filter_mode.get() == "include" and not has_match) or \
                           (self.monkeyd_filter_mode.get() == "exclude" and has_match):
                            self.log(f"[{i}/{total}] Bỏ qua: Thể loại không khớp.")
                            continue
                    
                    if self.completed_only_var.get() and not self.is_monkeyd_completed():
                        self.log(f"[{i}/{total}] Bỏ qua: Chưa hoàn thành.")
                        continue
                        
                    self.process_monkeyd_story(link, i, total, dest_dir, cache=files_cache)
                    continue
                elif any(d in domain for d in ["docln.net", "docln.sbs", "ln.hako.vn"]):
                    self.process_hako_story(link, i, total, dest_dir, cache=files_cache)
                    continue
                elif "truyenfull.live" in domain or "truyenfull.vn" in domain:
                    truyenfull_futures.append(truyenfull_executor.submit(
                        self.process_truyenfull_story, link, i, total, dest_dir, files_cache
                    ))
                    continue
                elif "metruyenchu.com" in domain or "metruyencv.com" in domain:
                    self.process_metruyenchu_story(link, i, total, dest_dir, cache=files_cache)
                    continue
                elif "tangthuvien.vn" in domain:
                    self.process_tangthuvien_story(link, i, total, dest_dir, cache=files_cache)
                    continue

                dtv_title, dtv_author = self.get_dtv_story_info(link)
                
                if dtv_title:
                    if dtv_author:
                        clean_author = re.sub(r'^(Tác giả|Author):\s*', '', dtv_author, flags=re.IGNORECASE).strip()
                        formatted_book_name = f"{dtv_title} - {clean_author}"
                    else:
                        formatted_book_name = dtv_title
                else:
                    raw_slug = link.rstrip("/").split("/")[-1].replace(".html", "")
                    formatted_book_name = unquote(raw_slug)

                safe_book_name = INVALID_FS_CHARS_RE.sub('_', formatted_book_name).strip()

                if not self.overwrite_var.get() and self.is_story_already_downloaded(link, dest_dir, safe_book_name, cache=files_cache):
                    self.log(f"[{i}/{total}] Bỏ qua: {safe_book_name} (File đã có)")
                    self.save_history(link, safe_book_name)
                    continue

                self.log(f"[{i}/{total}] Đang xử lý: {safe_book_name}")

                if not self.check_book_filters(link):
                    continue
                
                epub_url = self.get_epub_link(link)
                
                if epub_url:
                    self.queue_add(link)
                    actual_filename = self.download_general(epub_url, dest_dir, safe_book_name)
                    if actual_filename:
                        self.save_history(link, actual_filename)
                        self.queue_remove(link)
                else:
                    self.log(f"   - ⚠️ Không tìm thấy link EPUB")
                
                time.sleep(random.uniform(0.3, 0.8))
                
        except Exception as e:
            self.log(f"❌ LỖI: {str(e)[:100]}")
        finally:
            pending = [f for f in khosachmnd_futures if not f.done()]
            pending += [f for f in truyenfull_futures if not f.done()]
            if pending:
                self.log(f"⏳ Đang chờ {len(pending)} tải song song hoàn tất...")

            for f in khosachmnd_futures:
                try:
                    f.result()
                except Exception as exc:
                    self.log(f"   ❌ Lỗi luồng tải Kho Sách MND: {str(exc)[:100]}")
            if khosachmnd_executor is not None:
                khosachmnd_executor.shutdown(wait=True)

            for f in truyenfull_futures:
                try:
                    f.result()
                except Exception as exc:
                    self.log(f"   ❌ Lỗi luồng tải Truyện Full: {str(exc)[:100]}")
            if truyenfull_executor is not None:
                truyenfull_executor.shutdown(wait=True)

            self.log("🧹 Đang đóng trình duyệt...")
            if self.driver:
                try: 
                    d = self.driver
                    self.driver = None 
                    d.quit()
                except Exception:
                    pass
            self._finish_run(run_gen)
            self.progress.set(1)
            self.log("🏁 Hoàn tất.")

    def start_thread(self, mode: str) -> None:
        if self.is_running:
            self.log("⚠️ Đang có tác vụ chạy. Nhấn STOP trước.")
            return
        self._save_config()
        self._run_generation += 1
        my_gen = self._run_generation
        if mode == "genre_copy":
            threading.Thread(target=self._run_genre_copy_wrapper, args=(my_gen,), daemon=True).start()
        elif mode == "wattpad":
            threading.Thread(target=self._run_wattpad_wrapper, args=(my_gen,), daemon=True).start()
        else:
            threading.Thread(target=self.run_process, args=(mode, my_gen), daemon=True).start()

    def _finish_run(self, my_gen: int) -> None:
        if my_gen == self._run_generation:
            self.is_running = False

    def _run_wattpad_wrapper(self, my_gen: int = 0) -> None:
        raw_url = self.entry_wattpad_url.get().strip()
        if not raw_url:
            self.log("❌ [Wattpad] Vui lòng nhập URL truyện.")
            return

        self.is_running = True
        self.after(0, self.progress.set, 0)
        self.after(0, lambda: self.tabview.set("📋 Activity Logs"))
        self.log("🚀 [Wattpad] Bắt đầu tải (không cần browser)...")

        try:
            dest_dir = Path(self.entry_path.get())
            dest_dir.mkdir(parents=True, exist_ok=True)
            self.process_wattpad_story(raw_url, dest_dir)
        except Exception as exc:
            self.log(f"❌ [Wattpad] Lỗi không mong muốn: {str(exc)[:120]}")
        finally:
            self._finish_run(my_gen)
            self.after(0, self.progress.set, 1)
            self.log("🏁 [Wattpad] Kết thúc.")

    def _run_genre_copy_wrapper(self, my_gen: int = 0) -> None:
        self.is_running = True
        self.after(0, self.progress.set, 0)
        self.after(0, lambda: self.tabview.set("📋 Activity Logs"))
        self.log("🚀 [Genre Copy] Bắt đầu...")
        try:
            self.run_genre_copy()
        except Exception as exc:
            self.log(f"❌ [Genre Copy] Lỗi không mong muốn: {str(exc)[:100]}")
        finally:
            if self.driver:
                try:
                    d = self.driver
                    self.driver = None
                    d.quit()
                except Exception:
                    pass
            self._finish_run(my_gen)
            self.after(0, self.progress.set, 1)

    def stop_process(self) -> None:
        self._stop_event.set()
        self.log("⏹ Đang yêu cầu dừng...")

    def check_book_filters(self, book_url) -> bool:
        try:
            html_content = ""
            try:
                resp = self.http_session.get(book_url, timeout=(5, 10))
                if resp.status_code == 200 and "cloudflare" not in resp.text.lower():
                    html_content = resp.text
            except Exception:
                pass

            if not html_content:
                driver = self.get_valid_driver()
                if self.normalize_url(driver.current_url) != self.normalize_url(book_url):
                    driver.get(book_url)
                    if not self.wait_for_cloudflare(): return False
                html_content = driver.page_source

            soup = BeautifulSoup(html_content, "html.parser")
            
            genre_texts = []
            for row in soup.select("table tr, .thongtin-sach tr"):
                row_text = row.get_text().lower()
                if any(k in row_text for k in ["thể loại", "từ khóa", "tags"]):
                    genre_texts.append(row_text)

            for tag in soup.select(".thongtin-sach a, table a, .tags a"):
                genre_texts.append(tag.get_text().lower())

            combined_genre_info = " ".join(genre_texts)

            if "đam mỹ" in combined_genre_info or "dam my" in combined_genre_info:
                self.log(f"   - Bỏ qua: Thể loại/Từ khóa chứa 'Đam mỹ'.")
                return False

            if self.completed_only_var.get():
                is_completed = False
                status_text = ""
                
                for row in soup.select("table tr, .thongtin-sach tr"):
                    row_text = row.get_text().lower()
                    if "tình trạng" in row_text or "trạng thái" in row_text:
                        status_text = row_text
                        break

                info_box = soup.select_one(".thongtin-sach")
                if "hoàn thành" in status_text or (info_box and "hoàn thành" in info_box.get_text().lower()):
                    is_completed = True
                
                if not is_completed:
                    self.log(f"   - Bỏ qua: Truyện chưa hoàn thành.")
                    return False

            return True
        except Exception as e:
            self.log(f"   - Lỗi lọc truyện: {str(e)[:50]}")
            return True

    def get_book_links(self, genre_url):
        self.log(f"Quét trang: {genre_url}")
        
        is_trichtinhlau = "trichtinhlau.com" in genre_url
        is_khosachmnd = "khosach.mnd.vn" in genre_url
        is_truyenfull = "truyenfull" in genre_url
        
        try:
            if is_khosachmnd:
                _, items = self._get_khosachmnd_genre_total_and_links(genre_url)
                return [item['url'] for item in items if item.get('url')]
            elif is_truyenfull:
                items = self._get_truyenfull_genre_links_with_titles(genre_url)
                return [item['url'] for item in items if item.get('url')]
            
            if "dtv-ebook.com.vn" in genre_url:
                try:
                    resp = self.http_session.get(genre_url, timeout=(5, 10))
                    if resp.status_code == 200 and "cloudflare" not in resp.text.lower():
                        soup = BeautifulSoup(resp.content, "html.parser")
                        links = []
                        for a in soup.select("li.itemtruyen a, h2.tensanpham a, li.itemtruyen h2 a"):
                            href = a.get("href")
                            if href and re.search(r'_\d+\.html', href):
                                if "/the-loai/" not in href and "/1.html" not in href:
                                    full_u = urljoin(BASE_URL, href.split('?')[0])
                                    links.append(full_u)
                        unique_links = list(set(links))
                        if unique_links:
                            self.log(f"   ✅ [Fast Request] Tìm thấy {len(unique_links)} truyện ở trang này.")
                            return unique_links
                except Exception as req_err:
                    self.log(f"   ⚠️ Lỗi quét nhanh: {str(req_err)[:50]}")

            if not self.is_running: return []
            driver = self.get_valid_driver()
            try:
                driver.get(genre_url)
            except Exception as e:
                self.log(f"⚠️ Lỗi truy cập trang: {str(e)[:50]}")
                return []
                
            if not self.wait_for_cloudflare(): return []
            links = []

            if "monkeydd.com" in genre_url:
                try:
                    WebDriverWait(driver, 5).until(
                        EC.presence_of_element_located((By.CSS_SELECTOR, ".page-content"))
                    )
                except Exception:
                    pass
            else:
                time.sleep(1)

            if is_trichtinhlau:
                try:
                    selectors = [
                        "article.col-6 a[href*='/xem-truyen/']",
                        ".book-info h3 a[href*='/xem-truyen/']",
                        "a.book-item-name[href*='/xem-truyen/']",
                        ".truyen-item a[href*='/xem-truyen/']"
                    ]
                    for sel in selectors:
                        elements = driver.find_elements(By.CSS_SELECTOR, sel)
                        for e in elements:
                            url = e.get_attribute("href")
                            if url: links.append(url)
                except Exception as e:
                    self.log(f"   ⚠️ Lỗi tìm link Trích Tinh Lâu: {str(e)[:50]}")
            elif "monkeydd.com" in genre_url:
                try:
                    MONKEYD_BLACKLIST = (
                        "/the-loai/", "/nhom-dich/", "/chuong-",
                        "/login", "/tao-tai-khoan", "/truyen-moi",
                        "/truyen-hoan-thanh", "/truyen-sang-tac",
                        "/danh-sach-nhom-dich", "/tim-kiem",
                    )
                    def _is_story_url(href: str) -> bool:
                        if not href or not href.startswith("http"): return False
                        if any(x in href for x in MONKEYD_BLACKLIST): return False
                        if "monkeydd.com" not in href: return False
                        path = href.split("monkeydd.com", 1)[-1].split("?")[0].rstrip("/")
                        parts = [p for p in path.split("/") if p]
                        return len(parts) == 1 and parts[0].endswith(".html")

                    story_container = None
                    try:
                        story_container = driver.find_element(
                            By.CSS_SELECTOR,
                            ".page-content > div:nth-child(1) > div:nth-child(5) > div:nth-child(1)"
                        )
                    except Exception:
                        pass

                    if story_container:
                        for a in story_container.find_elements(By.TAG_NAME, "a"):
                            h = a.get_attribute("href")
                            if _is_story_url(h):
                                links.append(h)

                    if not links:
                        try:
                            page_content = driver.find_element(By.CSS_SELECTOR, ".page-content")
                            for a in page_content.find_elements(By.TAG_NAME, "a"):
                                h = a.get_attribute("href")
                                if _is_story_url(h):
                                    links.append(h)
                        except Exception:
                            pass

                    if not links:
                        for l in driver.find_elements(By.CSS_SELECTOR, "a[href$='.html']"):
                            h = l.get_attribute("href")
                            if _is_story_url(h):
                                links.append(h)
                except Exception:
                    pass
            else:
                try:
                    containers = driver.find_elements(By.CSS_SELECTOR, "li.itemtruyen, .itemtruyen, h2.tensanpham")
                except Exception:
                    containers = []
                
                for container in containers:
                    try:
                        a_tags = container.find_elements(By.TAG_NAME, "a")
                        for a in a_tags:
                            h = a.get_attribute("href")
                            if h and re.search(r'_\d+\.html', h):
                                if "/the-loai/" not in h and "/1.html" not in h:
                                    links.append(h.split('?')[0])
                    except Exception:
                        continue

            unique_links = list(set(links))
            if unique_links:
                self.log(f"   ✅ Tìm thấy {len(unique_links)} truyện ở trang này.")
                return unique_links
            
            return []
            
        except Exception as e:
            self.log(f"   ❌ Lỗi quét trang: {str(e)[:50]}")
            return []

    def get_epub_link(self, book_url: str) -> Optional[str]:
        html_content = ""
        
        try:
            resp = self.http_session.get(book_url, timeout=(5, 10))
            if resp.status_code == 200 and "cloudflare" not in resp.text.lower():
                html_content = resp.text
        except Exception:
            pass

        if not html_content:
            try:
                driver = self.get_valid_driver()
                if self.normalize_url(driver.current_url) != self.normalize_url(book_url):
                    driver.get(book_url)
                    time.sleep(1)
                    if not self.wait_for_cloudflare(): return None
                
                try:
                    tabs = driver.find_elements(By.CSS_SELECTOR, "ul.nav-tabs > li > a")
                    for t_btn in tabs:
                        if any(x in t_btn.text.upper() for x in ["DOWNLOAD", "TẢI VỀ", "TẢI TRUYỆN"]):
                            driver.execute_script("arguments[0].click();", t_btn)
                            time.sleep(0.8)
                            break
                except Exception:
                    pass
                html_content = driver.page_source
            except Exception as e:
                self.log(f"   - Lỗi tìm link EPUB: {str(e)[:50]}")
                return None

        try:
            soup = BeautifulSoup(html_content, "html.parser")
            candidates = []

            for a in soup.find_all("a", href=True):
                href = a["href"].strip()
                if not href or href.startswith("javascript:"):
                    continue

                text_upper = a.get_text().upper()
                h_upper = href.upper()
                
                parent_td_text = a.find_parent("td").get_text().upper() if a.find_parent("td") else ""
                is_epub = ("EPUB" in text_upper) or (".EPUB" in h_upper) or ("EPUB" in parent_td_text)

                if not is_epub and not any(cloud in h_upper for cloud in ["DRIVE.GOOGLE", "DOCS.GOOGLE", "BOX.COM", "MEDIAFIRE.COM"]):
                    continue

                score = 0
                if "DRIVE.GOOGLE" in h_upper or "DOCS.GOOGLE" in h_upper:
                    score = 100
                elif "BOX.COM" in h_upper:
                    score = 90
                elif "MEDIAFIRE.COM" in h_upper:
                    score = 80
                elif "DTV-EBOOK.COM.VN" in h_upper or href.startswith("/"):
                    if ".epub" in h_upper or "download" in h_upper:
                        score = 40
                    else:
                        continue
                else:
                    score = 50

                if "EPUB" in text_upper:
                    score += 5

                full_url = urljoin(BASE_URL, href)
                candidates.append((score, full_url))

            if candidates:
                candidates.sort(key=lambda x: x[0], reverse=True)
                return candidates[0][1]

        except Exception as e:
            self.log(f"   - Lỗi parse link EPUB: {str(e)[:50]}")

        return None

    def get_book_links_with_titles(self, genre_url: str) -> List[Dict[str, str]]:
        if "khosach.mnd.vn" in genre_url:
            _, items = self._get_khosachmnd_genre_total_and_links(genre_url)
            return items
        elif "truyenfull.live" in genre_url or "truyenfull.vn" in genre_url:
            return self._get_truyenfull_genre_links_with_titles(genre_url)
        
        urls = self.get_book_links(genre_url)
        return [{'url': u, 'title': '', 'author': ''} for u in urls]

    def _wdwait(self) -> int:
        return int(self._selectors.get("webdriver_wait_timeout", 4))
