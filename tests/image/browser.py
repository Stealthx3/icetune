# SPDX-License-Identifier: GPL-3.0-or-later
"""The panel and the test player in Chrome, as people use them, and a look at Firefox. Speaks WebDriver itself, so
nothing has to be installed: GitHub's x86_64 runners bring the browsers and their drivers. Never on a workstation."""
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
TAB, ENTER = "\ue004", "\ue007"
DRIVER = "http://127.0.0.1:19515"


class Browser:
    driver = ("CHROMEWEBDRIVER", "chromedriver")
    wish = {"browserName": "chrome", "goog:loggingPrefs": {"browser": "ALL"},
            "goog:chromeOptions": {"args": ["--headless=new", "--window-size=1000,1200"]}}

    def __init__(self, pictures):
        self.pictures, self.at = pathlib.Path(pictures), ""
        self.pictures.mkdir(parents=True, exist_ok=True)

    def ask(self, method, path, body=None, seconds=30):
        data = None if method != "POST" else json.dumps(body or {}).encode()
        request = urllib.request.Request(DRIVER + self.at + path, data, {"Content-Type": "application/json"},
                                         method=method)
        try:
            with urllib.request.urlopen(request, timeout=seconds) as response:
                return json.load(response)["value"]
        except urllib.error.HTTPError as err:
            said = err.read().decode()
            with contextlib.suppress(ValueError):
                said = json.loads(said)["value"]["message"]
            raise LookupError(f"{err.code} {said}".splitlines()[0]) from None

    def open(self):
        made = self.ask("POST", "/session", {"capabilities": {"alwaysMatch": self.wish}},
                        seconds=120)  # a browser's first start can be slow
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

    def focus(self) -> str:
        return self.run("return document.activeElement.id")

    def keys(self, *keys):
        """Real key presses, wherever the focus is."""
        self.ask("POST", "/actions", {"actions": [{"type": "key", "id": "keys", "actions": [
            {"type": kind, "value": key} for key in keys for kind in ("keyDown", "keyUp")]}]})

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


class Firefox(Browser):
    driver = ("GECKOWEBDRIVER", "geckodriver")
    wish = {"browserName": "firefox", "moz:firefoxOptions": {"args": ["-headless"]}}


def test(name, use, check, kind=Browser):
    """Runs `use(page)` in a browser of its own."""
    place, program = kind.driver
    driver = subprocess.Popen([os.path.join(os.environ[place], program), "--port=19515"], stdout=subprocess.DEVNULL)
    page = kind(os.environ["SCREENSHOTS"])
    try:
        for _ in range(100):
            with contextlib.suppress(OSError):
                page.ask("GET", "/status")
                break
            time.sleep(0.1)
        page.open()
        use(page)
    except (LookupError, OSError) as err:
        with contextlib.suppress(LookupError, OSError):
            page.look(f"{name}-failed")
        check(f"the {name} works in a browser", False, err)
    finally:
        with contextlib.suppress(LookupError, OSError):
            if page.at:
                page.ask("DELETE", "")
        driver.terminate()
        driver.wait(10)


