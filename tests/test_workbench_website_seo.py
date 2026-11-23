from pathlib import Path

from workbench.store import Store
from db_fixture import make_store

FIXTURES = Path(__file__).parent / 'fixtures' / 'website_seo'


def test_website_scan_request_accepts_bare_domain_and_defaults_to_https():
    from workbench.models import WebsiteScanRequest

    request = WebsiteScanRequest(brand_id='hepu', url='hdtjk.com')

    assert request.url == 'https://hdtjk.com'


def test_website_scan_request_preserves_explicit_http_scheme():
    from workbench.models import WebsiteScanRequest

    request = WebsiteScanRequest(brand_id='hepu', url='http://hdtjk.com')

    assert request.url == 'http://hdtjk.com'


def test_website_scan_reads_sitemap_from_domain_root_and_scans_its_pages(monkeypatch):
    import workbench.website_seo as scanner

    requested = []
    robots = 'User-agent: *\nDisallow: /private/\nSitemap: https://example.test/sitemap.xml'
    sitemap = (FIXTURES / 'sitemap.xml').read_text(encoding='utf-8')
    html = (FIXTURES / 'page.html').read_text(encoding='utf-8')

    def fetch(url, _budget=None):
        requested.append(url)
        if url == 'https://example.test/robots.txt':
            return url, 'text/plain', robots
        if url == 'https://example.test/sitemap.xml':
            return url, 'application/xml', sitemap
        return url, 'text/html', html

    monkeypatch.setattr(scanner, '_fetch', fetch)
    result = scanner.analyze_website('https://example.test/contact')

    assert 'https://example.test/robots.txt' in requested
    assert 'https://example.test/sitemap.xml' in requested
    assert 'https://example.test/contact' not in requested
    assert 'https://example.test/private/secret' not in requested
    assert result['url'] == 'https://example.test/'
    assert result['pages_checked'] == 2
    assert result['sitemap_urls'] == 3
    assert any('robots.txt 禁止' in error for error in result['errors'])


def test_page_text_and_structured_data_ignore_script_and_style_content():
    from workbench.website_seo import PageParser

    parser = PageParser()
    parser.feed('<html><head><title>团队介绍</title></head><body><style>fake words here</style>'
                '<script>fake schema text text</script><h1>团队</h1><p>可见正文内容</p>'
                '<script type="application/ld+json">{"@context":"https://schema.org",'
                '"@type":"Organization"}</script></body></html>')

    assert parser.title == '团队介绍'
    assert 'fake' not in ' '.join(parser.text)
    assert parser.word_count == 8
    assert parser.schema is True


def test_public_connection_pins_socket_to_the_validated_ip(monkeypatch):
    import socket

    import workbench.website_seo as scanner

    connected = []
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *_args, **_kwargs: [
        (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('93.184.216.34', 443)),
    ])
    monkeypatch.setattr(socket, 'create_connection', lambda address, timeout: connected.append((address, timeout)) or object())

    scanner._connect_public('example.test', 443, 3.0)

    assert connected == [(('93.184.216.34', 443), 3.0)]


def test_public_connection_rejects_a_dns_answer_that_mixes_public_and_private_ips(monkeypatch):
    import socket

    import workbench.website_seo as scanner

    monkeypatch.setattr(socket, 'getaddrinfo', lambda *_args, **_kwargs: [
        (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('93.184.216.34', 80)),
        (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('127.0.0.1', 80)),
    ])

    try:
        scanner._connect_public('mixed.example.test', 80, 3.0)
    except ValueError as exc:
        assert '非公网' in str(exc)
    else:
        raise AssertionError('mixed DNS answers must be rejected')


def test_fetch_stops_before_opening_a_connection_when_scan_deadline_passed(monkeypatch):
    import workbench.website_seo as scanner

    opened = []
    monkeypatch.setattr(scanner, '_connect_public', lambda *_args: opened.append(True))

    try:
        scanner._fetch('https://example.test/', {'deadline': 0.0, 'bytes': 0})
    except ValueError as exc:
        assert '总时限' in str(exc)
    else:
        raise AssertionError('expired scan deadline should stop network access')

    assert opened == []


