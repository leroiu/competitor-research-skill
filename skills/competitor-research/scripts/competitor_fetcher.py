"""
Competitor Fetcher — 零依赖竞品信息抓取器

纯标准库实现，不依赖第三方包。
用于竞品调研中确定性信息的自动抓取：
- App Store 搜索（iTunes Search API，免费无需认证）
- Product Hunt 搜索（HTML 抓取）
- 网页元数据提取（Open Graph / meta tags）
- 定价信息模式匹配

设计参考 AI News 的 fetcher.py 模式（dataclass 模型 / 并发抓取 / 重试 / CLI 入口）。

Usage:
    # 作为库使用
    from competitor_fetcher import search_app_store, fetch_metadata, batch_fetch_urls

    apps = search_app_store("journal")
    meta = fetch_metadata("https://example.com")
    pages = batch_fetch_urls(["https://a.com", "https://b.com"])

    # CLI 测试
    python competitor_fetcher.py --app-store "journal" --country cn
    python competitor_fetcher.py --metadata "https://example.com"
"""

from __future__ import annotations

import gzip
import json
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, asdict
from html.parser import HTMLParser
from typing import Optional
from io import BytesIO


# ============================================================
# 常量
# ============================================================

FETCH_RETRY_MAX = 3
FETCH_RETRY_BASE_DELAY = 1.0  # 秒
FETCH_TIMEOUT = 30  # 秒
DEFAULT_USER_AGENT = (
    "CompetitorResearch-Bot/1.0 (personal use; contact@example.com)"
)

# iTunes Search API 基础 URL
ITUNES_API = "https://itunes.apple.com/search"

# Product Hunt 搜索 URL
PRODUCT_HUNT_SEARCH = "https://www.producthunt.com/search"


# ============================================================
# 数据模型
# ============================================================

@dataclass
class AppStoreResult:
    """App Store 搜索结果。"""
    name: str                        # 应用名
    bundle_id: str                   # bundleId
    developer: str                   # 开发者
    genre: str                       # 分类
    price: str                       # 价格（免费="0.0"显示为"免费"）
    formatted_price: str             # 格式化价格文本
    rating: float                    # 平均评分
    rating_count: int                # 评分数
    version: str                     # 当前版本
    released: str                    # 发布日期
    updated: str                     # 最近更新
    description: str                 # 应用描述（截断到 300 字）
    url: str                         # App Store 链接
    icon_url: str                    # 图标 URL
    screenshots: list[str] = field(default_factory=list)  # 截图 URL 列表
    supported_languages: list[str] = field(default_factory=list)

    @classmethod
    def from_api(cls, data: dict) -> "AppStoreResult":
        """从 iTunes API 返回的 dict 解析。"""
        price_val = data.get("price", 0)
        return cls(
            name=data.get("trackName", ""),
            bundle_id=data.get("bundleId", ""),
            developer=data.get("artistName", ""),
            genre=data.get("primaryGenreName", ""),
            price=str(price_val),
            formatted_price=data.get("formattedPrice", "免费" if price_val == 0 else ""),
            rating=float(data.get("averageUserRating", 0)),
            rating_count=int(data.get("userRatingCount", 0)),
            version=data.get("version", ""),
            released=data.get("releaseDate", "")[:10] if data.get("releaseDate") else "",
            updated=data.get("currentVersionReleaseDate", "")[:10] if data.get("currentVersionReleaseDate") else "",
            description=(data.get("description", "") or "")[:300],
            url=data.get("trackViewUrl", ""),
            icon_url=data.get("artworkUrl512", data.get("artworkUrl100", "")),
            screenshots=data.get("screenshotUrls", []),
            supported_languages=data.get("languageCodesISO2A", []),
        )

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ProductHuntResult:
    """Product Hunt 搜索结果（HTML 抓取）。"""
    name: str
    tagline: str                    # 一句话描述
    description: str                # 详细描述
    url: str                        # Product Hunt 链接
    website: str                    # 产品官网
    votes: int                      # 点赞数
    topics: list[str]               # 分类标签
    makers: list[str]               # 创建者
    launched: str                   # 发布日期

    @classmethod
    def empty(cls, name: str = "", url: str = "") -> "ProductHuntResult":
        return cls(name=name, tagline="", description="", url=url,
                   website="", votes=0, topics=[], makers=[], launched="")

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class PageMeta:
    """网页元数据。"""
    url: str
    title: str                      # <title>
    description: str                # meta description
    og_title: str = ""              # og:title
    og_description: str = ""        # og:description
    og_image: str = ""              # og:image
    og_type: str = ""               # og:type
    twitter_title: str = ""         # twitter:title
    twitter_description: str = ""   # twitter:description
    canonical_url: str = ""         # canonical link
    keywords: str = ""              # meta keywords
    author: str = ""                # meta author
    lang: str = ""                  # html lang
    h1_texts: list[str] = field(default_factory=list)  # 页面 H1 文本
    status_code: int = 0
    content_type: str = ""
    fetch_error: str = ""           # 抓取失败原因

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class PricingInfo:
    """页面中提取的定价信息。"""
    url: str
    prices_found: list[dict] = field(default_factory=list)
    # 每项: {"text": "Pro: $10/mo", "amount": 10.0, "currency": "$",
    #        "period": "monthly", "tier": "Pro", "confidence": "high"}
    free_tier: bool = False         # 是否有免费版
    free_tier_text: str = ""        # 免费版描述
    pricing_page_url: str = ""      # 链接到的定价页
    raw_text_snippets: list[str] = field(default_factory=list)  # 匹配到的原始文本
    fetch_error: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


