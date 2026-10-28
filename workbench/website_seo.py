"""Read-only public website SEO/GEO inspection with bounded, same-site crawling."""
from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import re
import socket
import ssl
import threading
import time
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import ClassVar
from urllib.parse import urlencode, urljoin, urlparse, urlunparse
from urllib.robotparser import RobotFileParser

MAX_BYTES = 2_000_000
MAX_TOTAL_BYTES = 10_000_000
MAX_PAGES = 50
MAX_SITEMAPS = 20
MAX_SCAN_SECONDS = 30
TIMEOUT = 8
USER_AGENT = 'GEO-Monitor-Website-Audit/1.0'
_FAKE_IPV4_NETWORK = ipaddress.ip_network('198.18.0.0/15')
_FAKE_IPV6_NETWORK = ipaddress.ip_network('2001:2::/48')
_DOH_HOST = 'cloudflare-dns.com'
_DOH_IP = '1.1.1.1'
_DNS_CACHE = {}
_DNS_CACHE_LOCK = threading.Lock()


class PageParser(HTMLParser):
    IGNORED_TAGS: ClassVar[set[str]] = {'script', 'style', 'noscript', 'svg'}

    def __init__(self):
        super().__init__()
        self.title = ''
        self.description = ''
        self.canonical = ''
        self.robots = ''
        self.h1 = 0
        self.headings = []
        self.schema = False
        self.text = []
        self.main_text = []
        self.links = []
        self._main_depth = 0
        self._title = False
        self._heading = None
        self._in_head = False
        self._ignored = []
        self._jsonld = False
        self._jsonld_text = []

    @property
    def word_count(self):
        # Count Chinese characters and Latin/digit words separately so Chinese text
        # does not collapse into one token under Python's Unicode \w handling.
        return len(re.findall(r'[A-Za-z0-9]+|[\u3400-\u9fff]', ' '.join(self.text)))

    @property
    def body(self):
        """Prefer the semantic article area, retaining visible text when absent."""
        return '\n'.join(self.main_text or self.text).strip()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in self.IGNORED_TAGS:
            self._ignored.append(tag)
            if tag == 'script' and 'ld+json' in (attrs.get('type') or '').lower():
                self._jsonld = True
                self._jsonld_text = []
            return
        if self._ignored:
            return
        if tag in ('main', 'article'):
            self._main_depth += 1
        if tag == 'a' and attrs.get('href'):
            self.links.append(attrs['href'])
        if tag == 'head':
            self._in_head = True
        if tag == 'title':
            self._title = True
        if tag in ('h1', 'h2', 'h3'):
            self._heading = tag
            if tag == 'h1':
                self.h1 += 1
        if tag == 'meta':
            name = (attrs.get('name') or '').lower()
            if name == 'description':
                self.description = attrs.get('content', '')
            if name == 'robots':
                self.robots = attrs.get('content', '')
        if tag == 'link' and 'canonical' in (attrs.get('rel') or '').lower().split():
            self.canonical = attrs.get('href', '')

    def handle_endtag(self, tag):
        if tag in self.IGNORED_TAGS:
            if tag == 'script' and self._jsonld:
                try:
                    value = json.loads(''.join(self._jsonld_text))
                except (json.JSONDecodeError, TypeError):
                    value = None
                if _has_schema_type(value):
                    self.schema = True
                self._jsonld = False
                self._jsonld_text = []
            if tag in self._ignored:
                self._ignored.remove(tag)
            return
        if self._heading == tag:
            self._heading = None
        if tag in ('main', 'article'):
            self._main_depth = max(0, self._main_depth - 1)
        if tag == 'title':
            self._title = False
        if tag == 'head':
            self._in_head = False

    def handle_data(self, data):
        value = data.strip()
        if not value:
            return
        if self._title:
            self.title += value
        if self._jsonld:
            self._jsonld_text.append(data)
        if self._ignored or self._in_head:
            return
        if self._heading:
            self.headings.append({'level': self._heading, 'text': value[:300]})
        self.text.append(value)
        if self._main_depth:
            self.main_text.append(value)


def _has_schema_type(value):
    if isinstance(value, list):
        return any(_has_schema_type(item) for item in value)
    if not isinstance(value, dict):
        return False
    context = value.get('@context', '')
    context_values = context.values() if isinstance(context, dict) else [context]
    schema_context = any(isinstance(item, str) and 'schema.org' in item for item in context_values)
    return schema_context and bool(value.get('@type') or value.get('@graph'))


