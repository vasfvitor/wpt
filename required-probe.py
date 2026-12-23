# Print whether a browser exposes empty required fields as invalid, in IAccessible2 (IA2_STATE_INVALID_ENTRY, what NVDA reads in
# browsers) and in UIA (IsDataValidForForm): when the page opens, after the user changed each field and emptied it again, and
# after an attempt to send the form. Firefox does not implement the UIA property, so there only IAccessible2 counts.
# Windows only. Needs comtypes, and the folder tools/iaccessible2 of a wpt checkout. Starts its own WebDriver and browser, and
# closes both. Page: experiments/required-invalid.html.
# Usage: python required-probe.py chrome|edge|firefox --driver <exe> --binary <exe> --ia2 <wpt>/tools/iaccessible2
#        [--page <html>] [--json <file>] [--arg <browser argument>]...
# Exit code: 0 when no required field is invalid at the start, 1 when one is, 2 when a field is missing or a control is wrong.
import argparse
import ctypes
import json
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import comtypes
import comtypes.client

PAGE = Path(__file__).resolve().parent.parent / "experiments" / "required-invalid.html"
TITLE = "required-invalid-probe"
FIELDS = ["text", "textarea", "checkbox", "radio", "select"]
CONTROLS = {"plain": True, "filled": True, "marked": False}  # valid or not, at every moment
ELEMENT = "element-6066-11e4-a52e-4f735466cecf"
BACKSPACE, TAB = "\ue003", "\ue004"
OPTIONS = {
    # The two preferences wptrunner sets for aamtest (tools/wptrunner/wptrunner/browsers/firefox.py).
    "firefox": ("moz:firefoxOptions", {"prefs": {"accessibility.force_disabled": -1, "accessibility.enable_all_cache_domains": True}}, []),
    "chrome": ("goog:chromeOptions", {}, ["--force-renderer-accessibility"]),
    "edge": ("ms:edgeOptions", {}, ["--force-renderer-accessibility"]),
}
STATE_JS = """
return Object.fromEntries(arguments[0].map(id => {
  const e = document.getElementById(id);
  let user = null;
  try { user = e.matches(':user-invalid'); } catch {}
  return [id, {invalid: e.matches(':invalid'), userInvalid: user, value: e.type === 'checkbox' || e.type === 'radio' ? e.checked : e.value}];
}));"""