# ============================================================
# HTTP 工具
# ============================================================

def _create_ssl_context() -> ssl.SSLContext:
    """创建不验证证书的 SSL 上下文（某些墙内网站需要）。"""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _make_request(
    url: str,
    headers: dict | None = None,
    timeout: int = FETCH_TIMEOUT,
    max_retries: int = FETCH_RETRY_MAX,
    method: str = "GET",
    data: bytes | None = None,
) -> tuple[int, bytes, str]:
    """
    HTTP 请求（含重试）。

    Returns:
        (status_code, body_bytes, error_message)
        成功时 error_message 为空字符串，status_code 为 HTTP 状态码。
    """
    if headers is None:
        headers = {}

    headers.setdefault("User-Agent", DEFAULT_USER_AGENT)
    headers.setdefault("Accept", "text/html, application/json, */*")
    headers.setdefault("Accept-Encoding", "gzip, deflate")
    headers.setdefault("Accept-Language", "zh-CN,zh;q=0.9,en;q=0.8")

    last_error = ""
    for attempt in range(1, max_retries + 1):
        try:
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                # 解压 gzip
                content_encoding = resp.headers.get("Content-Encoding", "")
                if "gzip" in content_encoding:
                    raw = gzip.decompress(raw)

                # 尝试解码
                charset = "utf-8"
                ct = resp.headers.get("Content-Type", "")
                ct_match = re.search(r'charset=([^\s;]+)', ct)
                if ct_match:
                    charset = ct_match.group(1)

                try:
                    body = raw.decode(charset)
                except (UnicodeDecodeError, LookupError):
                    body = raw.decode("utf-8", errors="replace")

                return (resp.status, raw, body)

        except urllib.error.HTTPError as e:
            if e.code >= 500 and attempt < max_retries:
                delay = FETCH_RETRY_BASE_DELAY * (2 ** (attempt - 1))
                time.sleep(delay)
                last_error = f"HTTP {e.code}"
            else:
                try:
                    body = e.read().decode("utf-8", errors="replace")
                except Exception:
                    body = ""
                return (e.code, b"", f"HTTP {e.code}: {body[:200]}")
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            if attempt < max_retries:
                delay = FETCH_RETRY_BASE_DELAY * (2 ** (attempt - 1))
                time.sleep(delay)
                last_error = str(e)
            else:
                return (0, b"", f"连接失败 (重试{max_retries}次): {e}")
        except Exception as e:
            return (0, b"", str(e))

    return (0, b"", last_error)