def test_fetch_rejects_a_response_that_exceeds_remaining_scan_byte_budget(monkeypatch):
    import email.message

    import workbench.website_seo as scanner

    class Response:
        status = 200

        def __init__(self):
            self.headers = email.message.Message()
            self.headers['Content-Type'] = 'text/html; charset=utf-8'

        def read1(self, size):
            return b'x' * size

    class Connection:
        class Socket:
            def settimeout(self, _timeout): pass
        sock = Socket()
        def __init__(self, *_args, **_kwargs): pass
        def request(self, *_args, **_kwargs): pass
        def getresponse(self): return Response()
        def close(self): pass

    monkeypatch.setattr(scanner, '_PinnedHTTPConnection', Connection)
    monkeypatch.setattr(scanner, 'MAX_TOTAL_BYTES', 4)

    try:
        scanner._fetch('http://example.test/', {'deadline': scanner.time.monotonic() + 5, 'bytes': 0})
    except ValueError as exc:
        assert '总读取上限' in str(exc)
    else:
        raise AssertionError('response exceeding scan byte budget must be rejected')


def test_fetch_stops_a_slow_stream_when_the_overall_scan_deadline_expires(monkeypatch):
    import email.message

    import workbench.website_seo as scanner

    clock = [0.0]
    monkeypatch.setattr(scanner.time, 'monotonic', lambda: clock[0])

    class Response:
        status = 200

        def __init__(self):
            self.headers = email.message.Message()
            self.headers['Content-Type'] = 'text/html; charset=utf-8'
            self.calls = 0

        def read1(self, _size):
            self.calls += 1
            if self.calls == 1:
                clock[0] = 1.0
                return b'a'
            clock[0] = 3.0
            return b'b'

    response = Response()

    class Connection:
        class Socket:
            def settimeout(self, _timeout): pass
        sock = Socket()
        def __init__(self, *_args, **_kwargs): pass
        def request(self, *_args, **_kwargs): pass
        def getresponse(self): return response
        def close(self): pass

    monkeypatch.setattr(scanner, '_PinnedHTTPConnection', Connection)

    try:
        scanner._fetch('http://example.test/', {'deadline': 2.0, 'bytes': 0})
    except ValueError as exc:
        assert '总时限' in str(exc)
    else:
        raise AssertionError('slow response must stop at the overall scan deadline')
    assert response.calls == 2


def test_website_scan_can_become_separate_manual_review_task(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import workbench.api as api_module
    from workbench.api import create_app

    class Runtime:
        demo = False
        def health(self): return {'status': 'ok', 'demo': False, 'worker_alive': False}
        def capabilities(self): return {}

    monkeypatch.setattr(api_module, 'analyze_website', lambda url: {
        'url': url, 'pages_checked': 2, 'sitemap_urls': 2,
        'scores': {'seo': 62, 'geo': 48},
        'findings': [{'category': 'seo', 'severity': 'high', 'title': '缺少 canonical', 'url': url, 'recommendation': '补充规范链接'}],
        'pages': [], 'errors': []})
    client = TestClient(create_app(make_store(tmp_path / 'test.db'), Runtime()), base_url='http://localhost')
    scan = client.post('/api/website-seo/scans', json={'brand_id': 'hepu', 'url': 'https://example.com'}).json()
    assert scan['scores']['seo'] == 62
    task = client.post(f"/api/website-seo/scans/{scan['id']}/task", json={'finding_index': 0}).json()
    assert task['status'] == 'pending_review'
    assert task['action_type'] == 'optimize_website'
    assert task['website_scan_id'] == scan['id']
    assert task['diagnosis_id'] is None
    repeated = client.post(f"/api/website-seo/scans/{scan['id']}/task", json={'finding_index': 0}).json()
    assert repeated['id'] == task['id']
    assert client.get('/api/website-seo/scans').json()[0]['id'] == scan['id']