def _origin(parsed):
    port = parsed.port or (443 if parsed.scheme == 'https' else 80)
    return parsed.scheme.lower(), (parsed.hostname or '').rstrip('.').lower(), port


def _same_origin(url, origin):
    try:
        return _origin(urlparse(url)) == origin
    except ValueError:
        return False


def _resolve_public_ip(host, port):
    try:
        records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        addresses = {ipaddress.ip_address(item[4][0].split('%', 1)[0]) for item in records}
    except (OSError, ValueError) as exc:
        raise ValueError('官网域名无法解析，请检查网址或网络') from exc
    if addresses and any(_is_fake_ip(address) for address in addresses):
        addresses = _resolve_fake_ip(host)
    if not addresses or any(not address.is_global for address in addresses):
        raise ValueError('官网地址解析到非公网网络，已拒绝访问')
    return min(addresses, key=lambda address: (address.version != 4, str(address)))


def _is_fake_ip(address):
    return ((address.version == 4 and address in _FAKE_IPV4_NETWORK)
            or (address.version == 6 and address in _FAKE_IPV6_NETWORK))


class _PinnedDNSHTTPSConnection(http.client.HTTPSConnection):
    """Reach the DoH service by a fixed public IP while validating its TLS name."""

    def connect(self):
        raw_socket = socket.create_connection((_DOH_IP, self.port), timeout=self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw_socket, server_hostname=_DOH_HOST)
        except (OSError, ssl.SSLError):
            raw_socket.close()
            raise


def _query_public_dns(host, record_type, timeout):
    query = urlencode({'name': host, 'type': record_type})
    connection = _PinnedDNSHTTPSConnection(_DOH_HOST, 443, timeout=min(timeout, 4.0))
    try:
        connection.request('GET', f'/dns-query?{query}', headers={
            'Accept': 'application/dns-json',
            'Host': _DOH_HOST,
            'User-Agent': USER_AGENT,
            'Connection': 'close',
        })
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError(f'公网 DNS 查询失败（HTTP {response.status}）')
        body = response.read(65_537)
        if len(body) > 65_536:
            raise ValueError('公网 DNS 响应超过大小限制')
        try:
            payload = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ValueError('公网 DNS 返回了无法识别的响应') from exc
        if not isinstance(payload, dict):
            raise TypeError('公网 DNS 返回了无法识别的响应')
        if payload.get('Status') != 0:
            raise ValueError(f'公网 DNS 查询失败（状态码 {payload.get("Status")}）')
        expected_type = 1 if record_type == 'A' else 28
        raw_answers = payload.get('Answer', [])
        if not isinstance(raw_answers, list):
            raise TypeError('公网 DNS 返回了无法识别的响应')
        answers = [item for item in raw_answers
                   if isinstance(item, dict) and item.get('type') == expected_type]
        addresses = set()
        for answer in answers:
            try:
                addresses.add(ipaddress.ip_address(answer.get('data', '')))
            except ValueError as exc:
                raise ValueError('公网 DNS 返回了无效 IP 地址') from exc
        ttl = min((max(1, int(item.get('TTL', 30))) for item in answers), default=30)
        return addresses, ttl
    except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
        raise ValueError(f'公网 DNS 查询失败：{exc}') from exc
    finally:
        connection.close()


def _resolve_fake_ip(host):
    cache_key = host.rstrip('.').lower()
    now = time.monotonic()
    with _DNS_CACHE_LOCK:
        cached = _DNS_CACHE.get(cache_key)
        if cached and cached[0] > now:
            return set(cached[1])

    addresses = set()
    ttls = []
    try:
        for record_type in ('A', 'AAAA'):
            found, ttl = _query_public_dns(cache_key, record_type, TIMEOUT)
            addresses.update(found)
            if found:
                ttls.append(ttl)
    except (TypeError, ValueError) as exc:
        raise ValueError(f'本机 DNS 返回了代理 Fake-IP，改用公网 DNS 仍失败：{exc}') from exc

    if not addresses:
        raise ValueError('本机 DNS 返回了代理 Fake-IP，公网 DNS 未返回 A/AAAA 地址')
    if any(not address.is_global for address in addresses):
        raise ValueError('官网地址解析到非公网网络，已拒绝访问')

    expires_at = now + min(min(ttls or [30]), 600)
    with _DNS_CACHE_LOCK:
        if len(_DNS_CACHE) >= 128:
            oldest_key = min(_DNS_CACHE, key=lambda key: _DNS_CACHE[key][0])
            _DNS_CACHE.pop(oldest_key, None)
        _DNS_CACHE[cache_key] = (expires_at, frozenset(addresses))
    return addresses