def batch_fetch_urls(
    urls: list[str],
    concurrency: int = 3,
    timeout: int = FETCH_TIMEOUT,
) -> dict[str, tuple[int, str]]:
    """
    并发抓取多个 URL。

    Args:
        urls: URL 列表
        concurrency: 并发数
        timeout: 单个请求超时秒数

    Returns:
        {url: (status_code, html_text)} — 失败的 status_code 为 0
    """
    results: dict[str, tuple[int, str]] = {}

    if not urls:
        return results

    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as executor:
        futures = {
            executor.submit(_make_request, url, timeout=timeout, max_retries=2): url
            for url in urls
        }
        for future in as_completed(futures):
            url = futures[future]
            try:
                status, _, body = future.result()
                results[url] = (status, body)
            except Exception as e:
                results[url] = (0, str(e))

    return results


# ============================================================
# App Store 搜索
# ============================================================

def search_app_store(
    term: str,
    country: str = "cn",
    limit: int = 20,
    media: str = "software",
) -> list[AppStoreResult]:
    """
    搜索 App Store（通过 iTunes Search API，免费免认证）。

    Args:
        term: 搜索关键词
        country: 国家代码 (cn/us/jp/kr 等)
        limit: 返回数量上限
        media: 媒体类型，默认 software

    Returns:
        AppStoreResult 列表，按相关性排序

    Example:
        >>> apps = search_app_store("journal", country="us", limit=10)
        >>> for a in apps:
        ...     print(f"{a.name} | {a.formatted_price} | ★{a.rating}")
    """
    params = urllib.parse.urlencode({
        "term": term,
        "country": country,
        "entity": media,
        "limit": limit,
    })
    url = f"{ITUNES_API}?{params}"
    _status, _raw, body = _make_request(url, max_retries=2)

    if not body or _status != 200:
        return []

    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return []

    results = data.get("results", [])
    return [AppStoreResult.from_api(r) for r in results]


def lookup_app_store(
    app_id: int | str,
    country: str = "cn",
) -> AppStoreResult | None:
    """
    按 App Store ID 查询单个应用。

    Args:
        app_id: iTunes App ID（数字）
        country: 国家代码

    Returns:
        AppStoreResult 或 None
    """
    url = f"https://itunes.apple.com/lookup?id={app_id}&country={country}"
    _status, _raw, body = _make_request(url, max_retries=2)

    if not body or _status != 200:
        return None

    try:
        data = json.loads(body)
        results = data.get("results", [])
        if results:
            return AppStoreResult.from_api(results[0])
    except json.JSONDecodeError:
        pass

    return None


# ============================================================
# Product Hunt 搜索
# ============================================================

class _ProductHuntParser(HTMLParser):
    """从 Product Hunt 搜索结果页提取产品信息。"""

    def __init__(self):
        super().__init__()
        self.products: list[dict] = []
        self._current: dict | None = None
        self._in_link = False
        self._in_title = False
        self._in_tagline = False
        self._data_buffer: list[str] = []
        self._link_url = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]):
        attrs_dict = {k: v for k, v in attrs}

        # 产品卡片链接
        if tag == "a" and "/posts/" in (attrs_dict.get("href") or ""):
            href = attrs_dict.get("href", "")
            if re.search(r'/posts/[^/]+$', href):
                self._current = {"url": f"https://www.producthunt.com{href}",
                                 "name": "", "tagline": ""}
                self._in_link = True
                self._link_url = href

        # 产品名（通常在 h3/h2 内的 a 标签或直接的 text）
        if tag in ("h2", "h3") and self._current:
            self._in_title = True
            self._data_buffer = []

        # tagline
        if tag == "p" and self._current and attrs_dict.get("class"):
            cls = attrs_dict["class"] or ""
            if "tagline" in cls or "text-14" in cls:
                self._in_tagline = True
                self._data_buffer = []

    def handle_endtag(self, tag: str):
        if tag in ("h2", "h3") and self._in_title:
            self._in_title = False
            if self._current and self._data_buffer:
                self._current["name"] = "".join(self._data_buffer).strip()
                self._data_buffer = []

        if tag == "p" and self._in_tagline:
            self._in_tagline = False
            if self._current and self._data_buffer:
                self._current["tagline"] = "".join(self._data_buffer).strip()
                self._data_buffer = []
                # 完成一个产品
                if self._current.get("name"):
                    self.products.append(self._current)
                self._current = None

    def handle_data(self, data: str):
        if self._in_title or self._in_tagline:
            self._data_buffer.append(data)