def panel(page, address, new_code, check, status_with):
    """`status_with(token)` asks the client API."""
    page.ask("POST", "/url", {"url": address})
    page.write("code", "WRONG-CODE")
    page.press("Sign in")
    check("browser: a wrong code is refused", "wrong" in page.ask(
        "GET", f"/element/{page.find('//form//p[@role=\"alert\"]')}/text"))
    page.look("panel-1-sign-in")
    page.write("code", new_code().lower())
    page.press("Sign in")
    page.find("//li[contains(., 'Test files')]//*[contains(@class, 'ok')]")
    check("browser: the right one signs in, and the connector is shown as ok", True)
    check("browser: page scripts can't read the cookie", page.run("return document.cookie") == "")

    check("browser: the page keeps a key of its own", page.run("return localStorage.length") == 1)
    page.click("//summary[.='Add an app']")
    name = "<img src=x onerror=alert(1)>"
    page.write("client-name", "   ")
    page.press("Add app")
    page.find("//input[@id='client-name' and @aria-invalid='true']/following-sibling::p[1][@role='alert']")
    check("browser: an error is shown at its field, which has the focus", page.focus() == "client-name", page.focus())
    page.look("panel-7-error")
    page.write("client-name", name)
    page.press("Add app")
    token = page.text("token-value")
    check("browser: a new app's token works", status_with(token) == 200)
    check("browser: its name is shown as text", name in page.text("clients"))
    page.look("panel-2-token")
    page.press("Copy")
    page.find("//*[@id='token-copied' and string-length() > 5]")
    check("browser: copying says what it did", True)
    page.press("Done")
    page.ask("POST", "/refresh")
    page.find(f"//li[contains(., '{name}')]")
    check("browser: the token isn't shown again", token not in page.run("return document.documentElement.outerHTML"))
    page.press(f"Remove {name}")
    page.yes()
    page.find("//*[@id='log']//li[contains(., 'removed an app')]")
    check("browser: removing the app ends its token", status_with(token) == 401)
    check("browser: the focus then is on the list's title", page.focus() == "apps-title", page.focus())

    page.press("Change Test files")
    page.write("change-fixture-name", "My files")
    page.press("Save and restart it")
    page.find("//li[contains(., 'My files')]//*[contains(@class, 'ok')]", 30)
    check("browser: a changed connector runs again", True)
    page.press("Remove My files")
    page.yes()
    page.find("//*[@id='instances' and contains(., 'No connector yet')]")
    page.click("//summary[.='Add a connector']")
    page.look("panel-3-adding")
    page.write("adding-name", "Test files")
    page.press("Add connector")
    page.find("//*[@id='used-before']//button[.='Use fixture-2 instead']")
    check("browser: an id that was used before is asked about", "was used before" in page.text("used-before"))
    check("browser: the question fits a phone", page.look("panel-8-used-before", 360))
    page.press("Go on with fixture")
    page.find("//li[contains(., 'Test files')]//*[contains(@class, 'ok')]", 30)
    check("browser: a connector can be removed and added", True)
    page.press("Code for another device")
    check("browser: it makes a code for another device", page.text("new-code").count("-") == 3)
    check("browser: the page fits a computer and a phone", page.look("panel-4-panel")
          and page.look("panel-5-phone", 360) and page.look("panel-6-dark", dark=True))
    page.press("Sign out")
    page.find("//input[@id='code']")
    page.ask("POST", "/refresh")
    page.find("//input[@id='code']")
    check("browser: signing out does", page.run("return document.getElementById('clients').innerText") == ""
          and page.run("return localStorage.length") == 0)

    first = page.ask("GET", "/window")
    page.ask("POST", "/window", {"handle": page.ask("POST", "/window/new", {"type": "tab"})["handle"]})
    page.ask("POST", "/url", {"url": address})
    page.find("//input[@id='code']")
    check("browser: the code field has the focus", page.focus() == "code", page.focus())
    page.keys(*new_code(), ENTER)
    page.find("//h2[@id='apps-title']")
    check("browser: signing in works by keyboard alone, and goes on at the first title", page.focus() == "apps-title",
          page.focus())
    page.keys(*[TAB] * 2, ENTER)  # past the one app's button, to "Add an app"
    page.find("//input[@id='client-name']")
    check("browser: and so does the page behind it", True)
    page.ask("POST", "/window", {"handle": first})
    page.find("//h2[@id='apps-title']")
    check("browser: the other tab is signed in without being reloaded", True)
    silent(page, check)


def secret_settings(page, address, code, check, update):
    """A connector with a secret and an address that holds one, from adding it to an update that drops a setting.
    `update()` does the last."""
    login, key = "someone:hunter2x", "k3y-value"
    full = f"https://{login}@radio.example.com/list.m3u?token=t0ken-value"  # pii-scan: allow (made up)

    def clean(when):
        seen = page.run("return document.documentElement.outerHTML + [...document.querySelectorAll('input')]"
                        ".map((it) => it.value).join(' ')")
        check(f"browser: {when}, no secret is on the page", not any(
            s in seen for s in ("hunter2x", key, "t0ken-value")))

    def problem(field):
        return page.ask("GET", "/element/" + page.find(
            f"//*[@id='change-lab-feed-{field}' and @aria-invalid='true']/following-sibling::p[1][@role='alert']")
            + "/text")

    page.ask("POST", "/url", {"url": address})
    page.write("code", code)
    page.press("Sign in")
    page.click("//summary[.='Add a connector']")
    page.click("//select[@id='adding-connector']/option[@value='lab-feed']")
    page.write("adding-server", full)
    page.write("adding-key", key)
    page.find("//*[@class='loud' and contains(., 'its secrets included')]")
    check("browser: before adding, it says what a connector with open hosts can do", True)
    page.run("document.getElementById('adding-quality').scrollIntoView()")  # Chrome draws only what was in view
    time.sleep(0.5)
    page.look("secrets-1-adding")
    page.press("Add connector")
    page.find("//li[contains(., 'Test feed')]//*[contains(@class, 'ok')]", 30)
    clean("once it is added")
    check("browser: a connector with network asks for the home's address", "ICETUNE_OWN_NETWORKS" in page.text(
        "network"), page.text("network"))
    page.run("showHome([{address: '192.0.2.7', name: 'home.example.org', at: 1767225600}, "
             "{address: '198.51.100.0/24', name: null, at: null}])")  # as if it were set
    home = page.text("home")
    check("browser: it says which address it takes for the home's, and since when", all(
        s in home for s in ("192.0.2.7 (home.example.org, looked up", "198.51.100.0/24", "ICETUNE_OWN_NETWORKS")), home)
    page.look("secrets-1-home", 360)
    page.press("Change Test feed")
    short = "https://…@radio.example.com/list.m3u?token=…"
    page.find(f"//*[@id='change-lab-feed-server-help' and contains(., 'Set now: {short}')]")
    check("browser: the form shows the address without its secrets", True)
    clean("with the form open")
    check("browser: the form fits a computer and a phone", page.look("secrets-2-form")
          and page.look("secrets-3-form-phone", 360) and page.look("secrets-4-form-dark", dark=True))
    page.write("change-lab-feed-server", short.replace("list", "other"))
    page.press("Save and restart it")
    check("browser: a shortened address is refused at its field", "stands for" in problem("server"), problem("server"))
    page.write("change-lab-feed-server", full)
    page.press("Save and restart it")
    check("browser: another one asks for the key, and says why", "stolen sign-in" in problem("key"), problem("key"))
    check("browser: the message fits a phone", page.look("secrets-5-again", 360))
    page.write("change-lab-feed-key", key)
    page.press("Save and restart it")
    page.find("//li[contains(., 'Test feed') and not(.//form)]//*[contains(@class, 'ok')]", 30)
    clean("after the change")
    update()
    page.find("//li[contains(., 'Test feed') and contains(., 'no longer has these settings: former')]", 30)
    page.look("secrets-6-old-setting")
    check("browser: an old setting's value isn't shown", "f0rmer-value" not in page.run(
        "return document.documentElement.outerHTML"))
    page.press("Change Test feed")
    page.press("Save and restart it")
    page.find("//li[contains(., 'Test feed') and not(.//form) and not(contains(., 'former'))]", 30)
    check("browser: saving removes it", True)
    page.press("Remove Test feed")
    page.yes()
    page.find("//*[@id='log']//li[contains(., 'removed a connector')]")
    silent(page, check)


