#!/usr/bin/env python3
"""
通用型县级政府信息公开组织机构爬虫，仅输出 CSV。

示例：
python crawler_code/county_org_crawler_csv.py ^
  --config crawler_code/site_config.qinshui.json ^
  --output crawler_data/qinshui_departments.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup, Tag


LOGGER = logging.getLogger("county_org_crawler_csv")


DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/123.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;"
        "q=0.9,image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
}


TEXT_BLOCK_TAGS = {
    "p",
    "div",
    "section",
    "article",
    "li",
    "tr",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "dd",
    "dt",
    "td",
    "th",
    "br",
}


DETAIL_CONTENT_SELECTORS = [
    ".TRS_Editor",
    ".scroll_cont",
    "#Zoom",
    ".Article",
    ".article",
    ".content",
    ".pages_content",
    ".detail-content",
]


LIST_CONTAINER_SELECTORS = [
    ".zfxxgk_zdgkc",
    ".list-items-box-inner",
    ".zwgklist1",
    ".list-box",
    ".news_list",
    ".xxgk-list",
]


TITLE_SELECTORS = ["h1", ".Article_Title", ".arti_title", ".title"]

PUBLISH_DATE_PATTERNS = [
    re.compile(r"发布日期[:：]\s*([0-9]{4}-[0-9]{2}-[0-9]{2})"),
    re.compile(r"发布日期[:：]\s*([0-9]{4}年[0-9]{2}月[0-9]{2}日)"),
]

PUBLISH_ORG_PATTERNS = [
    re.compile(r"发布机构[:：]\s*([^\s]+)"),
    re.compile(r"发布机关[:：]\s*([^\s]+)"),
]

JS_REDIRECT_PATTERNS = [
    re.compile(r"""window\.location(?:\.href)?\s*=\s*['"]([^'"]+)['"]""", re.I),
    re.compile(r"""location\.href\s*=\s*['"]([^'"]+)['"]""", re.I),
    re.compile(r"""location\.replace\(\s*['"]([^'"]+)['"]\s*\)""", re.I),
]


@dataclass
class SiteConfig:
    start_url: str
    department_block_title: str = "县政府工作部门"
    department_link_selector: str = "ul a[href]"
    category_keywords: Dict[str, List[str]] = field(
        default_factory=lambda: {
            "机构法定职责": ["机构法定职责", "机构职责", "法定职责", "部门职责"],
            "领导信息": ["领导信息", "领导介绍"],
            "内设机构": ["内设机构"],
            "下属单位": ["下属单位", "直属单位", "二级机构"],
        }
    )
    request_delay: float = 0.2
    timeout_seconds: int = 20
    max_retries: int = 3
    page_limit: int = 30

    @classmethod
    def from_dict(cls, data: Dict) -> "SiteConfig":
        return cls(**data)


@dataclass
class FlatRecord:
    department_name: str
    department_url: str
    category: str
    category_page: str
    title: str
    detail_url: str
    publish_date: str
    publish_org: str
    text: str
    fields_json: str


class CrawlerError(RuntimeError):
    pass


class CountyOrgCrawler:
    def __init__(self, config: SiteConfig):
        self.config = config
        self.session = requests.Session()
        self.session.headers.update(DEFAULT_HEADERS)

    def sleep(self) -> None:
        if self.config.request_delay > 0:
            time.sleep(self.config.request_delay)

    def fetch(self, url: str, referer: Optional[str] = None, redirect_depth: int = 0) -> Tuple[str, str]:
        if redirect_depth > 5:
            raise CrawlerError(f"跳转层级过深: {url}")

        headers = {}
        if referer:
            headers["Referer"] = referer

        last_error: Optional[Exception] = None
        for attempt in range(1, self.config.max_retries + 1):
            try:
                response = self.session.get(
                    url,
                    headers=headers,
                    timeout=self.config.timeout_seconds,
                    allow_redirects=True,
                    verify=False,
                )
                response.raise_for_status()
                response.encoding = response.apparent_encoding or response.encoding or "utf-8"
                html = response.text
                final_url = response.url

                redirect_target = self.extract_js_redirect(html, final_url)
                if redirect_target:
                    self.sleep()
                    return self.fetch(redirect_target, referer=final_url, redirect_depth=redirect_depth + 1)

                self.sleep()
                return html, final_url
            except Exception as exc:
                last_error = exc
                LOGGER.warning("请求失败(%s/%s): %s", attempt, self.config.max_retries, url)
                if attempt < self.config.max_retries:
                    time.sleep(0.6 * attempt)

        raise CrawlerError(f"请求失败: {url}; error={last_error}") from last_error

    @staticmethod
    def extract_js_redirect(html: str, base_url: str) -> Optional[str]:
        soup = BeautifulSoup(html, "html.parser")
        meta = soup.select_one("meta[http-equiv]")
        if meta and str(meta.get("http-equiv", "")).lower() == "refresh":
            content = meta.get("content", "")
            match = re.search(r"url=(.+)", content, flags=re.I)
            if match:
                return urljoin(base_url, match.group(1).strip())

        snippet = html[:2000]
        for pattern in JS_REDIRECT_PATTERNS:
            match = pattern.search(snippet)
            if match:
                return urljoin(base_url, match.group(1).strip())
        return None

    def discover_departments(self) -> List[Tuple[str, str]]:
        html, final_url = self.fetch(self.config.start_url)
        soup = BeautifulSoup(html, "html.parser")

        block = None
        for candidate in soup.select("div.special-textlist"):
            heading = candidate.select_one("h3")
            title = normalize_space(heading.get_text(" ", strip=True)) if heading else ""
            if self.config.department_block_title in title:
                block = candidate
                break

        if not block:
            raise CrawlerError(f"未找到部门块: {self.config.department_block_title}")

        results: List[Tuple[str, str]] = []
        seen: Set[str] = set()
        for anchor in block.select(self.config.department_link_selector):
            name = normalize_space(anchor.get_text(" ", strip=True))
            href = anchor.get("href")
            if not name or not href:
                continue
            url = urljoin(final_url, href)
            if url in seen:
                continue
            seen.add(url)
            results.append((name, url))
        return results

    def discover_category_pages(self, department_url: str) -> Dict[str, str]:
        html, final_url = self.fetch(department_url, referer=self.config.start_url)
        soup = BeautifulSoup(html, "html.parser")

        categories: Dict[str, str] = {}
        for anchor in soup.select("a[href]"):
            text = normalize_space(anchor.get_text(" ", strip=True))
            href = anchor.get("href", "").strip()
            if not text or not href:
                if not href:
                    continue
            absolute = urljoin(final_url, href)

            for category, aliases in self.config.category_keywords.items():
                if category in categories:
                    continue
                if any(alias == text or alias in text for alias in aliases):
                    categories[category] = absolute

            inferred_category = infer_category_from_url(absolute)
            if inferred_category and inferred_category not in categories:
                categories[inferred_category] = absolute
        return categories

    def enumerate_list_pages(self, category_url: str) -> List[str]:
        html, final_url = self.fetch(category_url, referer=self.config.start_url)
        soup = BeautifulSoup(html, "html.parser")
        page_count = self.extract_page_count(soup, html)
        page_count = max(1, min(page_count, self.config.page_limit))

        urls = [final_url]
        for page_index in range(1, page_count):
            urls.append(urljoin(final_url, f"index_{page_index}.shtml"))
        return urls

    @staticmethod
    def extract_page_count(soup: BeautifulSoup, html: str) -> int:
        for script in soup.select("script"):
            text = script.get_text(" ", strip=True)
            match = re.search(r"createPageHTML\(\s*(\d+)\s*,", text)
            if match:
                return int(match.group(1))

        match = re.search(r"createPageHTML\(\s*(\d+)\s*,", html)
        if match:
            return int(match.group(1))

        page_text = normalize_space(soup.get_text(" ", strip=True))
        match = re.search(r"共\s*(\d+)\s*页", page_text)
        if match:
            return int(match.group(1))

        return 1

    def extract_detail_urls_from_list_page(self, html: str, base_url: str) -> List[str]:
        soup = BeautifulSoup(html, "html.parser")
        containers: List[Tag] = []
        for selector in LIST_CONTAINER_SELECTORS:
            containers.extend(soup.select(selector))
        if not containers:
            containers = [soup]

        urls: List[str] = []
        seen: Set[str] = set()
        for container in containers:
            for anchor in container.select("a[href]"):
                href = anchor.get("href", "").strip()
                text = normalize_space(anchor.get_text(" ", strip=True))
                if not href:
                    continue
                absolute = urljoin(base_url, href)
                if not is_probable_detail_link(absolute, text):
                    continue
                if absolute in seen:
                    continue
                seen.add(absolute)
                urls.append(absolute)
        return urls

    def parse_detail(self, detail_url: str) -> Tuple[str, str, str, str, Dict[str, str]]:
        html, final_url = self.fetch(detail_url, referer=self.config.start_url)
        soup = BeautifulSoup(html, "html.parser")

        title = ""
        for selector in TITLE_SELECTORS:
            node = soup.select_one(selector)
            if node:
                title = normalize_space(node.get_text(" ", strip=True))
                if title:
                    break
        if not title and soup.title:
            title = normalize_space(soup.title.get_text(" ", strip=True))

        page_text = normalize_space(soup.get_text(" ", strip=True))
        publish_date = ""
        publish_org = ""
        for pattern in PUBLISH_DATE_PATTERNS:
            match = pattern.search(page_text)
            if match:
                publish_date = match.group(1)
                break
        for pattern in PUBLISH_ORG_PATTERNS:
            match = pattern.search(page_text)
            if match:
                publish_org = match.group(1)
                break

        content_node = None
        for selector in DETAIL_CONTENT_SELECTORS:
            node = soup.select_one(selector)
            if node and normalize_space(node.get_text(" ", strip=True)):
                content_node = node
                break

        text = normalize_space(extract_structured_text(content_node)) if content_node else ""
        fields = extract_key_value_pairs(content_node) if content_node else {}
        return final_url, title, publish_date, publish_org, fields | {"_text": text}

    def crawl(self, max_departments: Optional[int] = None) -> List[FlatRecord]:
        departments = self.discover_departments()
        if max_departments:
            departments = departments[:max_departments]

        rows: List[FlatRecord] = []
        for index, (department_name, department_url) in enumerate(departments, start=1):
            LOGGER.info("[%s/%s] 部门: %s", index, len(departments), department_name)
            category_pages = self.discover_category_pages(department_url)

            for category in self.config.category_keywords:
                category_page = category_pages.get(category, "")
                if not category_page:
                    LOGGER.warning("部门[%s]缺少栏目[%s]", department_name, category)
                    continue

                LOGGER.info("  抓取栏目: %s", category)
                if is_detail_page_url(category_page):
                    detail_urls = [category_page]
                else:
                    detail_urls = []
                    seen: Set[str] = set()
                    for page_url in self.enumerate_list_pages(category_page):
                        page_html, final_page_url = self.fetch(page_url, referer=category_page)
                        for detail_url in self.extract_detail_urls_from_list_page(page_html, final_page_url):
                            if detail_url not in seen:
                                seen.add(detail_url)
                                detail_urls.append(detail_url)
                    if not detail_urls:
                        detail_urls = [category_page]

                for detail_url in detail_urls:
                    final_url, title, publish_date, publish_org, fields = self.parse_detail(detail_url)
                    text = fields.pop("_text", "")
                    rows.append(
                        FlatRecord(
                            department_name=department_name,
                            department_url=department_url,
                            category=category,
                            category_page=category_page,
                            title=title,
                            detail_url=final_url,
                            publish_date=publish_date,
                            publish_org=publish_org,
                            text=text,
                            fields_json=json.dumps(fields, ensure_ascii=False),
                        )
                    )
        return rows


def normalize_space(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def is_detail_page_url(url: str) -> bool:
    return url.lower().endswith(".shtml")


def is_probable_detail_link(url: str, text: str) -> bool:
    path = urlparse(url).path.lower()
    if not path.endswith(".shtml"):
        return False
    if "index_" in path:
        return False
    return bool(text)


def infer_category_from_url(url: str) -> Optional[str]:
    path = urlparse(url).path.lower().rstrip("/")

    if "/zzjg/jgfdzz" in path:
        return "机构法定职责"
    if "/zzjg/ldxx" in path:
        return "领导信息"
    if "/zzjg/xsdw" in path:
        return "下属单位"

    # 兼容陵川县这类部门缩写路径：
    # /zzjg/czjnsjg/  /zzjg/rsjnsjg/  /zzjg/gxjnsjg/
    if re.search(r"/zzjg/[^/]*nsjg(?:/|$)", path):
        return "内设机构"

    # 保留通用路径兜底
    if "/zzjg/nsjg" in path:
        return "内设机构"

    return None


def extract_structured_text(node: Optional[Tag]) -> str:
    if node is None:
        return ""

    lines: List[str] = []
    seen_lines: Set[str] = set()
    boilerplate = {
        "如果内容不能正常显示，请安装pdf软件",
        "如果内容不能正常显示，请安装PDF软件",
    }

    for element in node.descendants:
        if not isinstance(element, Tag):
            continue
        if element.name not in TEXT_BLOCK_TAGS:
            continue
        if element.name != "tr":
            has_child_block = any(
                isinstance(child, Tag) and child.name in TEXT_BLOCK_TAGS and child.name != "br"
                for child in element.children
            )
            if has_child_block:
                continue

        text = normalize_space(element.get_text(" ", strip=True))
        if not text or text in boilerplate:
            continue

        if element.name == "tr":
            cells = [normalize_space(td.get_text(" ", strip=True)) for td in element.find_all(["th", "td"])]
            text = " | ".join([cell for cell in cells if cell])
        elif element.name == "br":
            continue

        if text not in seen_lines:
            seen_lines.add(text)
            lines.append(text)

    if not lines:
        return normalize_space(node.get_text("\n", strip=True))
    return "\n".join(lines)


def extract_key_value_pairs(node: Optional[Tag]) -> Dict[str, str]:
    if node is None:
        return {}

    result: Dict[str, str] = {}
    for table in node.select("table"):
        for row in table.select("tr"):
            cells = [normalize_space(cell.get_text(" ", strip=True)) for cell in row.find_all(["th", "td"])]
            cells = [cell for cell in cells if cell]
            if len(cells) < 2:
                continue
            for i in range(0, len(cells) - 1, 2):
                key = cells[i].rstrip("：:")
                value = cells[i + 1]
                if key and value:
                    result[key] = value
    return result


def write_csv(path: str, rows: Iterable[FlatRecord]) -> None:
    fieldnames = [
        "department_name",
        "department_url",
        "category",
        "category_page",
        "title",
        "detail_url",
        "publish_date",
        "publish_org",
        "text",
        "fields_json",
    ]
    path_obj = Path(path)
    path_obj.parent.mkdir(parents=True, exist_ok=True)

    with path_obj.open("w", encoding="utf-8-sig", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row.__dict__)


def load_config(config_path: str) -> SiteConfig:
    data = json.loads(Path(config_path).read_text(encoding="utf-8"))
    return SiteConfig.from_dict(data)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="县级政府部门组织机构通用爬虫，仅输出CSV")
    parser.add_argument("--config", default="crawler_code/sites.json", help="JSON配置文件路径")
    parser.add_argument("--site", help="站点配置名称，例如 qinshui / lingchuan")
    parser.add_argument("--output", default="crawler_data/qinshui_departments.csv", help="CSV输出文件")
    parser.add_argument("--max-departments", type=int, help="仅抓取前N个部门，便于调试")
    parser.add_argument("--log-level", default="INFO", help="日志级别")
    return parser


def load_config(config_path: str, site_name: Optional[str] = None) -> SiteConfig:
    data = json.loads(Path(config_path).read_text(encoding="utf-8"))

    # 兼容旧格式：整个文件就是单站点配置
    if "start_url" in data:
        if site_name:
            LOGGER.warning("当前配置文件是单站点格式，忽略 --site=%s", site_name)
        return SiteConfig.from_dict(data)

    # 新格式：一个文件管理多个县
    if not site_name:
        available = ", ".join(sorted(data.keys()))
        raise SystemExit(f"该配置文件包含多个站点，必须传 --site。可选值: {available}")

    site_data = data.get(site_name)
    if not site_data:
        available = ", ".join(sorted(data.keys()))
        raise SystemExit(f"未找到站点配置: {site_name}。可选值: {available}")

    return SiteConfig.from_dict(site_data)


def main() -> int:
    args = build_arg_parser().parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    crawler = CountyOrgCrawler(load_config(args.config, args.site))
    rows = crawler.crawl(max_departments=args.max_departments)
    write_csv(args.output, rows)
    LOGGER.info("完成，CSV: %s", args.output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
