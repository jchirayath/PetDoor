#!/usr/bin/env python3
"""Every test suite in the repo, one run, one issue list.

    tests/run.sh                    everything
    tests/run.sh sim server         only those suites
    tests/run.sh --report out.md    also write the issue list as Markdown
    tests/run.sh --strict           known issues fail the run too

Suites, in order — each still runs on its own, this only gathers them:

    host     tests/host/run.sh       beacon parser, proximity, sensor verdicts, fuzz
    sim      tests/sim/run.sh        the door's control modules against the door model
    server   tests/server/run.sh     alerting rules, commissioning parsers, and the
                                     end-to-end wire test (real server, SMTP, sim_wire)

THE ISSUE LIST. Every suite prints a line beginning `FAIL` for each failed
check. This collects all of them and compares them with tests/KNOWN_ISSUES.md,
which is the one list of what is currently known to be wrong:

    NEW      a failure no row explains           -> the run fails
    KNOWN    a failure a row explains            -> reported, the run passes
    STALE    a row whose failure has gone away   -> the run fails: it is fixed,
                                                    so delete the row

That last rule is what keeps the list honest. A known issue cannot be quietly
fixed and left on the list, and it cannot quietly come back: the row's text
must keep matching a real failure, or the run says so.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
# Overridable only so the runner's own NEW / STALE paths can be exercised.
KNOWN_FILE = os.environ.get("PETDOOR_KNOWN_ISSUES", os.path.join(HERE, "KNOWN_ISSUES.md"))
FAIL_LINE = re.compile(r"^\s*FAIL\b\s*(.*)$")


def load_known():
    """Rows of the table in KNOWN_ISSUES.md: | ID | Severity | Suite | Match | Summary |"""
    rows = []
    with open(KNOWN_FILE, encoding="utf-8") as fh:
        for line in fh:
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) < 5 or not re.match(r"^[A-Z]+-\d+$", cells[0]):
                continue
            rows.append({"id": cells[0], "severity": cells[1], "suite": cells[2],
                         "match": cells[3].strip("`"), "summary": cells[4], "hits": []})
    return rows


def run(name, cmd, env=None):
    t0 = time.time()
    print(f"\n━━ {name}: {' '.join(os.path.relpath(c, REPO) if c.startswith(REPO) else c for c in cmd)}")
    sys.stdout.flush()
    p = subprocess.run(cmd, cwd=REPO, env={**os.environ, **(env or {})},
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    sys.stdout.write(p.stdout)
    fails = [m.group(1).strip() for m in map(FAIL_LINE.match, p.stdout.splitlines()) if m]
    return {"suite": name, "code": p.returncode, "fails": fails, "out": p.stdout,
            "secs": time.time() - t0}


def main(argv):
    strict = "--strict" in argv
    report = None
    if "--report" in argv:
        report = argv[argv.index("--report") + 1]
    wanted = [a for a in argv if not a.startswith("--") and a != report]
    want = lambda s: not wanted or s in wanted

    build = tempfile.mkdtemp(prefix="petdoor-sim-")
    results = []
    if want("host"):
        results.append(run("host", [os.path.join(HERE, "host", "run.sh")]))
    sim_wire = None
    if want("sim") or want("server"):
        # Built once and shared: the server suite's end-to-end test needs the
        # same sim_wire the sim suite was built with.
        b = run("sim-build", [os.path.join(HERE, "sim", "run.sh"), "--build-only", build])
        if b["code"] != 0:
            results.append(b)
        else:
            sim_wire = os.path.join(build, "sim_wire")
    if want("sim") and sim_wire:
        for name in sorted(os.listdir(build)):
            path = os.path.join(build, name)
            # isfile: macOS writes a test_*.dSYM DIRECTORY beside each -g binary.
            if name.startswith("test_") and os.path.isfile(path) and os.access(path, os.X_OK):
                results.append(run("sim", [path]))
    if want("server"):
        env = {"SIM_WIRE": sim_wire} if sim_wire else {}
        results.append(run("server", [os.path.join(HERE, "server", "run.sh")], env))

    shutil.rmtree(build, ignore_errors=True)

    known = load_known()
    ran = {r["suite"] for r in results}
    new = []
    for r in results:
        for f in r["fails"]:
            row = next((k for k in known if k["suite"] == r["suite"] and k["match"] in f), None)
            if row:
                row["hits"].append(f)
            else:
                new.append((r["suite"], f))
        # A suite that failed without saying FAIL — a build error, a sanitizer
        # report, a crash before the summary — is still a failure, and the
        # least explicable kind.
        if r["code"] != 0 and not r["fails"]:
            tail = " / ".join(r["out"].strip().splitlines()[-3:])
            new.append((r["suite"], f"exited {r['code']} without a FAIL line: {tail}"))
    open_known = [k for k in known if k["hits"]]
    stale = [k for k in known if not k["hits"] and k["suite"] in ran]

    lines = ["", "═" * 72, "ISSUE LIST — every suite, one place", "═" * 72]
    lines.append(f"suites run: {', '.join(sorted(ran)) or 'none'}   "
                 f"({sum(len(r['fails']) for r in results)} failing checks)")
    if new:
        lines += ["", f"NEW — not in tests/KNOWN_ISSUES.md ({len(new)}); these fail the run:"]
        lines += [f"  ✗ [{s}] {f}" for s, f in new]
    if open_known:
        lines += ["", f"KNOWN — open issues, tracked in tests/KNOWN_ISSUES.md ({len(open_known)}):"]
        order = {"high": 0, "medium": 1, "low": 2}
        for k in sorted(open_known, key=lambda k: (order.get(k["severity"].lower(), 3), k["id"])):
            # The first sentence; the full account is in KNOWN_ISSUES.md.
            first = re.split(r"(?<=[.:])\s", k["summary"], maxsplit=1)[0]
            lines.append(f"  • {k['id']:<8} {k['severity']:<7} {first}")
            lines.append(f"             {len(k['hits'])} failing check(s), e.g. {k['hits'][0][:110]}")
    if stale:
        lines += ["", f"STALE — listed but no longer failing ({len(stale)}); fixed? delete the row:"]
        lines += [f"  ! {k['id']} [{k['suite']}] {k['summary']}" for k in stale]
    if not (new or open_known or stale):
        lines += ["", "  nothing failing, nothing open."]
    failed = bool(new or stale or (strict and open_known))
    lines += ["", "RESULT: " + ("FAIL" if failed else "PASS") +
              (" (known issues remain open)" if open_known and not failed else "")]
    print("\n".join(lines))

    if report:
        with open(report, "w", encoding="utf-8") as fh:
            fh.write("# PetDoor test run — issue list\n\n")
            fh.write(f"Suites: {', '.join(sorted(ran))}. Result: **{'FAIL' if failed else 'PASS'}**\n\n")
            fh.write("| Status | ID | Severity | Suite | Detail |\n|---|---|---|---|---|\n")
            for s, f in new:
                fh.write(f"| NEW | — | — | {s} | {f.replace('|', '/')} |\n")
            for k in open_known:
                fh.write(f"| KNOWN | {k['id']} | {k['severity']} | {k['suite']} | {k['summary']} |\n")
            for k in stale:
                fh.write(f"| STALE | {k['id']} | {k['severity']} | {k['suite']} | {k['summary']} |\n")
        print(f"report written to {report}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
