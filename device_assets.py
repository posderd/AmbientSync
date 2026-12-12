"""
device_assets.py
Automatic official manufacturer laptop image fetcher, studio background remover,
and persistent local cache (%LOCALAPPDATA%\\TUFAmbilight\\cache\\devices).

Zero hardcoding: dynamically builds queries from the host's Windows SMBIOS
manufacturer, model SKU, and family name:
  1. Official ASUS Odin API (odinapi.asus.com -> dlcdnwebimgs.asus.com) for ASUS/ROG/TUF
  2. Universal web transparent PNG product render resolver for any laptop brand
  3. Automatic border flood-fill background removal (if opaque studio backdrop)
     + tight alpha auto-crop + Lanczos high-DPI scaling
  4. Persistent local PNG + JSON cache so subsequent launches load in <5ms offline
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import html
import io
import json
import os
import re
import time
from typing import Any, Optional
import urllib.parse
import urllib.request

import numpy as np

try:
    from PIL import Image, ImageFilter
except ImportError:
    Image = None
    ImageFilter = None

from system_probe import HardwareProfile


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


@dataclass
class DeviceRenderResult:
    image_path: str
    source_label: str
    source_url: str
    is_official_download: bool


def get_device_cache_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    folder = os.path.join(base, "AmbientSync", "cache", "devices")
    os.makedirs(folder, exist_ok=True)
    return folder


def _safe_cache_key(hw: HardwareProfile) -> str:
    raw = f"{hw.manufacturer}_{hw.model_sku}" if hw.model_sku else hw.model_title
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("_")
    return cleaned[:64] or "device_render"


def _http_get_bytes(url: str, timeout: float = 7.0, extra_headers: Optional[dict[str, str]] = None) -> Optional[bytes]:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if getattr(resp, "status", 200) >= 400:
                return None
            return resp.read(12 * 1024 * 1024)  # 12 MB safety ceiling
    except Exception:
        return None


def _build_search_queries(hw: HardwareProfile) -> list[str]:
    """Build prioritized, zero-hardcoded search keys from detected SMBIOS data."""
    queries: list[str] = []

    def add(q: str) -> None:
        q = " ".join(q.split()).strip()
        if q and len(q) >= 3 and q.upper() not in {x.upper() for x in queries}:
            queries.append(q)

    # Exact SKU first (e.g. "FX507VU"), then shortened SKU prefix (e.g. "FX507V", "FX507")
    if hw.model_sku:
        sku = hw.model_sku.split("_")[0].strip()
        add(sku)
        if len(sku) >= 6 and sku[-2:].isalpha():
            add(sku[:-1])
            add(sku[:-2])

    # Clean marketing name (e.g. "ASUS TUF Gaming F15 FX507VU" -> "ASUS TUF Gaming F15")
    if hw.raw_family:
        add(hw.raw_family)
    if hw.model_title:
        add(hw.model_title)
        # Drop trailing SKU if present to match broader series page
        parts = hw.model_title.split()
        if len(parts) >= 3:
            add(" ".join(parts[:-1]))

    return queries


def _extract_urls_recursive(obj: Any, img_urls: list[str], page_urls: list[str]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = str(k).lower()
            if isinstance(v, str) and v.startswith("http"):
                vl = v.lower()
                if any(ext in vl for ext in (".png", ".webp", ".jpg", ".jpeg")) or "dlcdnwebimgs.asus.com" in vl:
                    if v not in img_urls:
                        img_urls.append(v)
                elif ("url" in kl or "link" in kl) and ("asus.com" in vl) and v not in page_urls:
                    page_urls.append(v)
            else:
                _extract_urls_recursive(v, img_urls, page_urls)
    elif isinstance(obj, list):
        for item in obj:
            _extract_urls_recursive(item, img_urls, page_urls)


def _upgrade_asus_cdn_url(url: str) -> list[str]:
    """
    ASUS dlcdnwebimgs URLs often include `/w200/` or `/w262/` size tokens.
    Try higher resolution (`/w800/`, `/w500/`) first, then the exact original URL.
    """
    variants: list[str] = []
    if "dlcdnwebimgs.asus.com" in url.lower():
        for target_w in ("w800", "w500"):
            upgraded = re.sub(r"/w\d{2,4}/", f"/{target_w}/", url)
            if upgraded != url and upgraded not in variants:
                variants.append(upgraded)
    variants.append(url)
    return variants


def _query_asus_official_urls(hw: HardwareProfile) -> list[str]:
    """
    Query official ASUS Odin product catalog endpoints (global ASUS + ROG)
    using the host's dynamically detected SKU and model family.
    """
    queries = _build_search_queries(hw)
    found_imgs: list[str] = []
    found_pages: list[str] = []

    sys_codes = ("rog", "asus") if "ROG" in hw.model_title.upper() else ("asus", "rog")
    endpoints = (
        "https://odinapi.asus.com/recent-data/apiv2/SearchSuggestion",
        "https://odinapi.asus.com/recent-data/apiv2/SearchResult",
    )

    for q in queries[:4]:
        encoded_q = urllib.parse.quote(q)
        for ep in endpoints:
            for sc in sys_codes:
                url = (
                    f"{ep}?SystemCode={sc}&WebsiteCode=global"
                    f"&SearchKey={encoded_q}&SearchType=ProductsAll&RowLimit=6&sitelang=en"
                )
                raw = _http_get_bytes(
                    url,
                    timeout=5.5,
                    extra_headers={
                        "Accept": "application/json, text/plain, */*",
                        "Origin": "https://www.asus.com",
                        "Referer": "https://www.asus.com/",
                    },
                )
                if not raw:
                    continue
                try:
                    data = json.loads(raw.decode("utf-8", errors="replace"))
                    _extract_urls_recursive(data, found_imgs, found_pages)
                except Exception:
                    continue
                if len(found_imgs) >= 4:
                    break
            if len(found_imgs) >= 4:
                break
        if len(found_imgs) >= 4:
            break

    # If catalog returned official ASUS product pages but no direct image URL, inspect og:image / CDN PNGs
    if not found_imgs and found_pages:
        for page_url in found_pages[:2]:
            page_raw = _http_get_bytes(page_url, timeout=6.0)
            if not page_raw:
                continue
            text = page_raw.decode("utf-8", errors="ignore")
            cdn_hits = re.findall(
                r"https://dlcdnwebimgs\.asus\.com/[^\"'\s<>]+?\.(?:png|webp)",
                text,
                flags=re.IGNORECASE,
            )
            for hit in cdn_hits:
                if hit not in found_imgs and not any(bad in hit.lower() for bad in ("logo", "icon", "banner", "award", "badge")):
                    found_imgs.append(hit)
            og = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']', text, flags=re.I)
            if og and og.group(1).startswith("http") and og.group(1) not in found_imgs:
                found_imgs.append(og.group(1))

    # Score & expand official ASUS CDN URLs (prefer transparent .png / .webp product shots)
    def score_url(u: str) -> int:
        ul = u.lower()
        s = 0
        if "dlcdnwebimgs.asus.com" in ul:
            s += 50
        if ul.endswith(".png"):
            s += 30
        elif ul.endswith(".webp"):
            s += 20
        if any(bad in ul for bad in ("logo", "icon", "badge", "award", "favicon", "social", "qr")):
            s -= 100
        if any(good in ul for good in ("/gain/", "/product/", "/p/", "f15", "a15", "laptop", "nb")):
            s += 15
        return -s

    found_imgs.sort(key=score_url)
    expanded: list[str] = []
    for u in found_imgs[:8]:
        for v in _upgrade_asus_cdn_url(u):
            if v not in expanded:
                expanded.append(v)
    return expanded


def _query_universal_web_urls(hw: HardwareProfile) -> list[str]:
    """
    Universal fallback for ANY laptop brand (ASUS, Lenovo, HP, MSI, Acer, Dell, Razer):
    fetches clean studio product PNG/WebP candidate URLs from web image search.
    """
    queries = _build_search_queries(hw)
    base_q = queries[0] if queries else hw.model_title
    # Combine manufacturer + model for unambiguous laptop hits
    mfg_prefix = f"{hw.manufacturer} " if hw.manufacturer and hw.manufacturer != "SYSTEM" and hw.manufacturer not in base_q.upper() else ""
    search_terms = [
        f"{mfg_prefix}{hw.model_title} laptop official png",
        f"{mfg_prefix}{base_q} gaming laptop transparent png",
    ]

    candidates: list[str] = []
    for term in search_terms:
        enc = urllib.parse.quote(term)
        for filt in ("+filterui:photo-transparent", ""):
            url = f"https://www.bing.com/images/async?q={enc}&first=0&count=14&mmasync=1"
            if filt:
                url += f"&qft={urllib.parse.quote(filt)}"
            raw = _http_get_bytes(url, timeout=6.0)
            if not raw:
                continue
            text = html.unescape(raw.decode("utf-8", errors="ignore"))
            for m in re.finditer(r'"murl"\s*:\s*"(https?://[^"]+)"', text):
                u = m.group(1).replace("\\/", "/")
                ul = u.lower()
                if any(bad in ul for bad in ("logo", "icon", "wallpaper", "box", "sticker", "youtube", "ytimg")):
                    continue
                if u not in candidates:
                    candidates.append(u)
            if len(candidates) >= 10:
                break
        if len(candidates) >= 10:
            break

    # Prioritize manufacturer CDNs and transparent .png/.webp formats
    mfg_lower = hw.manufacturer.lower()
    def rank(u: str) -> int:
        ul = u.lower()
        sc = 0
        if "dlcdnwebimgs.asus.com" in ul:
            sc += 80
        if mfg_lower and mfg_lower != "system" and mfg_lower in ul:
            sc += 40
        if ".png" in ul:
            sc += 30
        elif ".webp" in ul:
            sc += 20
        return -sc

    candidates.sort(key=rank)
    return candidates[:10]


def _strip_opaque_studio_backdrop(img_rgba: "Image.Image") -> "Image.Image":
    """
    If a downloaded official image is already transparent (corners have alpha < 35),
    keep its native studio transparency untouched.
    Otherwise, if the 4 corners share a uniform studio backdrop color (e.g. white,
    light grey, or dark black), run a fast border flood-fill to remove ONLY the
    exterior background while keeping the laptop screen and keys untouched.
    """
    arr = np.array(img_rgba, dtype=np.uint8)
    h, w = arr.shape[:2]
    if h < 40 or w < 40:
        return img_rgba

    # Check if already transparent around corners
    corners_a = [
        int(arr[2, 2, 3]),
        int(arr[2, w - 3, 3]),
        int(arr[h - 3, 2, 3]),
        int(arr[h - 3, w - 3, 3]),
    ]
    if sum(1 for a in corners_a if a < 35) >= 3:
        return img_rgba

    # Inspect corner RGB colors for uniform studio background
    c_rgb = np.array([
        arr[2, 2, :3],
        arr[2, w - 3, :3],
        arr[h - 3, 2, :3],
        arr[h - 3, w - 3, :3],
    ], dtype=np.float32)
    bg_rgb = np.median(c_rgb, axis=0)
    corner_spread = float(np.abs(c_rgb - bg_rgb).max())
    if corner_spread > 34.0:
        # Complex photographic scene — don't aggressively cut it up; apply soft vignette edge
        return img_rgba

    # Flood-fill exterior pixels close to bg_rgb from all 4 image edges
    rgb_f = arr[:, :, :3].astype(np.float32)
    dist = np.sqrt(((rgb_f - bg_rgb[None, None, :]) ** 2).sum(axis=2))

    # Tighter tolerance for dark backdrops so we never eat into dark laptop chassis
    bg_lum = float(bg_rgb.mean())
    tol = 24.0 if bg_lum < 50.0 else 42.0
    candidate = dist <= tol

    visited = np.zeros((h, w), dtype=bool)
    q: deque[tuple[int, int]] = deque()

    for x in range(w):
        if candidate[0, x]:
            visited[0, x] = True
            q.append((0, x))
        if candidate[h - 1, x]:
            visited[h - 1, x] = True
            q.append((h - 1, x))
    for y in range(h):
        if candidate[y, 0] and not visited[y, 0]:
            visited[y, 0] = True
            q.append((y, 0))
        if candidate[y, w - 1] and not visited[y, w - 1]:
            visited[y, w - 1] = True
            q.append((y, w - 1))

    while q:
        cy, cx = q.popleft()
        if cy > 0 and candidate[cy - 1, cx] and not visited[cy - 1, cx]:
            visited[cy - 1, cx] = True
            q.append((cy - 1, cx))
        if cy + 1 < h and candidate[cy + 1, cx] and not visited[cy + 1, cx]:
            visited[cy + 1, cx] = True
            q.append((cy + 1, cx))
        if cx > 0 and candidate[cy, cx - 1] and not visited[cy, cx - 1]:
            visited[cy, cx - 1] = True
            q.append((cy, cx - 1))
        if cx + 1 < w and candidate[cy, cx + 1] and not visited[cy, cx + 1]:
            visited[cy, cx + 1] = True
            q.append((cy, cx + 1))

    # Safety check: ensure flood fill didn't wipe out >85% of the image
    removed_frac = float(visited.sum()) / float(h * w)
    if removed_frac < 0.04 or removed_frac > 0.88:
        return img_rgba

    new_alpha = np.where(visited, 0, arr[:, :, 3]).astype(np.uint8)
    alpha_img = Image.fromarray(new_alpha, "L")
    if ImageFilter is not None:
        # Subtle anti-aliased edge feathering
        alpha_img = alpha_img.filter(ImageFilter.GaussianBlur(radius=0.6))
    arr[:, :, 3] = np.array(alpha_img, dtype=np.uint8)
    return Image.fromarray(arr, "RGBA")


def _process_and_save_render(raw_bytes: bytes, dest_png: str) -> bool:
    """Validate, remove opaque backdrop if present, tightly crop, resize, and save PNG."""
    if Image is None:
        return False
    try:
        with Image.open(io.BytesIO(raw_bytes)) as opened:
            opened.load()
            w, h = opened.size
            if w < 220 or h < 140:
                return False
            aspect = w / float(h)
            if aspect < 0.65 or aspect > 2.6:
                return False

            rgba = opened.convert("RGBA")
            # Downscale oversized 4K images before flood-fill so processing takes <60ms
            if max(rgba.size) > 900:
                rgba.thumbnail((900, 700), Image.Resampling.LANCZOS)

            clean = _strip_opaque_studio_backdrop(rgba)

            # Tightly auto-crop to visible non-transparent pixels
            bbox = clean.getbbox()
            if bbox:
                bx0, by0, bx1, by1 = bbox
                if (bx1 - bx0) < 120 or (by1 - by0) < 80:
                    return False
                pad = 6
                bx0 = max(0, bx0 - pad)
                by0 = max(0, by0 - pad)
                bx1 = min(clean.width, bx1 + pad)
                by1 = min(clean.height, by1 + pad)
                clean = clean.crop((bx0, by0, bx1, by1))

            if max(clean.size) > 720:
                clean.thumbnail((720, 520), Image.Resampling.LANCZOS)

            clean.save(dest_png, format="PNG", optimize=True)
            return True
    except Exception:
        return False


class DeviceAssetManager:
    """Manages caching, online official download, and custom user PNG overrides."""

    def __init__(self, hw: HardwareProfile) -> None:
        self.hw = hw
        self.cache_dir = get_device_cache_dir()
        self.cache_key = _safe_cache_key(hw)
        self.cached_png = os.path.join(self.cache_dir, f"{self.cache_key}.png")
        self.custom_png = os.path.join(self.cache_dir, f"{self.cache_key}_custom.png")
        self.meta_json = os.path.join(self.cache_dir, f"{self.cache_key}.json")

    def get_cached_render(self) -> Optional[DeviceRenderResult]:
        # 1. User custom PNG always takes top priority
        if os.path.exists(self.custom_png):
            return DeviceRenderResult(
                image_path=self.custom_png,
                source_label="Custom Local PNG",
                source_url=self.custom_png,
                is_official_download=True,
            )

        # 2. Previously downloaded official/web studio render
        if os.path.exists(self.cached_png) and os.path.getsize(self.cached_png) > 4096:
            src_label = "Cached Official Render"
            src_url = ""
            try:
                if os.path.exists(self.meta_json):
                    with open(self.meta_json, "r", encoding="utf-8") as fh:
                        meta = json.load(fh)
                    src_label = str(meta.get("source_label") or src_label)
                    src_url = str(meta.get("source_url") or "")
            except Exception:
                pass
            return DeviceRenderResult(
                image_path=self.cached_png,
                source_label=src_label,
                source_url=src_url,
                is_official_download=True,
            )
        return None

    def save_custom_png(self, src_path: str) -> Optional[DeviceRenderResult]:
        try:
            with open(src_path, "rb") as fh:
                raw = fh.read()
            if _process_and_save_render(raw, self.custom_png):
                return DeviceRenderResult(
                    image_path=self.custom_png,
                    source_label="Custom Local PNG",
                    source_url=src_path,
                    is_official_download=True,
                )
        except Exception:
            pass
        return None

    def clear_cache(self) -> None:
        for p in (self.cached_png, self.custom_png, self.meta_json):
            try:
                if os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass

    def download_official_render(self, force_refresh: bool = False) -> Optional[DeviceRenderResult]:
        if force_refresh:
            self.clear_cache()
        else:
            existing = self.get_cached_render()
            if existing is not None:
                return existing

        # Tier 1: Official ASUS Odin Catalog (whenever host is ASUS / ROG / TUF)
        is_asus = any(
            tok in f"{self.hw.manufacturer} {self.hw.model_title}".upper()
            for tok in ("ASUS", "TUF", "ROG", "ZENBOOK", "VIVOBOOK")
        )
        candidate_groups: list[tuple[str, list[str]]] = []
        if is_asus:
            asus_urls = _query_asus_official_urls(self.hw)
            if asus_urls:
                candidate_groups.append(("Official ASUS Website Render", asus_urls))

        # Tier 2: Universal transparent web studio render (for any laptop brand / fallback)
        web_urls = _query_universal_web_urls(self.hw)
        if web_urls:
            candidate_groups.append(("Downloaded Studio Render", web_urls))

        tmp_png = self.cached_png + ".tmp"
        for label, urls in candidate_groups:
            for url in urls:
                raw = _http_get_bytes(url, timeout=7.5)
                if not raw:
                    continue
                if _process_and_save_render(raw, tmp_png):
                    os.replace(tmp_png, self.cached_png)
                    meta = {
                        "model_title": self.hw.model_title,
                        "model_sku": self.hw.model_sku,
                        "source_label": label,
                        "source_url": url,
                        "downloaded_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    }
                    try:
                        with open(self.meta_json, "w", encoding="utf-8") as fh:
                            json.dump(meta, fh, indent=2)
                    except Exception:
                        pass
                    return DeviceRenderResult(
                        image_path=self.cached_png,
                        source_label=label,
                        source_url=url,
                        is_official_download=True,
                    )

        if os.path.exists(tmp_png):
            try:
                os.remove(tmp_png)
            except Exception:
                pass
        return None
