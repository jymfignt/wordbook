"""Offline Chromium smoke tests. No real accounts, network requests or persistent browser profile."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

HTML = Path(os.getenv("WORDBOOK_HTML", Path(__file__).with_name("index.html")))
URL = "http://localhost:8123/tools/wordbook/"
PASSWORD = "local-test-password"


def run(browser):
    errors, uploads = [], []
    cloud = {"file": None, "fail_write": False, "fail_read": False}

    def intercept(route):
        request = route.request
        if request.url == URL:
            return route.fulfill(path=HTML, content_type="text/html; charset=utf-8")
        if not request.url.startswith("https://api.github.com/gists/"):
            return route.abort()
        if request.method == "PATCH":
            uploads.append(request.post_data_json["files"]["vw_data.json"]["content"])
            if cloud["fail_write"]:
                return route.fulfill(status=503, body="offline")
            cloud["file"] = uploads[-1]
            return route.fulfill(json={})
        if cloud["fail_read"]:
            return route.fulfill(status=503, body="offline")
        files = {"vw_data.json": {"content": cloud["file"]}} if cloud["file"] else {}
        return route.fulfill(json={"files": files})

    def new_device():
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.set_default_timeout(4000)
        page.route("**/*", intercept)
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.goto(URL)
        return page

    def unlock(page, gist=False):
        page.fill("#pw1", PASSWORD)
        if page.is_visible("#pw2"):
            page.fill("#pw2", PASSWORD)
        if gist:
            page.click("#gistToggle")
            page.fill("#gistId", "fake-id")
            page.fill("#gistToken", "dummy")
        page.click("#gateBtn")
        expect(page.locator("#app")).to_be_visible()

    page = new_device()
    unlock(page)
    assert page.evaluate("parseWordLines('drive v. 驾驶')[0].m") == "驾驶"
    assert page.evaluate("parseWordLines('voice voice')[0].m") == "voice"
    assert page.evaluate("parseWordLines('get up 起床')[0].w") == "get up"
    page.click('[data-tab="settings"]')
    page.fill("#importText", "ability 能力\nAbility 重复\nabandon /əˈbændən/ 放弃")
    page.click("#btnImportText")
    expect(page.locator("#wordCount b")).to_have_text("2")
    page.click('[data-tab="study"]')
    page.click("#card")
    page.keyboard.press("1")
    page.keyboard.press("1")
    page.click('[data-tab="stats"]')
    expect(page.locator("#sCount")).to_have_text("1")
    expect(page.locator("#sWrong")).to_have_text("1")
    page.click('[data-tab="settings"]')
    with TemporaryDirectory() as tmp:
        with page.expect_download() as download:
            page.click("#btnExport")
        backup = Path(tmp) / "backup.json"
        download.value.save_as(backup)
        encrypted = backup.read_text()
        assert "ability" not in encrypted and PASSWORD not in encrypted
        assert json.loads(encrypted)["ct"]

        page.fill("#setGistId", "fake-id")
        page.fill("#setGistToken", "dummy")
        page.click("#btnGistSave")
        expect(page.locator("#toast")).to_contain_text("已同步")
        assert len(uploads) == 1
        # Exporting during the debounce window must leave the pending sync intact.
        with page.expect_download():
            page.fill(".pl-name", "Updated playlist")
            page.click("#btnExport")
        page.wait_for_timeout(2600)
        assert len(uploads) == 2, "backup cancelled the pending Gist sync"
        assert cloud["file"] == page.evaluate("localStorage.getItem('vw_vault_v1')")
        cloud["fail_write"] = True
        page.fill("#importText", "again 再次")
        page.click("#btnImportText")
        expect(page.locator("#toast")).to_contain_text("云端同步失败")
        expect(page.locator("#wordCount b")).to_have_text("3")
        page.reload()
        unlock(page)
        page.click('[data-tab="settings"]')
        expect(page.locator("#wordCount b")).to_have_text("3")
        page.once("dialog", lambda dialog: dialog.accept())
        page.click("#btnGistClear")
        expect(page.locator("#gistStatus")).to_contain_text("未配置")
        count = len(uploads)
        page.wait_for_timeout(1650)
        assert len(uploads) == count, "disconnected but still pushed"

        def confirm_restore(dialog):
            if dialog.type == "prompt":
                dialog.accept(PASSWORD)
            else:
                dialog.accept()

        invalid = Path(tmp) / "invalid.json"
        invalid.write_text('{"salt":"bad","iv":"bad","ct":"bad"}')
        page.on("dialog", confirm_restore)
        page.set_input_files("#fileImport", invalid)
        expect(page.locator("#toast")).to_contain_text("文件损坏")
        expect(page.locator("#wordCount b")).to_have_text("3")
        page.set_input_files("#fileImport", backup)
        expect(page.locator("#gateBtn")).to_be_visible()
        unlock(page)
        page.click('[data-tab="settings"]')
        expect(page.locator("#wordCount b")).to_have_text("2")
        page.click('[data-tab="stats"]')
        expect(page.locator("#sCount")).to_have_text("1")
        page.close()

    second = new_device()
    unlock(second, gist=True)
    expect(second.locator("#card .word")).to_be_visible()
    cloud["fail_read"] = True
    second.reload()
    unlock(second)
    second.click('[data-tab="settings"]')
    expect(second.locator("#gistStatus")).to_contain_text("暂停")
    second.fill("#importText", "offline 离线")
    second.click("#btnImportText")
    expect(second.locator("#toast")).to_contain_text("已暂停")
    assert len(uploads) == count
    # Another browser has edited the remote vault since this device went offline.
    cloud["fail_read"] = cloud["fail_write"] = False
    third = new_device()
    unlock(third, gist=True)
    third.click('[data-tab="settings"]')
    third.fill("#importText", "remote 远程\nextra 额外")
    third.click("#btnImportText")
    expect(third.locator("#toast")).to_contain_text("已同步")
    remote_copy = cloud["file"]
    second.reload()
    unlock(second)
    second.click('[data-tab="settings"]')
    expect(second.locator("#wordCount b")).to_have_text("3", timeout=1000)
    expect(second.locator("#gistStatus")).to_contain_text("冲突")
    second.wait_for_timeout(1700)
    assert cloud["file"] == remote_copy
    second.once("dialog", lambda d: d.accept())
    second.click("#btnGistRefresh")
    expect(second.locator("#wordCount b")).to_have_text("4")
    third.close()
    second.close()
    assert not errors, errors
    print("PASS: import, grading, backup, restore, Gist write failure, disconnect, offline unlock")


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM"))
        try:
            run(browser)
        finally:
            browser.close()