def _connect_public(host, port, timeout):
    # Connect directly to the address that was checked. Do not let the HTTP
    # client perform a second DNS lookup between validation and connection.
    address = _resolve_public_ip(host, port)
    try:
        return socket.create_connection((str(address), port), timeout=timeout)
    except OSError as exc:
        raise ValueError(f'官网连接失败：{exc}') from exc


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def connect(self):
        self.sock = _connect_public(self.host, self.port, self.timeout)


class _PinnedHTTPSConnection(_PinnedHTTPConnection):
    def connect(self):
        raw_socket = _connect_public(self.host, self.port, self.timeout)
        try:
            self.sock = ssl.create_default_context().wrap_socket(raw_socket, server_hostname=self.host)
        except (OSError, ssl.SSLError) as exc:
            raw_socket.close()
            raise ValueError(f'官网 HTTPS 证书或连接无效：{exc}') from exc


def _remaining(budget):
    remaining = budget['deadline'] - time.monotonic()
    if remaining <= 0:
        raise ValueError('扫描已达到 30 秒总时限，已停止继续读取')
    if budget['bytes'] >= MAX_TOTAL_BYTES:
        raise ValueError('扫描已达到 10 MB 总读取上限，已停止继续读取')
    return remaining


def _fetch(url, budget=None):
    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('只支持不含账号密码的 HTTP(S) 官网网址')
    if parsed.hostname.rstrip('.').lower() in ('localhost',) or parsed.hostname.lower().endswith(('.localhost', '.local')):
        raise ValueError('只允许访问公网网站')
    budget = budget or {'deadline': time.monotonic() + MAX_SCAN_SECONDS, 'bytes': 0}
    remaining = _remaining(budget)
    timeout = min(TIMEOUT, remaining)
    port = parsed.port or (443 if parsed.scheme == 'https' else 80)
    connection_type = _PinnedHTTPSConnection if parsed.scheme == 'https' else _PinnedHTTPConnection
    connection = connection_type(parsed.hostname, port, timeout=timeout)
    path = parsed.path or '/'
    if parsed.query:
        path += '?' + parsed.query
    host_header = parsed.netloc
    try:
        connection.request('GET', path, headers={
            'User-Agent': USER_AGENT,
            'Accept': 'text/html,application/xml,text/plain;q=0.8',
            'Host': host_header,
        })
        response = connection.getresponse()
        if 300 <= response.status < 400:
            raise ValueError(f'网站返回跳转（HTTP {response.status}），请直接输入最终官网地址')
        if response.status >= 400:
            raise ValueError(f'网页访问失败（HTTP {response.status}）')
        remaining_bytes = MAX_TOTAL_BYTES - budget['bytes']
        chunks = []
        size = 0
        while True:
            remaining = _remaining(budget)
            if not getattr(response, 'will_close', False) and connection.sock:
                connection.sock.settimeout(min(TIMEOUT, remaining))
            chunk_limit = min(64_000, MAX_BYTES - size + 1, remaining_bytes - size + 1)
            chunk = response.read1(chunk_limit)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
            budget['bytes'] += len(chunk)
            if size > MAX_BYTES:
                raise ValueError('网页超过 2 MB 扫描上限')
            if size > remaining_bytes:
                raise ValueError('扫描已达到 10 MB 总读取上限，已停止继续读取')
        _remaining(budget)
        data = b''.join(chunks)
        headers = response.headers
        charset = headers.get_content_charset() or 'utf-8'
        try:
            return url, headers.get_content_type(), data.decode(charset, errors='replace')
        except LookupError as exc:
            raise ValueError('网页声明了无法识别的字符编码') from exc
    except TimeoutError as exc:
        if time.monotonic() >= budget['deadline']:
            raise ValueError('扫描已达到 30 秒总时限，已停止继续读取') from exc
        raise ValueError(f'网页访问超时（单次上限 {TIMEOUT} 秒）') from exc
    except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
        raise ValueError(f'网页访问失败：{exc}') from exc
    finally:
        connection.close()