def silent(page, check):
    """Refused codes, tokens and names, and an id used before, are expected. Anything else, such as what the content policy blocks,
    isn't."""
    said = [line["message"] for line in page.ask("POST", "/se/log", {"type": "browser"})]
    other = [line for line in said if not any(f"status of {n}" in line for n in (400, 401, 403, 409))]
    check("browser: no error on the page", not other, other)


def player(page, address, token, check):
    def hears(seconds=15):
        """Whether the sound really moves on, rather than only having been asked for."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if page.run("const a = document.getElementById('audio'); return !a.paused && a.currentTime > 0.3"):
                return True
            time.sleep(0.1)
        return False

    page.ask("POST", "/url", {"url": f"{address}/player"})
    page.write("token", "itk_wrong")
    page.press("Connect")
    check("player: a wrong token is refused", "token-invalid" in page.text("token-problem"))
    page.write("token", token)
    page.press("Connect")
    page.find("//li[contains(., 'Stations')]")
    check("player: connects with its token and lists the fixture's folders", all(
        name in page.text("items") for name in ("Albums", "Artists", "Stations")), page.text("items"))
    page.look("player-1-connected")
    page.press("Open Albums")
    page.click("(//*[@id='items']//button[starts-with(@aria-label, 'Open ')])[1]")
    page.find("//button[starts-with(@aria-label, 'Play ')]")
    check("player: lists an album's tracks with their format", "pcm in wav" in page.text("items"), page.text("items"))
    page.click("(//button[starts-with(@aria-label, 'Play ')])[1]")
    check("player: plays a track", hears(), page.text("now"))
    check("player: names the source's format", "source: pcm in wav" in page.text("now"), page.text("now"))
    page.click("//summary[contains(., 'Last answer')]")
    answer = page.text("answer")
    check("player: shows the answer without the stream's address", '"source_format"' in answer
          and "/api/v1/streams/…" in answer, answer)
    check("player: the page fits a computer and a phone", page.look("player-2-playing")
          and page.look("player-3-phone", 360) and page.look("player-4-dark", dark=True))
    page.press("All connectors")
    page.press("Open Stations")
    page.press("Play Loop FM")
    page.find("//*[@id='now' and contains(., 'Loop FM') and contains(., 'live')]")
    check("player: plays the station", hears(), page.text("now"))
    page.write("q", "loop")
    page.press("Search")
    page.find("//nav[contains(., 'Search: loop')]")
    page.find("//li[contains(., 'Loop FM')]")
    check("player: searches", True)
    check("player: keeps its token nowhere", page.run(
        "return localStorage.length + sessionStorage.length + document.cookie.length") == 0
          and token not in page.run("return document.documentElement.outerHTML"))
    page.press("Disconnect")
    page.find("//input[@id='token']")
    check("player: disconnecting stops the sound", page.run(
        "const a = document.getElementById('audio'); return a.paused && !a.getAttribute('src')"))
    silent(page, check)


def firefox(page, address, token, check):
    """It plays, or says that there is nothing to play on, as on a runner without a sound device."""
    page.ask("POST", "/url", {"url": f"{address}/player"})
    page.write("token", token)
    page.press("Connect")
    page.press("Open Albums")
    page.click("(//*[@id='items']//button[starts-with(@aria-label, 'Open ')])[1]")
    page.click("(//button[starts-with(@aria-label, 'Play ')])[1]")
    page.find("//*[@id='now' and (contains(., 'source:') or @class='problem')]")
    end = time.monotonic() + 15
    while time.monotonic() < end and not (fine := page.run(
            "return document.getElementById('audio').currentTime > 0.3") or "no sound device" in page.text("now")):
        time.sleep(0.1)
    check("player in Firefox: plays, or says that there is no sound device", fine, page.text("now"))
