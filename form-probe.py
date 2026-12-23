# Print what a browser exposes in UIA for named forms: the landmark type, and the position of radio buttons that have the
# same `name` in two forms. Windows only. Starts its own WebDriver and browser, and closes both. Needs comtypes only.
# Usage: python form-probe.py firefox|chrome|edge --driver <exe> --binary <exe> [--json <file>] [--arg <browser argument>]...
# Exit code: 0 when every case matches the expected value, 1 when one does not, 2 when an element was not found.
import argparse
import json
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import comtypes
import comtypes.client

TITLE = "form-probe-2086614"
FORM_LANDMARK = 80001


def radios(prefix, name, more=""):
    return "".join(f'<label><input type=radio name={name} id={prefix}{n}{more}>{prefix}{n}</label>' for n in (1, 2))


# The expected values follow HTML: a radio button group never crosses its form owner.
HTML = f"""<!doctype html><meta charset=utf-8><title>{TITLE}</title>
<div role=form aria-label=one id=role_named>content</div>
<div role=form id=role_unnamed>content</div>
<form aria-label=two id=html_named>content</form>
<form id=html_unnamed>content</form>
<form>{radios("u", "plain")}</form><form>{radios("v", "plain")}</form>
<form aria-label=red>{radios("n", "named")}</form><form aria-label=blue>{radios("m", "named")}</form>
<form aria-label=green>{radios("x", "mixed")}</form><form>{radios("y", "mixed")}</form>
<form aria-label=alone>{radios("s", "single")}</form>
<form role=search>{radios("p", "search")}</form><form role=search>{radios("q", "search")}</form>
<form id=f1></form><form id=f2></form><p>{radios("a", "attr", " form=f1")}</p><p>{radios("b", "attr", " form=f2")}</p>
<p>{radios("o", "outside")}</p><form>{radios("i", "outside")}</form>
"""
LANDMARKS = {
    "role_named": ("div role=form with aria-label", FORM_LANDMARK),
    "role_unnamed": ("div role=form without a name", 0),
    "html_named": ("form with aria-label", FORM_LANDMARK),
    "html_unnamed": ("form without a name", 0),
}
GROUPS = {
    "u": "two unnamed forms, first (control)", "v": "two unnamed forms, second (control)",
    "n": "two named forms, first", "m": "two named forms, second",
    "x": "a named form and an unnamed one: the named", "y": "a named form and an unnamed one: the unnamed",
    "s": "one named form alone (control)",
    "p": "two forms with role=search, first", "q": "two forms with role=search, second",
    "a": "form= attribute, first form", "b": "form= attribute, second form",
    "o": "no form, next to an unnamed form: the ones outside", "i": "no form, next to an unnamed form: the ones inside",
}
OPTIONS = {
    # The two preferences wptrunner sets for aamtest (tools/wptrunner/wptrunner/browsers/firefox.py).
    "firefox": ("moz:firefoxOptions", {"prefs": {"accessibility.force_disabled": -1, "accessibility.enable_all_cache_domains": True}}, []),
    "chrome": ("goog:chromeOptions", {}, ["--force-renderer-accessibility"]),
    "edge": ("ms:edgeOptions", {}, ["--force-renderer-accessibility"]),
}


def call(port, method, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data, {"Content-Type": "application/json"}, method=method)
    return json.loads(urllib.request.urlopen(req, timeout=45).read())["value"]


def read(U, automation):
    deadline, window, out = time.time() + 30, None, {}
    while time.time() < deadline and not window:
        top = automation.GetRootElement().FindAll(U.TreeScope_Children, automation.CreateTrueCondition())
        window = next((w for w in map(top.GetElement, range(top.Length)) if TITLE in (w.CurrentName or "")), None)
        time.sleep(0.2)
    if not window:
        raise SystemExit("browser window not found")

    def node(dom_id):
        while True:
            found = window.FindFirst(U.TreeScope_Descendants, automation.CreatePropertyCondition(U.UIA_AutomationIdPropertyId, dom_id))
            if found or time.time() > deadline:
                return found
            time.sleep(0.2)

    node("s2")  # the last element of the page: wait for the whole tree
    for dom_id in LANDMARKS:
        n = node(dom_id) if LANDMARKS[dom_id][1] else window.FindFirst(
            U.TreeScope_Descendants, automation.CreatePropertyCondition(U.UIA_AutomationIdPropertyId, dom_id))
        out[dom_id] = n.GetCurrentPropertyValue(U.UIA_LandmarkTypePropertyId) if n else None  # a null COM pointer is falsy, not None
    for prefix in GROUPS:
        for i in (1, 2):
            n = node(f"{prefix}{i}")
            out[f"{prefix}{i}"] = [n.GetCurrentPropertyValue(U.UIA_PositionInSetPropertyId), n.GetCurrentPropertyValue(U.UIA_SizeOfSetPropertyId)] if n else None
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("browser", choices=OPTIONS)
    p.add_argument("--driver", required=True)
    p.add_argument("--binary", required=True)
    p.add_argument("--json")
    p.add_argument("--arg", action="append", default=[])
    a = p.parse_args()
    key, extra, args = OPTIONS[a.browser]
    options = {key: {"binary": a.binary, "args": args + a.arg, **extra}}
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    comtypes.CoInitialize()
    U = comtypes.client.GetModule("UIAutomationCore.dll")
    automation = comtypes.client.CreateObject(U.CUIAutomation, interface=U.IUIAutomation)
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp) / "page.html"
        page.write_text(HTML, encoding="utf-8")
        proc = subprocess.Popen([str(Path(a.driver).resolve()), f"--port={port}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        session = None
        try:
            for _ in range(50):
                try:
                    call(port, "GET", "/status")
                    break
                except OSError:
                    time.sleep(0.2)
            new = call(port, "POST", "/session", {"capabilities": {"alwaysMatch": options}})
            session, version = new["sessionId"], new["capabilities"]["browserVersion"]
            call(port, "POST", f"/session/{session}/url", {"url": page.as_uri()})
            values = read(U, automation)
        finally:
            if session:
                call(port, "DELETE", f"/session/{session}")
            proc.terminate()
            proc.wait(10)

    code, lines = 0, [f"{a.browser} {version}"]
    for dom_id, (text, want) in LANDMARKS.items():
        got = values[dom_id]
        # An unnamed form may be left out of the tree: that is also "no landmark".
        ok = got == want or (got is None and want == 0)
        code = max(code, 0 if ok else 2 if got is None else 1)
        lines.append(f"  {'ok  ' if ok else 'DIFF'} LandmarkType, {text}: {'not in the tree' if got is None else got}, expected {want}")
    for prefix, text in GROUPS.items():
        for i in (1, 2):
            got = values[f"{prefix}{i}"]
            ok = got == [i, 2]
            code = max(code, 0 if ok else 2 if got is None else 1)
            lines.append(f"  {'ok  ' if ok else 'DIFF'} radio {i}, {text}: {'not in the tree' if got is None else '%s of %s' % tuple(got)}, expected {i} of 2")
    print("\n".join(lines))
    if a.json:
        Path(a.json).write_text(json.dumps({"browser": a.browser, "version": version, "values": values}, indent=1) + "\n", encoding="utf-8", newline="\n")
    sys.exit(code)


main()