def search_product_hunt(term: str, limit: int = 20) -> list[ProductHuntResult]:
    """
    搜索 Product Hunt（HTML 抓取，可能不稳定）。

    Product Hunt 没有公开 API，此函数通过抓取搜索结果页提取产品信息。
    如果 HTML 结构变化，可能导致空结果。

    Args:
        term: 搜索关键词
        limit: 返回数量上限

    Returns:
        ProductHuntResult 列表

    Note:
        此函数依赖 Product Hunt HTML 结构，随时可能失效。
        建议作为补充信号使用，不要作为唯一竞品来源。
    """
    params = urllib.parse.urlencode({"q": term, "order": "ranking"})
    url = f"{PRODUCT_HUNT_SEARCH}?{params}"
    _status, _raw, body = _make_request(url, max_retries=2)

    if not body or _status != 200:
        return []

    parser = _ProductHuntParser()
    try:
        parser.feed(body)
    except Exception:
        pass

    results: list[ProductHuntResult] = []
    for p in parser.products[:limit]:
        results.append(ProductHuntResult(
            name=p.get("name", ""),
            tagline=p.get("tagline", ""),
            description="",
            url=p.get("url", ""),
            website="",
            votes=0,
            topics=[],
            makers=[],
            launched="",
        ))

    # 如果 HTML 解析没结果，尝试从 JSON-LD 或 script 标签提取
    if not results:
        results = _extract_ph_from_scripts(body, limit)

    return results


def _extract_ph_from_scripts(html: str, limit: int = 20) -> list[ProductHuntResult]:
    """
    从 Product Hunt 页面内嵌的 JSON 数据中提取产品信息。

    Product Hunt 在 <script id="__NEXT_DATA__"> 或类似标签中嵌入
    SSR 数据。尝试从中提取搜索结果。
    """
    results: list[ProductHuntResult] = []

    # 尝试匹配 __NEXT_DATA__ 或 apolloState
    patterns = [
        r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>',
        r'<script[^>]*id="__APOLLO_STATE__"[^>]*>(.*?)</script>',
        r'<script[^>]*>window\.__APOLLO_STATE__\s*=\s*({.*?});</script>',
    ]

    for pattern in patterns:
        match = re.search(pattern, html, re.DOTALL)
        if match:
            try:
                data = json.loads(match.group(1))
                # 遍历查找 posts
                posts = _find_posts_in_json(data)
                for post in posts[:limit]:
                    results.append(ProductHuntResult(
                        name=post.get("name", ""),
                        tagline=post.get("tagline", ""),
                        description=post.get("description", "") or "",
                        url=f"https://www.producthunt.com/posts/{post.get('slug', '')}",
                        website=post.get("website", "") or post.get("url", ""),
                        votes=int(post.get("votesCount", 0)),
                        topics=[t.get("name", "") for t in post.get("topics", {}).get("edges", [])],
                        makers=[m.get("name", "") for m in post.get("makers", [])],
                        launched=post.get("createdAt", "")[:10] if post.get("createdAt") else "",
                    ))
                if results:
                    break
            except (json.JSONDecodeError, KeyError, TypeError):
                continue

    return results


def _find_posts_in_json(obj: any, depth: int = 0) -> list[dict]:
    """递归搜索 JSON 对象中的 posts 节点。"""
    if depth > 6:
        return []
    if isinstance(obj, dict):
        if "slug" in obj and "name" in obj and "tagline" in obj:
            return [obj]
        if "node" in obj and isinstance(obj["node"], dict):
            return _find_posts_in_json(obj["node"], depth + 1)
        results = []
        for v in obj.values():
            results.extend(_find_posts_in_json(v, depth + 1))
        return results
    if isinstance(obj, list):
        results = []
        for item in obj:
            results.extend(_find_posts_in_json(item, depth + 1))
        return results
    return []


# ============================================================
# 网页元数据提取
# ============================================================