def _normalize(url):
    parsed = urlparse(url)
    return urlunparse((parsed.scheme.lower(), parsed.netloc, '/', '', '', ''))


def _parse_sitemap(body):
    doc = ET.fromstring(body)
    is_index = doc.tag.rsplit('}', 1)[-1].lower() == 'sitemapindex'
    locations = [element.text.strip() for element in doc.iter()
                 if element.tag.rsplit('}', 1)[-1].lower() == 'loc' and element.text and element.text.strip()]
    return is_index, locations


def analyze_website(url):
    root_url = _normalize(url)
    root = urlparse(root_url)
    origin = _origin(root)
    budget = {'deadline': time.monotonic() + MAX_SCAN_SECONDS, 'bytes': 0}
    errors, findings, pages, skipped = [], [], [], []
    sitemap_candidates = [urljoin(root_url, 'sitemap.xml')]
    robots = ''
    try:
        _, _, robots = _fetch(urljoin(root_url, 'robots.txt'), budget)
        sitemap_candidates.extend(re.findall(r'(?im)^\s*sitemap:\s*(\S+)', robots))
    except ValueError as exc:
        errors.append(f'robots.txt：{exc}')
        if 'HTTP 401' in str(exc) or 'HTTP 403' in str(exc):
            raise ValueError('robots.txt 访问被拒绝，已停止扫描') from exc

    robots_policy = RobotFileParser()
    robots_policy.set_url(urljoin(root_url, 'robots.txt'))
    robots_policy.parse(robots.splitlines())

    urls = []
    if robots_policy.can_fetch(USER_AGENT, root_url):
        urls.append(root_url)
    else:
        errors.append(f'robots.txt 禁止抓取：{root_url}')
    sitemap_page_urls = set()
    seen_maps = set()
    map_queue = list(sitemap_candidates)
    while map_queue and len(seen_maps) < MAX_SITEMAPS and len(urls) < MAX_PAGES:
        try:
            _remaining(budget)
        except ValueError as exc:
            errors.append(str(exc))
            break
        sitemap = map_queue.pop(0)
        if sitemap in seen_maps:
            continue
        seen_maps.add(sitemap)
        if not _same_origin(sitemap, origin):
            skipped.append({'url': sitemap, 'reason': '站点地图不属于本次官网同源范围'})
            continue
        if not robots_policy.can_fetch(USER_AGENT, sitemap):
            skipped.append({'url': sitemap, 'reason': 'robots.txt 禁止读取站点地图'})
            continue
        try:
            _, content_type, body = _fetch(sitemap, budget)
            if 'xml' not in content_type and not body.lstrip().startswith('<'):
                continue
            is_index, locations = _parse_sitemap(body)
            for location in locations:
                candidate = urljoin(sitemap, location)
                if not _same_origin(candidate, origin):
                    skipped.append({'url': candidate, 'reason': '链接不属于本次官网同源范围'})
                    continue
                candidate = _normalize_page(candidate)
                if is_index:
                    if candidate not in seen_maps and candidate not in map_queue:
                        map_queue.append(candidate)
                else:
                    sitemap_page_urls.add(candidate)
                    allowed = robots_policy.can_fetch(USER_AGENT, candidate)
                    if not allowed:
                        errors.append(f'robots.txt 禁止抓取：{candidate}')
                        skipped.append({'url': candidate, 'reason': 'robots.txt 禁止抓取'})
                    elif candidate not in urls and len(urls) < MAX_PAGES:
                        urls.append(candidate)
                    elif candidate not in urls:
                        skipped.append({'url': candidate, 'reason': '已达到页面数量上限'})
        except (ValueError, ET.ParseError) as exc:
            errors.append(f'sitemap：{exc}')
            if budget['bytes'] >= MAX_TOTAL_BYTES or time.monotonic() >= budget['deadline']:
                break

    page_index = 0
    while page_index < len(urls) and page_index < MAX_PAGES:
        page_url = urls[page_index]
        page_index += 1
        try:
            _remaining(budget)
            final_url, content_type, body = _fetch(page_url, budget)
            if 'html' not in content_type:
                skipped.append({'url': page_url, 'reason': '不是公开 HTML 页面'})
                continue
            parser = PageParser()
            try:
                parser.feed(body)
            except (ValueError, AssertionError) as exc:
                raise ValueError('网页 HTML 无法解析，请检查该页面') from exc
            canonical = urljoin(final_url, parser.canonical) if parser.canonical else ''
            canonical_parts = urlparse(canonical)
            canonical_safe = (canonical if _same_origin(canonical, origin)
                              and not canonical_parts.username and not canonical_parts.password else final_url)
            page_body = parser.body
            page = {'url': final_url, 'title': parser.title, 'description': parser.description,
                    'canonical': urljoin(final_url, parser.canonical) if parser.canonical else '',
                    'canonical_normalized': _normalize_page(canonical_safe),
                    'body': page_body, 'summary': page_body[:500],
                    'content_hash': hashlib.sha256(page_body.encode('utf-8')).hexdigest(),
                    'read_at': datetime.now(UTC).isoformat(),
                    'robots': parser.robots, 'h1_count': parser.h1, 'headings': parser.headings[:30],
                    'structured_data': parser.schema, 'word_count': parser.word_count}
            pages.append(page)
            # Sitemaps remain the first source; links cover public sites without one.
            for href in parser.links:
                candidate = urljoin(final_url, href)
                if not _same_origin(candidate, origin):
                    continue
                candidate = _normalize_page(candidate)
                if candidate in urls:
                    continue
                if not robots_policy.can_fetch(USER_AGENT, candidate):
                    skipped.append({'url': candidate, 'reason': 'robots.txt 禁止抓取'})
                elif len(urls) < MAX_PAGES:
                    urls.append(candidate)
                else:
                    skipped.append({'url': candidate, 'reason': '已达到页面数量上限'})
            if not page['title']:
                findings.append({'category': 'seo', 'severity': 'high', 'title': '缺少页面标题', 'url': final_url, 'recommendation': '为页面设置准确且唯一的 title。'})
            if not page['description']:
                findings.append({'category': 'seo', 'severity': 'medium', 'title': '缺少元描述', 'url': final_url, 'recommendation': '补充概括页面内容的 meta description。'})
            if not page['canonical']:
                findings.append({'category': 'seo', 'severity': 'medium', 'title': '缺少 canonical', 'url': final_url, 'recommendation': '为页面声明规范 URL，避免重复页面信号分散。'})
            if page['h1_count'] != 1:
                findings.append({'category': 'seo', 'severity': 'medium', 'title': 'H1 数量不为 1', 'url': final_url, 'recommendation': '使用一个清晰的 H1 表达页面主题。'})
            if not page['structured_data']:
                findings.append({'category': 'geo', 'severity': 'medium', 'title': '缺少有效的 Schema.org JSON-LD', 'url': final_url, 'recommendation': '检查结构化数据是否为有效 JSON，并包含 Schema.org 上下文和类型。'})
            if page['word_count'] < 100:
                findings.append({'category': 'geo', 'severity': 'low', 'title': '正文可读信息较少', 'url': final_url, 'recommendation': '核对页面是否包含清楚、可核验的主体信息和服务说明。'})
        except ValueError as exc:
            errors.append(f'{page_url}：{exc}')
            if budget['bytes'] >= MAX_TOTAL_BYTES or time.monotonic() >= budget['deadline']:
                break
    if not pages:
        raise ValueError('没有成功读取任何公开 HTML 页面；' + '；'.join(errors[:3]))

    seo_checks = sum(4 for _ in pages)
    seo_passed = sum(sum((bool(page['title']), bool(page['description']), bool(page['canonical']), page['h1_count'] == 1)) for page in pages)
    geo_checks = sum(2 for _ in pages)
    geo_passed = sum(sum((page['structured_data'], page['word_count'] >= 100)) for page in pages)
    return {'url': root_url, 'pages_checked': len(pages), 'sitemap_urls': len(sitemap_page_urls),
            'scores': {'seo': round(100 * seo_passed / max(1, seo_checks)),
                       'geo': round(100 * geo_passed / max(1, geo_checks))},
            'findings': findings, 'pages': pages, 'errors': errors,
            'skipped': skipped, 'status': 'partial' if errors or skipped else 'completed'}


def _normalize_page(url):
    parsed = urlparse(url)
    host = (parsed.hostname or '').rstrip('.').lower()
    if ':' in host:
        host = f'[{host}]'
    port = parsed.port
    if port and port != (443 if parsed.scheme.lower() == 'https' else 80):
        host += f':{port}'
    return urlunparse((parsed.scheme.lower(), host, parsed.path or '/', '', parsed.query, ''))