class Driver:
    def __init__(self, port):
        self.base, self.session = f"http://127.0.0.1:{port}", None

    def call(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        prefix = f"/session/{self.session}" if self.session else ""
        req = urllib.request.Request(self.base + prefix + path, data, {"Content-Type": "application/json"}, method=method)
        return json.loads(urllib.request.urlopen(req, timeout=45).read())["value"]

    def script(self, source, *args):
        return self.call("POST", "/execute/sync", {"script": source, "args": list(args)})

    def find(self, css):
        return self.call("POST", "/element", {"using": "css selector", "value": css})[ELEMENT]

    def click(self, css):
        self.call("POST", f"/element/{self.find(css)}/click", {})

    def keys(self, css, text):
        self.call("POST", f"/element/{self.find(css)}/value", {"text": text})


def read_ia2(ia2, hwnd, url):
    """The IAccessible2 states of the fields, by DOM id."""
    msaa = comtypes.client.GetModule("oleacc.dll").IAccessible

    def to_ia2(node):
        return node.QueryInterface(comtypes.IServiceProvider).QueryService(msaa._iid_, ia2.IAccessible2_2)

    def children(node):
        for i in range(1, node.accChildCount + 1):
            child = node.accChild(i)
            if child:
                yield to_ia2(child)

    def document(node):
        for child in children(node):
            if child.accRole(0) == ia2.Role.ROLE_SYSTEM_DOCUMENT:
                if child.accValue(0) == url:
                    return child
                continue
            found = document(child)
            if found:
                return found
        return None

    root = ctypes.POINTER(msaa)()
    ctypes.oledll.oleacc.AccessibleObjectFromWindow(hwnd, -4, ctypes.byref(msaa._iid_), ctypes.byref(root))  # -4: OBJID_CLIENT
    doc, out = document(to_ia2(root)), {}
    if not doc:
        return out

    def walk(node):
        for child in children(node):
            ids = [a[3:] for a in (child.attributes or "").split(";") if a.startswith("id:")]
            if ids and ids[0] in FIELDS + list(CONTROLS):
                out[ids[0]] = ia2.state_list_to_string(child.states)
            walk(child)

    walk(doc)
    return out


def read(U, automation, ia2, driver, stage):
    """Read every field after the accessibility tree has caught up with the page: a marker element carries the stage name."""
    driver.script("document.getElementById('stage').setAttribute('aria-label', arguments[0])", stage)
    dom = driver.script(STATE_JS, FIELDS + list(CONTROLS))
    deadline = time.time() + 30

    def by_id(root, dom_id):
        return root.FindFirst(U.TreeScope_Descendants, automation.CreatePropertyCondition(U.UIA_AutomationIdPropertyId, dom_id))

    window = None
    while time.time() < deadline:
        top = automation.GetRootElement().FindAll(U.TreeScope_Children, automation.CreateTrueCondition())
        window = next((w for w in map(top.GetElement, range(top.Length)) if TITLE in (w.CurrentName or "")), None)
        marker = by_id(window, "stage") if window else None
        if marker and marker.CurrentName == stage:
            break
        time.sleep(0.2)
    else:
        raise SystemExit(f"the accessibility tree never showed {stage}")
    time.sleep(0.5)
    states = read_ia2(ia2, window.CurrentNativeWindowHandle, driver.call("GET", "/url"))
    out = {}
    for dom_id in FIELDS + list(CONTROLS):
        n = by_id(window, dom_id)
        out[dom_id] = {"ia2Valid": "INVALID_ENTRY" not in states[dom_id], "ia2Required": "REQUIRED" in states[dom_id],
                       "uiaValid": bool(n.GetCurrentPropertyValue(U.UIA_IsDataValidForFormPropertyId)),
                       "uiaRequired": bool(n.GetCurrentPropertyValue(U.UIA_IsRequiredForFormPropertyId)), **dom[dom_id]} if n and dom_id in states else None
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("browser", choices=OPTIONS)
    p.add_argument("--driver", required=True)
    p.add_argument("--binary", required=True)
    p.add_argument("--ia2", required=True)
    p.add_argument("--page", default=PAGE)
    p.add_argument("--json")
    p.add_argument("--arg", action="append", default=[])
    a = p.parse_args()
    key, extra, args = OPTIONS[a.browser]
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    comtypes.CoInitialize()
    sys.path.insert(0, str(Path(a.ia2).resolve()))
    import ia2
    page = Path(a.page).resolve().as_uri()
    U = comtypes.client.GetModule("UIAutomationCore.dll")
    automation = comtypes.client.CreateObject(U.CUIAutomation, interface=U.IUIAutomation)
    proc = subprocess.Popen([str(Path(a.driver).resolve()), f"--port={port}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    d, stages = Driver(port), {}
    try:
        for _ in range(50):
            try:
                d.call("GET", "/status")
                break
            except OSError:
                time.sleep(0.2)
        new = d.call("POST", "/session", {"capabilities": {"alwaysMatch": {key: {"binary": a.binary, "args": args + a.arg, **extra}}}})
        d.session, version = new["sessionId"], new["capabilities"]["browserVersion"]

        d.call("POST", "/url", {"url": page})
        stages["start"] = read(U, automation, ia2, d, "stage-start")
        for field in ("#text", "#textarea"):
            d.keys(field, "a" + BACKSPACE + TAB)
        d.click("#checkbox")
        d.click("#checkbox")
        d.click("#select option[value='1']")
        d.click("#select option[value='']")
        d.click("h1")  # leave the last field
        stages["changed"] = read(U, automation, ia2, d, "stage-changed")

        d.call("POST", "/url", {"url": "about:blank"})
        d.call("POST", "/url", {"url": page})
        read(U, automation, ia2, d, "stage-start-again")
        d.click("#send")
        stages["sent"] = read(U, automation, ia2, d, "stage-sent")
    finally:
        if d.session:
            d.call("DELETE", "")
        proc.terminate()
        proc.wait(10)

    apis = {"ia2Valid": "IAccessible2"} if a.browser == "firefox" else {"ia2Valid": "IAccessible2", "uiaValid": "UIA"}
    print(f"{a.browser} {version}")
    for api, title in apis.items():
        word = lambda r: "not found" if r is None else "valid" if r[api] else "INVALID"
        print(f"  {title:<14}{'at the start':<16}{'changed, empty again':<22}{'after trying to send':<22}:user-invalid (start, changed, sent)")
        for f in FIELDS + list(CONTROLS):
            rows = [stages[s][f] for s in ("start", "changed", "sent")]
            print(f"  {f:<14}{word(rows[0]):<16}{word(rows[1]):<22}{word(rows[2]):<22}{', '.join(str(r and r['userInvalid']) for r in rows)}")
    if a.json:
        Path(a.json).write_text(json.dumps({"browser": a.browser, "version": version, "stages": stages}, indent=1) + "\n", encoding="utf-8", newline="\n")
    if not all(all(s.values()) for s in stages.values()) or any(s[c][api] != want for s in stages.values() for c, want in CONTROLS.items() for api in apis):
        print("  a field was not found, or a control has the wrong value: do not use this result")
        sys.exit(2)
    sys.exit(int(any(not stages["start"][f][api] for f in FIELDS for api in apis)))


main()