class _MetaParser(HTMLParser):
    """提取 HTML meta 标签和结构化数据。"""

    def __init__(self):
        super().__init__()
        self.meta: dict[str, str] = {}
        self.title = ""
        self.h1_texts: list[str] = []
        self.canonical = ""
        self.lang = ""
        self._in_title = False
        self._in_h1 = False
        self._data_buf: list[str] = []
        self._skip_tags: set = {"script", "style", "noscript", "svg"}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]):
        attrs_dict = {k: (v or "") for k, v in attrs}

        if tag == "title":
            self._in_title = True
            self._data_buf = []

        if tag == "h1":
            self._in_h1 = True
            self._data_buf = []

        if tag == "html" and attrs_dict.get("lang"):
            self.lang = attrs_dict["lang"]

        if tag == "link" and attrs_dict.get("rel") == "canonical":
            self.canonical = attrs_dict.get("href", "")

        if tag == "meta":
            name = attrs_dict.get("name", attrs_dict.get("property", ""))
            content = attrs_dict.get("content", "")
            if name and content:
                self.meta[name] = content

    def handle_endtag(self, tag: str):
        if tag == "title":
            self._in_title = False
            self.title = "".join(self._data_buf).strip()
            self._data_buf = []
        if tag == "h1":
            self._in_h1 = False
            text = "".join(self._data_buf).strip()
            if text:
                self.h1_texts.append(text)
            self._data_buf = []

    def handle_data(self, data: str):
        if self._in_title or self._in_h1:
            self._data_buf.append(data)


def fetch_metadata(url: str, timeout: int = FETCH_TIMEOUT) -> PageMeta:
    """
    提取网页元数据（Open Graph、meta tags、标题等）。

    Args:
        url: 目标 URL
        timeout: 超时秒数

    Returns:
        PageMeta 对象，抓取失败时 fetch_error 非空
    """
    status, raw, body = _make_request(url, timeout=timeout, max_retries=2)

    meta = PageMeta(
        url=url,
        title="",
        description="",
        status_code=status,
    )

    if not body or status != 200:
        meta.fetch_error = f"HTTP {status}" if status else body[:200]
        return meta

    parser = _MetaParser()
    try:
        parser.feed(body)
    except Exception:
        meta.fetch_error = "HTML 解析异常"
        return meta

    meta.title = parser.title
    meta.description = parser.meta.get("description", "")
    meta.og_title = parser.meta.get("og:title", "")
    meta.og_description = parser.meta.get("og:description", "")
    meta.og_image = parser.meta.get("og:image", "")
    meta.og_type = parser.meta.get("og:type", "")
    meta.twitter_title = parser.meta.get("twitter:title", "")
    meta.twitter_description = parser.meta.get("twitter:description", "")
    meta.canonical_url = parser.canonical
    meta.keywords = parser.meta.get("keywords", "")
    meta.author = parser.meta.get("author", "")
    meta.lang = parser.lang
    meta.h1_texts = parser.h1_texts
    meta.content_type = parser.meta.get("", "")  # unlikely to match

    return meta


# ============================================================
# 定价信息提取
# ============================================================

