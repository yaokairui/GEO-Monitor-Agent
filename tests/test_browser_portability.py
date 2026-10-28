import pytest

from scripts import browser


def test_windows_chrome_can_be_discovered_outside_path(tmp_path, monkeypatch):
    location = tmp_path / 'Program Files' / 'Google' / 'Chrome' / 'Application' / 'chrome.exe'
    location.parent.mkdir(parents=True)
    location.write_bytes(b'')
    monkeypatch.setattr(browser.sys, 'platform', 'win32')
    monkeypatch.setenv('PROGRAMFILES', str(tmp_path / 'Program Files'))
    monkeypatch.setenv('PROGRAMFILES(X86)', '')
    monkeypatch.setenv('LOCALAPPDATA', '')
    monkeypatch.setattr('shutil.which', lambda *args: None)
    assert browser.find_chrome() == str(location)


def test_missing_chrome_reports_actionable_error(monkeypatch):
    monkeypatch.setattr(browser.sys, 'platform', 'win32')
    for key in ('PROGRAMFILES', 'PROGRAMFILES(X86)', 'LOCALAPPDATA'):
        monkeypatch.setenv(key, '')
    monkeypatch.setattr('shutil.which', lambda *args: None)
    with pytest.raises(FileNotFoundError, match='Chrome'):
        browser.find_chrome()


def test_non_macos_window_control_does_not_execute_applescript(monkeypatch):
    monkeypatch.setattr(browser.sys, 'platform', 'win32')
    monkeypatch.setattr(browser, 'cdp_alive', lambda: True)
    monkeypatch.setattr(browser.subprocess, 'run', lambda *args, **kwargs: pytest.fail('macOS command on Windows'))
    assert browser.set_window_visible(True) is False


def test_attaching_to_existing_chrome_disables_playwright_default_overrides():
    calls = []

    class Chromium:
        @staticmethod
        def connect_over_cdp(url, **kwargs):
            calls.append((url, kwargs))
            return 'connected-browser'

    class Playwright:
        chromium = Chromium()

    result = browser.attach_playwright(Playwright(), timeout=5000)

    assert result == 'connected-browser'
    assert calls == [(browser.CDP_URL, {'timeout': 5000, 'no_defaults': True})]
