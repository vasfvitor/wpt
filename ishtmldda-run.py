"""Run the test262 tests that use $262.IsHTMLDDA through `wpt run`, with three versions of the provider, three times each.

python ishtmldda-run.py <label> <out folder> <arguments for `wpt`: run, its options, the product last>

Fork only. The versions:
  before   the provider without the IsHTMLDDA line, as on master
  after    IsHTMLDDA is document.all
  control  IsHTMLDDA is a plain object. A test that also passes here does not need the internal slot.
The exit code is 1 only when a result is missing. A failing test is a result, not an error."""
import collections
import json
import os
import subprocess
import sys

PROVIDER = "resources/test262/test262-provider.js"
LINE = "    IsHTMLDDA: global.document.all,\n"
ROOT = "third_party/test262/test"
RUNS = 3


def find_tests():
    found = []
    for folder, _, files in os.walk(ROOT):
        for name in files:
            path = os.path.join(folder, name).replace("\\", "/")
            if name.endswith(".js"):
                with open(path, encoding="utf-8", newline="") as f:
                    if "$262.IsHTMLDDA" in f.read():
                        found.append(path)
    return sorted(found)


def run(tests, wpt_args, out):
    """Return ({path: status}, browser version) of one run."""
    report = out + ".json"
    ids = {"/" + t[:-len(".js")] + ".test262.html": t for t in tests}
    with open(out + "-include.txt", "w", newline="\n") as f:
        f.write("\n".join(ids) + "\n")
    cmd = [sys.executable, "wpt"] + wpt_args[:-1] + [
        "--no-manifest-download", "--no-manifest-update", "--no-pause-after-test", "--no-restart-on-unexpected",
        "--no-fail-on-unexpected", "--no-enable-webtransport-h3", "--processes=1", "--test-types=test262",
        "--include-file=" + out + "-include.txt", "--log-wptreport=" + report,
        "--log-mach=" + out + ".log", "--log-mach-level=info", wpt_args[-1]]
    with open(out + "-console.txt", "w") as console:
        subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=console, stderr=subprocess.STDOUT, timeout=900)
    if not os.path.exists(report):
        return {}, None
    with open(report, encoding="utf-8") as f:
        data = json.load(f)
    result = {}
    for r in data["results"]:
        status = r["subtests"][0]["status"] if r["subtests"] else r["status"]
        result[ids[r["test"]]] = status
    return result, data["run_info"].get("browser_version")


def main():
    label, out, wpt_args = sys.argv[1], sys.argv[2], sys.argv[3:]
    os.makedirs(out, exist_ok=True)
    out = os.path.abspath(out).replace("\\", "/")
    with open(PROVIDER, encoding="utf-8", newline="") as f:
        source = f.read()
    assert source.count(LINE) == 1
    versions = {
        "before": source.replace(LINE, ""),
        "after": source,
        "control": source.replace(LINE, "    IsHTMLDDA: {},\n"),
    }
    tests = find_tests()
    assert tests

    lines, table, complete, browser = [], collections.defaultdict(dict), True, None
    try:
        for version, text in versions.items():
            with open(PROVIDER, "w", encoding="utf-8", newline="") as f:
                f.write(text)
            runs = []
            for i in range(1, RUNS + 1):
                result, browser_version = run(tests, wpt_args, f"{out}/{version}{i}")
                browser = browser_version or browser
                runs.append(result)
                missing = [t for t in tests if t not in result]
                complete = complete and not missing
                lines.append(f"{version} {i}: {dict(sorted(collections.Counter(result.values()).items()))}, missing {len(missing)}")
                print(lines[-1], flush=True)
            for t in tests:
                table[t][version] = "/".join(sorted({r.get(t, "MISSING") for r in runs}))
            lines.append(f"{version}: the {RUNS} runs are {'the same' if all(r == runs[0] for r in runs) else 'NOT the same'}")
    finally:
        with open(PROVIDER, "w", encoding="utf-8", newline="") as f:
            f.write(source)

    head = [f"### {label}, browser {browser}, {len(tests)} tests", ""] + ["- " + x for x in lines]
    head += ["", "| test | before | after | control |", "| --- | --- | --- | --- |"]
    head += [f"| {t[len(ROOT) + 1:]} | " + " | ".join(table[t][v] for v in versions) + " |" for t in tests]
    with open(out + "/summary.md", "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(head) + "\n")
    sys.exit(0 if complete else 1)


main()