# 常见定价模式
_PRICE_PATTERNS: list[tuple[str, re.Pattern]] = [
    # $X/mo 或 $X/month
    ("monthly_usd", re.compile(r'\$\s*(\d+(?:\.\d{2})?)\s*/\s*(?:mo|month|月)', re.IGNORECASE)),
    # $X/yr 或 $X/year
    ("yearly_usd", re.compile(r'\$\s*(\d+(?:\.\d{2})?)\s*/\s*(?:yr|year|年)', re.IGNORECASE)),
    # ¥X/月
    ("monthly_cny", re.compile(r'[¥￥]\s*(\d+(?:\.\d{2})?)\s*/\s*(?:月|mo)', re.IGNORECASE)),
    # ¥X/年
    ("yearly_cny", re.compile(r'[¥￥]\s*(\d+(?:\.\d{2})?)\s*/\s*(?:年|yr)', re.IGNORECASE)),
    # $X 一次性
    ("one_time_usd", re.compile(r'\$\s*(\d+(?:\.\d{2})?)\s*(?:one.time|lifetime|买断)', re.IGNORECASE)),
    # Free / 免费 tier
    ("free_tier", re.compile(r'(free\s*(?:tier|plan|version)|免费(?:版|方案)?|永远免费)', re.IGNORECASE)),
    # Pro: $X/mo 格式（带 tier 名）
    ("tiered_monthly", re.compile(r'(Pro|Premium|Plus|Team|Business|Enterprise|高级|专业|企业|团队)\s*[:：]?\s*\$?\s*(\d+(?:\.\d{2})?)\s*/\s*(?:mo|month|月)', re.IGNORECASE)),
    # "starting at $X"
    ("starting_at", re.compile(r'(?:starting\s+at|from|起)\s*\$?\s*(\d+(?:\.\d{2})?)', re.IGNORECASE)),
    # "from $X/mo"
    ("from_monthly", re.compile(r'(?:from|从)\s*\$?\s*(\d+(?:\.\d{2})?)\s*/\s*(?:mo|month|月)', re.IGNORECASE)),
]


def extract_pricing(url: str, timeout: int = FETCH_TIMEOUT) -> PricingInfo:
    """
    从网页中提取定价信息（模式匹配）。

    尝试查找常见定价表达格式。
    不保证完整提取——定价页可能用 JS 动态加载。

    Args:
        url: 目标页面 URL（建议直接给定价页 URL）
        timeout: 超时秒数

    Returns:
        PricingInfo 对象
    """
    info = PricingInfo(url=url)
    _status, _raw, body = _make_request(url, timeout=timeout, max_retries=2)

    if not body or _status != 200:
        info.fetch_error = f"HTTP {_status}" if _status else body[:200]
        return info

    # 提取可见文本（简单去除 HTML 标签）
    text = _strip_html(body)

    # 匹配定价模式
    for pattern_name, regex in _PRICE_PATTERNS:
        for match in regex.finditer(text):
            groups = match.groups()
            full_text = match.group(0).strip()

            if pattern_name == "free_tier":
                info.free_tier = True
                info.free_tier_text = full_text
                info.raw_text_snippets.append(full_text)
                continue

            if pattern_name in ("tiered_monthly",):
                tier_name = groups[0] if len(groups) > 0 else ""
                amount = float(groups[1]) if len(groups) > 1 else 0
                info.prices_found.append({
                    "text": full_text,
                    "amount": amount,
                    "currency": "$",
                    "period": "monthly",
                    "tier": tier_name,
                    "confidence": "high",
                })
            elif pattern_name in ("monthly_usd", "monthly_cny", "yearly_usd", "yearly_cny"):
                amount = float(groups[0])
                currency = "¥" if "cny" in pattern_name else "$"
                period = "yearly" if "yearly" in pattern_name else "monthly"
                info.prices_found.append({
                    "text": full_text,
                    "amount": amount,
                    "currency": currency,
                    "period": period,
                    "tier": "",
                    "confidence": "medium",
                })
            elif pattern_name == "one_time_usd":
                amount = float(groups[0])
                info.prices_found.append({
                    "text": full_text,
                    "amount": amount,
                    "currency": "$",
                    "period": "one_time",
                    "tier": "",
                    "confidence": "medium",
                })
            elif pattern_name in ("starting_at", "from_monthly"):
                amount = float(groups[0])
                info.prices_found.append({
                    "text": full_text,
                    "amount": amount,
                    "currency": "$",
                    "period": "monthly" if "monthly" in pattern_name else "unknown",
                    "tier": "",
                    "confidence": "low",
                })

            info.raw_text_snippets.append(full_text)

    # 查找定价页链接
    pricing_link = re.search(
        r'href=["\']([^"\']*(?:pricing|price|plan|pricing|subscribe|付费|定价)[^"\']*)["\']',
        body, re.IGNORECASE
    )
    if pricing_link:
        href = pricing_link.group(1)
        if href.startswith("/"):
            parsed = urllib.parse.urlparse(url)
            info.pricing_page_url = f"{parsed.scheme}://{parsed.netloc}{href}"
        elif href.startswith("http"):
            info.pricing_page_url = href

    return info


