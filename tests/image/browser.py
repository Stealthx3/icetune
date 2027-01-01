# SPDX-License-Identifier: GPL-3.0-or-later
"""The panel in Chrome, as an administrator uses it. Speaks WebDriver itself, so nothing has to be installed: GitHub's
x86_64 runners bring Chrome and its driver. Never on a workstation."""
import base64
import contextlib
import json
import os
import pathlib
import subprocess
import time
import urllib.error
import urllib.request

ELEMENT = "element-6066-11e4-a52e-4f735466cecf"
DRIVER = "http://127.0.0.1:19515"


class Browser:
    def __init__(self, pictures):
        self.pictures, self.at = pathlib.Path(pictures), ""
        self.pictures.mkdir(parents=True, exist_ok=True)

    def ask(self, method, path, body=None):
        data = None if method != "POST" else json.dumps(body or {}).encode()
        request = urllib.request.Request(DRIVER + self.at + path, data, {"Content-Type": "application/json"},
                                         method=method)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.load(response)["value"]
        except urllib.error.HTTPError as err:
            raise LookupError(json.load(err)["value"]["message"].splitlines()[0]) from None

    def open(self):
        options = {"args": ["--headless=new", "--window-size=1000,1200"]}
        made = self.ask("POST", "/session", {"capabilities": {"alwaysMatch": {
            "browserName": "chrome", "goog:chromeOptions": options, "goog:loggingPrefs": {"browser": "ALL"}}}})
        self.at = f"/session/{made['sessionId']}"

    def run(self, script, *args):
        return self.ask("POST", "/execute/sync", {"script": script, "args": args})

    def find(self, xpath, seconds=10) -> str:
        """The first visible match, as soon as there is one."""
        end = time.monotonic() + seconds
        while True:
            for found in self.ask("POST", "/elements", {"using": "xpath", "value": xpath}):
                with contextlib.suppress(LookupError):  # drawn again meanwhile
                    if self.ask("GET", f"/element/{found[ELEMENT]}/displayed"):
                        return found[ELEMENT]
            if time.monotonic() > end:
                raise LookupError(f"not on the page: {xpath}; it says: {self.run('return document.body.innerText')}")
            time.sleep(0.1)

    def click(self, xpath):
        self.ask("POST", f"/element/{self.find(xpath)}/click")

    def press(self, name):
        self.click(f"//button[normalize-space()='{name}' or @aria-label='{name}']")

    def write(self, id, text):
        field = self.find(f"//*[@id='{id}']")
        self.ask("POST", f"/element/{field}/clear")
        self.ask("POST", f"/element/{field}/value", {"text": text})

    def text(self, id) -> str:
        return self.ask("GET", f"/element/{self.find(f'//*[@id={id!r}]')}/text")

    def yes(self):
        self.ask("POST", "/alert/accept")

    def look(self, name, width=1000, dark=False):
        """A picture of the whole page; returns whether it fits the width."""
        def chrome(command, **params):
            return self.ask("POST", "/goog/cdp/execute", {"cmd": command, "params": params})

        chrome("Emulation.setEmulatedMedia", features=[
            {"name": "prefers-color-scheme", "value": "dark" if dark else "light"}])
        chrome("Emulation.setDeviceMetricsOverride", width=width, height=900, deviceScaleFactor=1, mobile=False)
        picture = chrome("Page.captureScreenshot", captureBeyondViewport=True)["data"]
        (self.pictures / f"{name}.png").write_bytes(base64.b64decode(picture))
        fits = self.run("return document.documentElement.scrollWidth <= innerWidth")
        chrome("Emulation.clearDeviceMetricsOverride")
        return fits


def test(address, code, check, status_with):
    """`status_with(token)` asks the client API."""
    driver = subprocess.Popen([os.path.join(os.environ["CHROMEWEBDRIVER"], "chromedriver"), "--port=19515"],
                              stdout=subprocess.DEVNULL)
    page = Browser(os.environ["SCREENSHOTS"])
    try:
        for _ in range(100):
            with contextlib.suppress(OSError):
                page.ask("GET", "/status")
                break
            time.sleep(0.1)
        page.open()
        use(page, address, code, check, status_with)
    except (LookupError, OSError) as err:
        with contextlib.suppress(LookupError, OSError):
            page.look("failed")
        check("the panel works in a browser", False, err)
    finally:
        with contextlib.suppress(LookupError, OSError):
            page.ask("DELETE", "")
        driver.terminate()
        driver.wait(10)


def use(page, address, code, check, status_with):
    page.ask("POST", "/url", {"url": address})
    page.write("code", "WRONG-CODE")
    page.press("Sign in")
    check("browser: a wrong code is refused", "wrong" in page.text("message"))
    page.look("1-sign-in")
    page.write("code", code.lower())
    page.press("Sign in")
    page.find("//li[contains(., 'Test files')]//*[contains(@class, 'ok')]")
    check("browser: the right one signs in, and the connector is shown as ok", True)
    check("browser: page scripts can't read the cookie", page.run("return document.cookie") == "")

    check("browser: the page keeps a key of its own", page.run("return localStorage.length") == 1)
    page.click("//summary[.='Add an app']")
    name = "<img src=x onerror=alert(1)>"
    page.write("client-name", name)
    page.press("Add app")
    token = page.text("token-value")
    check("browser: a new app's token works", status_with(token) == 200)
    check("browser: its name is shown as text", name in page.text("clients"))
    page.look("2-token")
    page.press("Done")
    page.ask("POST", "/refresh")
    page.find(f"//li[contains(., '{name}')]")
    check("browser: the token isn't shown again", token not in page.run("return document.documentElement.outerHTML"))
    page.press(f"Remove {name}")
    page.yes()
    page.find("//*[@id='log']//li[contains(., 'removed an app')]")
    check("browser: removing the app ends its token", status_with(token) == 401)

    page.press("Change Test files")
    page.write("change-fixture-name", "My files")
    page.press("Save and restart it")
    page.find("//li[contains(., 'My files')]//*[contains(@class, 'ok')]", 30)
    check("browser: a changed connector runs again", True)
    page.press("Remove My files")
    page.yes()
    page.find("//*[@id='instances' and contains(., 'No connector yet')]")
    page.click("//summary[.='Add a connector']")
    page.look("3-adding")
    page.write("adding-name", "Test files")
    page.press("Add connector")
    page.find("//li[contains(., 'Test files')]//*[contains(@class, 'ok')]", 30)
    check("browser: a connector can be removed and added", True)
    page.press("Code for another device")
    check("browser: it makes a code for another device", page.text("new-code").count("-") == 3)
    check("browser: the page fits a computer and a phone", page.look("4-panel") and page.look("5-phone", 360)
          and page.look("6-dark", dark=True))
    page.press("Sign out")
    page.find("//input[@id='code']")
    page.ask("POST", "/refresh")
    page.find("//input[@id='code']")
    check("browser: signing out does", page.run("return document.getElementById('clients').innerText") == ""
          and page.run("return localStorage.length") == 0)
    # The refused code and the answers before signing in are expected. Anything else, such as something that the page's
    # content policy blocks, isn't.
    said = [line["message"] for line in page.ask("POST", "/se/log", {"type": "browser"})]
    other = [line for line in said if not any(f"status of {n}" in line for n in (401, 403))]
    check("browser: no error on the page", not other, other)
