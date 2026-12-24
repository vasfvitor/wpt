# Print the role a browser computes for custom elements whose ElementInternals say "button" and whose role attribute does not
# count (empty, unknown, abstract, a landmark without a name, or none/presentation that must be ignored). Asks WebDriver for the
# computed role and label, as wpt's get_computed_role does. Any system, standard library only. Starts its own WebDriver, browser
# and web server, and closes them. Page: experiments/internals-role-fallback.html.
# Usage: python internals-role-probe.py chrome|edge|firefox|safari --driver <exe> [--binary <exe>] [--page <html>] [--json <file>]
#        [--arg <browser argument>]...
# Exit code: 0 when every case has the role the texts ask for, 1 when one differs, 2 when a control is wrong (do not use the run).
import argparse
import functools
import http.server
import json
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

PAGE = Path(__file__).resolve().parent.parent / "experiments" / "internals-role-fallback.html"
ELEMENT = "element-6066-11e4-a52e-4f735466cecf"
CONTROLS = {"no-role": "button", "link": "link", "foo-link": "link", "plain": "generic",
            "native-empty": "button", "native-foo": "button", "native-none": "button"}
# What the texts ask for. "agreed": ARIA, "Handling Author Errors": as if no role had been provided. "disputed": w3c/aria#2686 asks
# whether a role from ElementInternals is implicit (then button) or explicit (then not).
CASES = {"empty": "agreed", "foo": "agreed", "abstract": "agreed", "region": "agreed", "form": "agreed",
         "none-focusable": "disputed", "presentation-global": "disputed"}
OPTIONS = {
    "firefox": ("moz:firefoxOptions", {"prefs": {"accessibility.force_disabled": -1}}),
    "chrome": ("goog:chromeOptions", {}),
    "edge": ("ms:edgeOptions", {}),
    "safari": (None, {}),
}


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class Driver:
    def __init__(self, port):
        self.base, self.session = f"http://127.0.0.1:{port}", None

    def call(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        prefix = f"/session/{self.session}" if self.session else ""
        req = urllib.request.Request(self.base + prefix + path, data, {"Content-Type": "application/json"}, method=method)
        return json.loads(urllib.request.urlopen(req, timeout=60).read())["value"]

    def computed(self, dom_id):
        element = self.call("POST", "/element", {"using": "css selector", "value": "#" + dom_id})[ELEMENT]
        return {"role": self.call("GET", f"/element/{element}/computedrole"), "label": self.call("GET", f"/element/{element}/computedlabel")}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("browser", choices=OPTIONS)
    p.add_argument("--driver", required=True)
    p.add_argument("--binary")
    p.add_argument("--page", default=PAGE)
    p.add_argument("--json")
    p.add_argument("--arg", action="append", default=[])
    a = p.parse_args()
    page = Path(a.page).resolve()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(page.parent)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    key, extra = OPTIONS[a.browser]
    caps = {"browserName": "safari"} if key is None else {key: {"args": a.arg, **({"binary": a.binary} if a.binary else {}), **extra}}
    port_args = ["-p", str(port)] if a.browser == "safari" else [f"--port={port}"]
    proc = subprocess.Popen([str(Path(a.driver).resolve()), *port_args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    d = Driver(port)
    try:
        for _ in range(100):
            try:
                d.call("GET", "/status")
                break
            except OSError:
                time.sleep(0.2)
        new = d.call("POST", "/session", {"capabilities": {"alwaysMatch": caps}})
        d.session, version = new["sessionId"], new["capabilities"]["browserVersion"]
        d.call("POST", "/url", {"url": f"http://127.0.0.1:{server.server_port}/{page.name}"})
        got = {i: d.computed(i) for i in [*CONTROLS, *CASES]}
    finally:
        if d.session:
            d.call("DELETE", "")
        proc.terminate()
        proc.wait(10)
        server.shutdown()

    print(f"{a.browser} {version}")
    print(f"  {'case':<22}{'computed role':<16}{'label':<22}{'texts ask for'}")
    for i in [*CONTROLS, *CASES]:
        want = CONTROLS.get(i, "button")
        note = "control" if i in CONTROLS else CASES[i]
        print(f"  {i:<22}{got[i]['role'] or '(empty)':<16}{got[i]['label'] or '(empty)':<22}{want:<10}{note:<10}{'' if got[i]['role'] == want else 'DIFFERENT'}")
    if a.json:
        Path(a.json).write_text(json.dumps({"browser": a.browser, "version": version, "computed": got}, indent=1) + "\n", encoding="utf-8", newline="\n")
    if any(got[i]["role"] != want for i, want in CONTROLS.items()):
        print("  a control has the wrong role: do not use this result")
        sys.exit(2)
    sys.exit(int(any(got[i]["role"] != "button" for i in CASES)))


main()