def _strip_html(html: str) -> str:
    """去除 HTML 标签，保留纯文本。"""
    # 移除 script/style
    text = re.sub(r'<(script|style|noscript)[^>]*>.*?</\1>', '', html, flags=re.DOTALL | re.IGNORECASE)
    # 移除标签
    text = re.sub(r'<[^>]+>', ' ', text)
    # 合并空白
    text = re.sub(r'\s+', ' ', text)
    # 解码常见实体
    text = text.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    text = text.replace("&quot;", '"').replace("&#39;", "'").replace("&nbsp;", " ")
    text = text.replace("&yen;", "¥").replace("&#165;", "¥")
    return text.strip()


# ============================================================
# 复合查询：一站式竞品信息收集
# ============================================================

@dataclass
class CompetitorProfile:
    """竞品信息综合画像。"""
    name: str
    # App Store
    app_store_results: list[dict] = field(default_factory=list)
    # 网页元数据
    website_meta: dict | None = None
    # 定价
    pricing: dict | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def quick_lookup(
    name: str,
    app_store_country: str = "us",
    website_url: str | None = None,
) -> CompetitorProfile:
    """
    一站式快速查询竞品信息。

    同时搜索 App Store 并抓取官网元数据+定价。

    Args:
        name: 产品名（用于 App Store 搜索和网站标题匹配）
        app_store_country: App Store 国家代码
        website_url: 官网 URL（不提供则不抓取网页）

    Returns:
        CompetitorProfile

    Example:
        >>> profile = quick_lookup("Day One", website_url="https://dayoneapp.com")
        >>> print(profile.app_store_results[0]["formatted_price"])
    """
    profile = CompetitorProfile(name=name)

    # App Store 搜索
    apps = search_app_store(name, country=app_store_country, limit=3)
    profile.app_store_results = [a.to_dict() for a in apps]

    # 网页元数据 + 定价
    if website_url:
        meta = fetch_metadata(website_url)
        profile.website_meta = meta.to_dict()

        pricing = extract_pricing(website_url)
        profile.pricing = pricing.to_dict()

    return profile


# ============================================================
# CLI 入口（调试用）
# ============================================================

def _print_apps(apps: list[AppStoreResult], limit: int = 10):
    """格式化打印 App Store 结果。"""
    for i, a in enumerate(apps[:limit], 1):
        print(f"\n─── [{i}] {a.name} ───")
        print(f"  开发者: {a.developer}")
        print(f"  分类:   {a.genre}")
        print(f"  价格:   {a.formatted_price}")
        print(f"  评分:   ★{a.rating} ({a.rating_count} 评)")
        print(f"  版本:   {a.version} | 更新: {a.updated}")
        print(f"  链接:   {a.url}")
        print(f"  描述:   {a.description[:150]}...")


def _print_ph(products: list[ProductHuntResult], limit: int = 10):
    """格式化打印 Product Hunt 结果。"""
    for i, p in enumerate(products[:limit], 1):
        print(f"\n─── [{i}] {p.name} ───")
        print(f"  Tagline: {p.tagline}")
        print(f"  URL:     {p.url}")
        if p.website:
            print(f"  Website: {p.website}")
        if p.votes:
            print(f"  Votes:   {p.votes}")


def _print_meta(meta: PageMeta):
    """格式化打印网页元数据。"""
    print(f"\n─── 网页元数据: {meta.url} ───")
    print(f"  HTTP Status: {meta.status_code}")
    if meta.fetch_error:
        print(f"  Error: {meta.fetch_error}")
        return
    print(f"  Title:       {meta.title}")
    print(f"  Description: {meta.description[:120] if meta.description else '(无)'}")
    print(f"  OG Title:    {meta.og_title}")
    print(f"  OG Desc:     {meta.og_description[:120] if meta.og_description else '(无)'}")
    print(f"  OG Image:    {meta.og_image}")
    print(f"  Keywords:    {meta.keywords}")
    print(f"  Author:      {meta.author}")
    print(f"  H1:          {meta.h1_texts}")
    print(f"  Lang:        {meta.lang}")


def _print_pricing(info: PricingInfo):
    """格式化打印定价信息。"""
    print(f"\n─── 定价信息: {info.url} ───")
    if info.fetch_error:
        print(f"  Error: {info.fetch_error}")
        return
    if info.free_tier:
        print(f"  免费版: {info.free_tier_text}")
    if info.pricing_page_url:
        print(f"  定价页: {info.pricing_page_url}")
    if info.prices_found:
        print(f"  发现的定价:")
        for p in info.prices_found:
            print(f"    {p['tier'] + ': ' if p['tier'] else ''}{p['text']} [{p['confidence']}]")
    else:
        print("  未提取到定价信息")
    if info.raw_text_snippets:
        print(f"  原始匹配: {info.raw_text_snippets[:5]}")


def main():
    """CLI 测试入口。"""
    import argparse

    parser = argparse.ArgumentParser(
        description="Competitor Fetcher — 竞品信息抓取器",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python competitor_fetcher.py --app-store "journal" --country cn
  python competitor_fetcher.py --app-store "Day One" --lookup 1046623122
  python competitor_fetcher.py --product-hunt "journal app"
  python competitor_fetcher.py --metadata "https://dayoneapp.com"
  python competitor_fetcher.py --pricing "https://www.notion.so/pricing"
  python competitor_fetcher.py --quick "Day One" --website "https://dayoneapp.com"
        """,
    )
    parser.add_argument("--app-store", metavar="TERM", help="App Store 搜索词")
    parser.add_argument("--lookup", metavar="APP_ID", type=int, help="按 App ID 查单个应用")
    parser.add_argument("--country", default="cn", help="App Store 国家代码 (默认: cn)")
    parser.add_argument("--product-hunt", metavar="TERM", help="Product Hunt 搜索词")
    parser.add_argument("--metadata", metavar="URL", help="提取网页元数据")
    parser.add_argument("--pricing", metavar="URL", help="提取定价信息")
    parser.add_argument("--quick", metavar="NAME", help="一站式查询（需配合 --website）")
    parser.add_argument("--website", metavar="URL", help="产品官网 URL")
    parser.add_argument("--limit", type=int, default=10, help="结果数量上限 (默认 10)")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出")

    args = parser.parse_args()

    if args.app_store:
        if args.lookup:
            print(f"查询 App ID: {args.lookup}")
            app = lookup_app_store(args.lookup, country=args.country)
            if app:
                _print_apps([app])
            else:
                print("未找到")
        else:
            print(f"搜索 App Store: \"{args.app_store}\" (country={args.country})")
            apps = search_app_store(args.app_store, country=args.country, limit=args.limit)
            print(f"找到 {len(apps)} 个结果")
            if args.json:
                print(json.dumps([a.to_dict() for a in apps], ensure_ascii=False, indent=2))
            else:
                _print_apps(apps, args.limit)

    elif args.product_hunt:
        print(f"搜索 Product Hunt: \"{args.product_hunt}\"")
        products = search_product_hunt(args.product_hunt, limit=args.limit)
        print(f"找到 {len(products)} 个结果")
        if args.json:
            print(json.dumps([p.to_dict() for p in products], ensure_ascii=False, indent=2))
        else:
            _print_ph(products, args.limit)

    elif args.metadata:
        print(f"提取元数据: {args.metadata}")
        meta = fetch_metadata(args.metadata)
        if args.json:
            print(json.dumps(meta.to_dict(), ensure_ascii=False, indent=2))
        else:
            _print_meta(meta)

    elif args.pricing:
        print(f"提取定价: {args.pricing}")
        info = extract_pricing(args.pricing)
        if args.json:
            print(json.dumps(info.to_dict(), ensure_ascii=False, indent=2))
        else:
            _print_pricing(info)

    elif args.quick:
        website = args.website or ""
        print(f"一站式查询: \"{args.quick}\"")
        if website:
            print(f"  官网: {website}")
        profile = quick_lookup(args.quick, app_store_country=args.country, website_url=website or None)
        print(json.dumps(profile.to_dict(), ensure_ascii=False, indent=2))

    else:
        parser.print_help()


if __name__ == "__main__":
    main()
