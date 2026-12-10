#!/usr/bin/env python3
"""Collect SIG Windows TestGrid failure evidence for the triage agent.

Runs as a deterministic gh-aw step before the agent starts, outside the agent
firewall. Uses only the Python standard library and public endpoints: TestGrid,
GCS, and the GitHub REST API.

For each dashboard tab it looks only at the latest finished build. If that
build failed and was not already triaged (per repo memory), it writes compact
evidence files: failed JUnit cases, build-log excerpts, recurrence in recent
builds, and failures grouped by a normalized error signature across tabs.
"""

import argparse
import concurrent.futures
import datetime
import hashlib
import http.client
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

TESTGRID = "https://testgrid.k8s.io"
GCS = "https://storage.googleapis.com"
PROW = "https://prow.k8s.io/view/gs"
GITHUB_API = "https://api.github.com"
UPSTREAM_REPO = "kubernetes/kubernetes"
USER_AGENT = "sigwindows-ci-triage-collector"

# Status codes from GoogleCloudPlatform/testgrid pb/test_status/test_status.proto.
NO_RESULT, PASS, RUNNING, FLAKY = 0, 1, 4, 13
PASS_CODES = {1, 2, 3, 15}
FAIL_CODES = {5, 9, 10, 11, 12, 14}
PENDING_CODES = {NO_RESULT, RUNNING}

MAX_JSON_BYTES = 8 << 20
MAX_JUNIT_BYTES = 64 << 20
LOG_TAIL_BYTES = 256 << 10
MAX_FAILURE_TEXT = 20000
MAX_EXCERPT = 2000
SETUP_TEST_RE = re.compile(r"\b(Synchronized)?(Before|After)Suite\b")
LOCATION_RE = re.compile(r"\bat: (\S+?\.go):\d+")
FRAME_RE = re.compile(r"([\w./@-]+\.go):(\d+)")
REVISION_SHA_RE = re.compile(r"\+([0-9a-f]{7,40})$")
GIT_COMMIT_RE = re.compile(r"gitCommit=([0-9a-f]{7,40})\b")
K8S_RAW = "https://raw.githubusercontent.com/kubernetes/kubernetes"
K8S_BLOB = "https://github.com/kubernetes/kubernetes/blob"
MAX_SOURCE_FRAMES = 3
MAX_FRAME_CANDIDATES = 8
# Prow Spyglass buildlog lens default (kubernetes-sigs/prow pkg/spyglass/lenses/buildlog/lens.go),
# extended with Ginkgo [FAILED] markers and indented klog errors, which e2e logs nest.
ERROR_LINE_RE = re.compile(
    r"timed out|ERROR:|(FAIL|Failure \[)\b|panic\b|^E\d{4} \d\d:\d\d:\d\d\.\d\d\d]"
    r"|\[FAILED\]|^\s+E\d{4} \d\d:\d\d:\d\d|\"level\":\"(error|fatal)\""
)
LOCAL_SIGNATURE_RE = re.compile(r"sigwin-sig:([0-9a-f]{12})")
LOCAL_TEST_RE = re.compile(r"sigwin-test:([\w./-]+[\w])")
FAIL_TEST_RE = re.compile(r"^\s*--- FAIL: (Test[^\s/]+)", re.M)
# Issues closed this recently are reopened when their failure comes back; older ones are only linked.
REOPEN_DAYS = 30
CLOSED_LOOKBACK_DAYS = 180
VERIFY_BRANCH_PREFIX = "sigwin-verify/"
SEARCH_SPACING_SECONDS = 2.5
JOB_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]+$")
DEFAULT_LOGS_PREFIX = "kubernetes-ci-logs/logs"
PROW_TIMEOUT_RE = re.compile(r'"msg":"(Process did not finish before [^"]+)"')

# Adapted from kubernetes/test-infra triage/summarize/text.go: mask values that
# vary between runs so the same failure yields the same signature.
NORMALIZERS = [
    (re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?"), "TIME"),
    (re.compile(r"\b\d{1,2}/\d{1,2}/\d{2,4} \d{2}:\d{2}:\d{2}(?:\.\d+)?"), "TIME"),
    (re.compile(r"\b\d{2}:\d{2}:\d{2}(?:\.\d+)?"), "TIME"),
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I), "UUID"),
    (re.compile(r"\b0x[0-9a-f]+\b", re.I), "HEX"),
    (re.compile(r"\b[0-9a-f]{16,}\b", re.I), "HEX"),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b"), "IP"),
    (re.compile(r"(?<=[a-z0-9])-(?=[a-z]{0,4}\d)[a-z0-9]{5}\b"), "-RAND"),
    (re.compile(r"\b\d+(?:\.\d+)?(?:ns|us|µs|ms|s|m|h)\b"), "DUR"),
    (re.compile(r"\d+"), "N"),
    (re.compile(r"\s+"), " "),
]


class FetchError(Exception):
    """A failed fetch. Transient failures (network, 5xx) are retried next run;
    permanent ones (4xx, oversized, invalid JSON) are recorded as missing evidence."""

    def __init__(self, msg, transient, status=None):
        super().__init__(msg)
        self.transient = transient
        self.status = status


def fetch(url, *, headers=None, max_bytes=MAX_JSON_BYTES, timeout=60, retries=3):
    hdrs = {"User-Agent": USER_AGENT}
    hdrs.update(headers or {})
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=hdrs)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise FetchError(f"{url}: larger than {max_bytes} bytes", transient=False)
            return data
        except urllib.error.HTTPError as e:
            if e.code < 500:
                raise FetchError(f"{url}: HTTP {e.code}", transient=False, status=e.code) from e
            last = e
        except (OSError, http.client.HTTPException) as e:
            last = e
        time.sleep(2**attempt)
    raise FetchError(f"{url}: {last}", transient=True)


def fetch_json(url, **kwargs):
    try:
        return json.loads(fetch(url, **kwargs))
    except json.JSONDecodeError as e:
        raise FetchError(f"{url}: invalid JSON: {e}", transient=False) from e


def record_failure(info, what, exc):
    key = "errors" if getattr(exc, "transient", False) else "missing"
    info[key].append(f"{what}: {exc}")


def is_newer(build, last_triaged):
    try:
        return last_triaged is None or int(build) > int(last_triaged)
    except (TypeError, ValueError):
        return True


STATE_FILE = "last_triaged.json"
PENDING_FILE = "pending_state.json"
REPORTED_FILE = "reported_tabs.json"
# The run's CI health table, for the status issue; kept in repo memory because nothing else outlives the run.
SUMMARY_FILE = "ci_summary.json"
SUMMARY_FIELDS = ("tab", "priority", "result", "latest_build", "prow_url", "recent", "passed", "failed", "skipped",
                  "total", "outcome", "new")


def read_json(path):
    """Parse a memory file. Returns (value, note); value is None if missing or unreadable."""
    p = Path(path)
    if not p.is_file():
        return None, None
    try:
        return json.loads(p.read_text()), None
    except (OSError, ValueError) as e:
        return None, f"{p.name} unreadable, ignored: {e}"


def clean_state(raw, name):
    """Keep only tab -> numeric build ID entries."""
    if not isinstance(raw, dict):
        return {}, [f"{name} is not a JSON object, ignored"]
    state = {k: str(v) for k, v in raw.items() if str(v).isdigit()}
    dropped = sorted(set(raw) - set(state))
    return state, [f"{name}: ignored invalid entries {dropped}"] if dropped else []


def load_state(path):
    """Read the tab -> last triaged build map, tolerating bad content.

    A malformed file must not fail the collector, or every later run would fail too.
    """
    raw, note = read_json(path)
    if raw is None:
        return {}, [note] if note else []
    return clean_state(raw, Path(path).name)


def apply_reported(state, memory_dir):
    """Mark the tabs that the previous run's agent reported as triaged.

    The previous collector saved its proposed state with a token, and the agent
    listed the tabs it reported under the same token. Only a matching token is
    applied: repo-memory pushes never delete files, so an old list can linger.
    Returns (state, applied_tabs, notes).
    """
    pending, pending_note = read_json(Path(memory_dir) / PENDING_FILE)
    reported, reported_note = read_json(Path(memory_dir) / REPORTED_FILE)
    notes = [n for n in (pending_note, reported_note) if n]
    if not isinstance(pending, dict) or not isinstance(reported, dict):
        return state, [], notes
    token = pending.get("token")
    if not token or reported.get("token") != token:
        return state, [], notes + ["no tab list from the previous run's agent; nothing applied"]
    proposed, clean_notes = clean_state(pending.get("state"), PENDING_FILE)
    tabs = reported.get("tabs")
    if not isinstance(tabs, list):
        return state, [], notes + clean_notes + [f"{REPORTED_FILE}: tabs is not a list; nothing applied"]
    updated, applied = dict(state), []
    for tab in tabs:
        if isinstance(tab, str) and tab in proposed and is_newer(proposed[tab], updated.get(tab)):
            updated[tab] = proposed[tab]
            applied.append(tab)
    ignored = [t for t in tabs if t not in applied]
    if ignored:
        clean_notes.append(f"{REPORTED_FILE}: no newer proposed build for {ignored}")
    return updated, applied, notes + clean_notes


def load_priorities(path, dashboard_tabs):
    """Return the set of priority-1 tabs. All other tabs are priority 2."""
    p = Path(path)
    if not p.is_file():
        return set(), [f"priority file {path} not found; all tabs are priority 2"]
    try:
        tabs = json.loads(p.read_text()).get("priority_1_tabs", [])
    except (OSError, ValueError, AttributeError) as e:
        return set(), [f"priority file unreadable; all tabs are priority 2: {e}"]
    unknown = sorted(set(tabs) - set(dashboard_tabs))
    return set(tabs), [f"priority tabs not on the dashboard (renamed?): {unknown}"] if unknown else []


def advance_state(previous, results):
    """Advance only builds collected without transient errors, so those are retried."""
    state = dict(previous)
    for t in results:
        sel = t.get("selected") or {}
        if sel.get("new") and not t["errors"]:
            state[t["tab"]] = sel["build"]
    return state


def find_recurrence(recurrence, classname, name):
    # TestGrid rows are named "{classname}.{name}"; bare unit-test names such as
    # "state" repeat across packages, so a suffix match must be unambiguous.
    exact = recurrence.get(f"{classname}.{name}")
    if exact is not None or not name:
        return exact
    matches = [v for k, v in recurrence.items() if k.endswith(name)]
    return matches[0] if len(matches) == 1 else None


def github_json(path):
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return fetch_json(f"{GITHUB_API}{path}", headers=headers)


def expand_rle(statuses):
    out = []
    for run in statuses or []:
        out.extend([run.get("value", NO_RESULT)] * run.get("count", 0))
    return out


def overall_statuses(rows, ncols):
    row = next((r for r in rows if r.get("name", "").endswith(".Overall")), None)
    if row:
        return expand_rle(row.get("statuses"))
    # Without an Overall row, a build failed if any test failed in it.
    cols = [PASS] * ncols
    for r in rows:
        for i, code in enumerate(expand_rle(r.get("statuses"))[:ncols]):
            if code in FAIL_CODES:
                cols[i] = code
    return cols


def resolve_gcs_prefix(table, summary_entry):
    """Map a tab to its GCS job path ("bucket/.../job") and the source used.

    Lookup order ported from zylxjtu/k8s_test_analyzer
    TestGridClient.get_prowjob_name, validated there over long runs: the table's
    `query`, then a "{job}.Overall" row in the table, then in the summary (which
    lists only failing tabs). Its regex fallback is omitted because it maps
    windows-unit-master and windows-e2e-node-master to paths that don't exist.
    """
    query = (table.get("query") or "").strip().strip("/")
    if "/" in query and JOB_NAME_RE.match(query.rsplit("/", 1)[-1]):
        return query, "query"
    candidates = [
        ("table_overall", [r.get("name", "") for r in table.get("tests") or []]),
        ("summary_overall", [t.get("test_name", "") for t in summary_entry.get("tests") or []]),
    ]
    for source, names in candidates:
        for name in names:
            job = name[: -len(".Overall")] if name.endswith(".Overall") else ""
            if JOB_NAME_RE.match(job):
                return f"{DEFAULT_LOGS_PREFIX}/{job}", source
    return None, None


def failure_location(text):
    """First `at:` location outside the Go runtime and standard library.

    A panic's only `at:` line is runtime/panic.go, which says nothing about the
    cause, so fall back to the first such frame in the stack trace.
    """
    def outside_runtime(path):
        return "@" not in path and "/" in path and (path.startswith("/") or "." in path.split("/", 1)[0])

    for path in LOCATION_RE.findall(text):
        if outside_runtime(path):
            return path
    for path, _ in FRAME_RE.findall(text):
        if outside_runtime(path):
            return path
    return ""


def tested_commit(revision, log_text=""):
    """Kubernetes commit a build tested.

    E2E jobs record it in finished.json as "v1.35.11-7+d06ebb6f157f94". Unit jobs
    record only "master" there, but their build log has the `gitCommit=` linker flag.
    """
    revision = revision or ""
    match = REVISION_SHA_RE.search(revision)
    if match:
        return match.group(1)
    if re.fullmatch(r"[0-9a-f]{7,40}", revision):
        return revision
    match = GIT_COMMIT_RE.search(log_text or "")
    return match.group(1) if match else None


def unit_package(classname, name):
    """Go package of a unit-test JUnit case, e.g. "[sig-node] k8s.io/kubernetes/pkg/kubelet" + "allocation"."""
    cls = re.sub(r"^\[[^\]]*\]\s*", "", classname).strip()
    if cls.startswith("k8s.io/") and name and not re.search(r"\s", name):
        return f"{cls}/{name}"
    return ""


def k8s_path(path, package=""):
    """Map a stack-trace source path to a path in kubernetes/kubernetes, or None.

    Candidates for staging repositories and unit-test file names are guesses that
    the caller must verify.
    """
    if "@" in path:  # a module-cache copy of another repository
        return None
    if path.startswith("/"):
        path = re.sub(r"^.*?/src/", "", path)
    if path.startswith("k8s.io/kubernetes/"):
        return path[len("k8s.io/kubernetes/"):]
    match = re.match(r"k8s\.io/([\w-]+)/(.+)", path)
    if match:
        return f"staging/src/k8s.io/{match.group(1)}/{match.group(2)}"
    if "/" not in path:
        if package.startswith("k8s.io/kubernetes/"):
            return f"{package[len('k8s.io/kubernetes/'):]}/{path}"
        if package == "k8s.io/kubernetes":
            return path
    return None


_URL_EXISTS = {}


def url_exists(url):
    if url not in _URL_EXISTS:
        try:
            req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=20):
                _URL_EXISTS[url] = True
        except (OSError, http.client.HTTPException):
            _URL_EXISTS[url] = False
    return _URL_EXISTS[url]


def source_frames(text, classname, name, commit, exists=url_exists):
    """Kubernetes source lines cited by a failure, with links at the tested commit."""
    if not commit:
        return []
    package = unit_package(classname, name)
    frames, seen = [], set()
    for path, line in FRAME_RE.findall(text):
        rel = k8s_path(path, package)
        if not rel or (rel, line) in seen:
            continue
        seen.add((rel, line))
        if len(seen) > MAX_FRAME_CANDIDATES:
            break
        raw = f"{K8S_RAW}/{commit}/{rel}"
        if exists(raw):
            frames.append({"path": rel, "line": int(line), "url": f"{K8S_BLOB}/{commit}/{rel}#L{line}", "raw_url": raw})
            if len(frames) == MAX_SOURCE_FRAMES:
                break
    return frames


def test_components(name, classname=""):
    """SIG and feature tags, as in k8s_test_analyzer JUnitParser.extract_test_name_components.

    Unit-test JUnit puts the SIG in the classname, e2e JUnit in the test name.
    """
    text = f"{classname} {name}"
    sig = re.search(r"\[sig-([^\]]+)\]", text)
    feature = re.search(r"\[Feature:([^\]]+)\]", text)
    return (sig.group(1) if sig else None), (feature.group(1) if feature else None)


def status_char(code):
    if code in PASS_CODES:
        return "P"
    if code in FAIL_CODES:
        return "F"
    if code == FLAKY:
        return "K"
    if code == RUNNING:
        return "R"
    return "-"


def latest_finished(overall, builds, pending=()):
    """Column index of the latest finished build, newest first, or None.

    Running builds, and column indexes in `pending` (no finished.json yet), are skipped.
    """
    for i, code in enumerate(overall[: len(builds)]):
        if code not in PENDING_CODES and i not in pending:
            return i
    return None


def select_build(overall, builds, last_triaged, pending=()):
    """Select the latest finished build if it failed; older failures are never selected."""
    i = latest_finished(overall, builds, pending)
    if i is None or overall[i] not in FAIL_CODES:
        return None
    return {"index": i, "build": builds[i], "new": is_newer(builds[i], last_triaged)}


def collect_junit(info, bucket, base, max_text=MAX_FAILURE_TEXT, passed=None):
    """Fetch and parse every JUnit file of one build. Returns (counts, failures); with a `passed` set, also adds
    the (classname, name) of every case that ran and passed."""
    junit = {"files": [], "cases": 0, "failed": 0, "skipped": 0}
    failures = []
    try:
        listing = fetch_json(
            f"{GCS}/storage/v1/b/{bucket}/o?prefix={urllib.parse.quote(base + '/')}"
            f"&matchGlob={urllib.parse.quote('**/junit*.xml')}&fields=items(name,size)"
        )
        for item in listing.get("items", []):
            rel = item["name"][len(base) + 1:]
            junit["files"].append({"path": rel, "size": int(item.get("size", 0))})
            try:
                data = fetch(f"{GCS}/{bucket}/{base}/{rel}", max_bytes=MAX_JUNIT_BYTES, timeout=120)
                c, f, s, fl = parse_junit(data, max_text, passed)
                junit["cases"] += c
                junit["failed"] += f
                junit["skipped"] += s
                failures.extend(fl)
            except (FetchError, ET.ParseError) as e:
                record_failure(info, f"JUnit {rel}", e)
    except FetchError as e:
        record_failure(info, "JUnit listing", e)
    return junit, failures


def normalize(text):
    for pattern, repl in NORMALIZERS:
        text = pattern.sub(repl, text)
    return text.strip()


def signature(text, location=""):
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    lines = [l for l in lines if not l.startswith("There were additional failures")][:4]
    key = normalize("\n".join(lines)) + "|" + location
    return hashlib.sha1(key.encode()).hexdigest()[:12]


def excerpt(text):
    lines = text.splitlines()
    keep = lines[:12] + [l for l in lines[12:] if re.match(r"\s*(In \[.+\] at: |message: |reason: )", l)]
    out = "\n".join(keep)
    return out if len(out) <= MAX_EXCERPT else out[:MAX_EXCERPT] + "\n...[truncated]"


def test_keys(name, classname, text):
    """Stable keys for the tests behind one JUnit failure, written into issues as `sigwin-test:` tokens so later
    runs find the issue even when the error text, and with it the signature, changes.

    A unit job records one case per package, so its keys are `<package dir>.<Go test>` for each `--- FAIL:` line,
    with the directory as it is in kubernetes/kubernetes (`staging/src/` for other k8s.io modules).
    Any other case, such as an e2e test or a package that failed without naming a test, gets one key from a hash
    of its name, which may contain spaces and brackets."""
    package = re.sub(r"^\[[^\]]*\]\s*", "", classname or "")
    names = sorted(set(FAIL_TEST_RE.findall(text or "")))
    if names:
        return [f"{repo_dir(f'{package}/{name}')}.{t}" for t in names]
    digest = hashlib.sha1(f"{package}/{short_test_name(name)}".encode()).hexdigest()[:12]
    return [f"case.{digest}"]


def repo_dir(import_path):
    if import_path.startswith("k8s.io/kubernetes/"):
        return import_path.removeprefix("k8s.io/kubernetes/")
    return f"staging/src/{import_path}" if import_path.startswith("k8s.io/") else import_path


def short_test_name(name):
    name = re.sub(r"^.*?suite\.", "", name)
    name = re.sub(r"\[[^\]]*\]", " ", name)
    return re.sub(r"\s+", " ", name).strip().lower()


def safe_name(tab):
    return re.sub(r"[^A-Za-z0-9._-]", "_", tab)


def parse_junit(data, max_text=MAX_FAILURE_TEXT, passed=None):
    # Cleanup from k8s_test_analyzer JUnitParser._sanitize_xml.
    data = re.sub(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]", b"", data)
    data = data.replace(b"]]>]]>", b"]]]]><![CDATA[>")
    cases = failed = skipped = 0
    failures = []
    for _, el in ET.iterparse(io.BytesIO(data)):
        if el.tag != "testcase":
            continue
        cases += 1
        was_skipped = el.find("skipped") is not None
        if was_skipped:
            skipped += 1
        bad = el.find("failure")
        if bad is None:
            bad = el.find("error")
        if bad is not None:
            failed += 1
            text = (bad.text or bad.get("message") or "").strip()
            failures.append({
                "name": el.get("name", ""),
                "classname": el.get("classname", ""),
                "text": text[:max_text],
            })
        elif passed is not None and not was_skipped:
            passed.add((el.get("classname", ""), el.get("name", "")))
        el.clear()
    return cases, failed, skipped, failures


def build_log_excerpt(text):
    lines = text.splitlines()[1:]  # the first line is partial after a ranged read
    parts = []
    for i, line in enumerate(lines):
        if re.match(r"Summarizing \d+ Failures?:", line):
            parts.append("## Ginkgo summary\n" + "\n".join(lines[i:i + 40]))
            break
    results = [
        l for l in lines
        if re.match(r"(Ran \d+ of \d+ Specs|(FAIL|SUCCESS)! -- |Test Suite (Failed|Passed))", l)
        or PROW_TIMEOUT_RE.search(l)
    ]
    if results:
        parts.append("## Result lines\n" + "\n".join(results))
    windows, last_end, size = [], -1, 0
    for i, line in enumerate(lines):
        if i <= last_end or not ERROR_LINE_RE.search(line):
            continue
        start, end = max(0, i - 3, last_end + 1), min(len(lines), i + 4)
        chunk = "\n".join(lines[start:end])
        if len(windows) >= 12 or size + len(chunk) > 8000:
            break
        windows.append(f"[line {start + 1}]\n{chunk}")
        size += len(chunk)
        last_end = end - 1
    if windows:
        parts.append("## Error windows (Spyglass buildlog regex)\n" + "\n...\n".join(windows))
    parts.append("## Tail\n" + "\n".join(lines[-60:]))
    last_error = next((l for l in reversed(lines) if ERROR_LINE_RE.search(l)), "")
    timeout = next((m.group(1) for m in map(PROW_TIMEOUT_RE.search, lines) if m), "")
    return "\n\n".join(parts), last_error, timeout


def collect_tab(tab, summary, args, last_triaged, out_dir):
    info = {
        "tab": tab,
        "status": summary.get("overall_status"),
        "testgrid_url": f"{TESTGRID}/{args.dashboard}#{urllib.parse.quote(tab)}",
        "latest_green": summary.get("latest_green"),
        "errors": [],
        "missing": [],
    }
    try:
        table = fetch_json(
            f"{TESTGRID}/{args.dashboard}/table?tab={urllib.parse.quote(tab)}"
            f"&exclude-non-failed-tests=&dashboard={args.dashboard}"
        )
    except FetchError as e:
        record_failure(info, "TestGrid table", e)
        return info

    builds = table.get("changelists", [])
    timestamps = table.get("timestamps", [])
    rows = table.get("tests", [])
    query, source = resolve_gcs_prefix(table, summary)
    if not query:
        info["errors"].append("TestGrid table: could not resolve the job's GCS path")
        return info
    bucket, _, prefix = query.partition("/")
    info.update(job=prefix.rsplit("/", 1)[-1], gcs_prefix=query, job_source=source)

    overall = overall_statuses(rows, len(builds))
    pending, finished, latest = set(), None, None
    while True:
        latest = latest_finished(overall, builds, pending)
        if latest is None:
            break
        try:
            finished = fetch_json(f"{GCS}/{bucket}/{prefix}/{builds[latest]}/finished.json")
            break
        except FetchError as e:
            # GCS, not TestGrid, decides completion (as k8s_test_analyzer's
            # GCSClient.is_build_finished does): without finished.json the build
            # is still running, so the next older build is the latest finished.
            if e.status == 404:
                pending.add(latest)
                continue
            record_failure(info, "finished.json", e)
            break
    info["recent"] = "".join(
        "R" if i in pending else status_char(c) for i, c in enumerate(overall[: args.lookback])
    )
    if pending:
        info["running_builds"] = [builds[i] for i in sorted(pending)]
    sel = select_build(overall, builds, last_triaged, pending)
    info["selected"] = sel
    if latest is None:
        return info

    build = builds[latest]
    base = f"{prefix}/{build}"
    obj_url = f"{GCS}/{bucket}/{base}"
    info["latest_build"] = build
    info["result"] = "failed" if overall[latest] in FAIL_CODES else "passed"
    if latest < len(timestamps):
        info["started_at"] = datetime.datetime.fromtimestamp(
            timestamps[latest] / 1000, datetime.timezone.utc
        ).isoformat()
    info["prow_url"] = f"{PROW}/{query}/{build}"
    info["gcs_url"] = f"https://gcsweb.k8s.io/gcs/{query}/{build}/"

    # Test counts are reported for every tab; full evidence only for new failures.
    junit, failures = collect_junit(info, bucket, base)
    info["junit"] = junit
    if not sel or not sel["new"]:
        return info

    if finished is not None:
        meta = finished.get("metadata") or {}
        info["finished"] = {
            "result": finished.get("result"),
            "passed": finished.get("passed"),
            "timestamp": finished.get("timestamp"),
            "revision": meta.get("revision") or finished.get("revision"),
            "metadata": {k: v for k, v in meta.items() if isinstance(v, str) and len(v) <= 200},
        }

    list_url = f"{GCS}/storage/v1/b/{bucket}/o"
    try:
        listing = fetch_json(
            f"{list_url}?prefix={urllib.parse.quote(base + '/artifacts/')}&delimiter=/&fields=prefixes"
        )
        info["artifact_dirs"] = [p[len(base) + 1:] for p in listing.get("prefixes", [])]
    except FetchError as e:
        record_failure(info, "artifact listing", e)

    recurrence = {}
    for row in rows:
        statuses = [c for c in expand_rle(row.get("statuses"))[: args.lookback] if c not in PENDING_CODES]
        recurrence[row.get("name", "")] = f"{sum(1 for c in statuses if c in FAIL_CODES)}/{len(statuses)}"

    fname = safe_name(tab)
    log = ""
    last_error = timeout = ""
    try:
        log = fetch(
            f"{obj_url}/build-log.txt",
            headers={"Range": f"bytes=-{LOG_TAIL_BYTES}"},
            max_bytes=LOG_TAIL_BYTES,
        ).decode("utf-8", "replace")
        text, last_error, timeout = build_log_excerpt(log)
        (out_dir / "tabs" / f"{fname}.build-log.txt").write_text(text)
        info["build_log_file"] = f"tabs/{fname}.build-log.txt"
    except FetchError as e:
        record_failure(info, "build-log.txt", e)
    if timeout:
        info["job_timeout"] = timeout

    revision = (info.get("finished") or {}).get("revision")
    commit = tested_commit(revision, log)
    if not commit and not REVISION_SHA_RE.search(revision or ""):
        try:  # unit jobs print the commit near the start of a long log
            head = fetch(
                f"{obj_url}/build-log.txt", headers={"Range": f"bytes=0-{LOG_TAIL_BYTES - 1}"}, max_bytes=LOG_TAIL_BYTES
            ).decode("utf-8", "replace")
            commit = tested_commit(None, head)
        except FetchError:
            pass
    info["tested_commit"] = commit
    # Commits of the other repositories the job checked out, for reading their source.
    repo_commits = {"kubernetes/kubernetes": commit} if commit else {}
    try:
        records = fetch_json(f"{obj_url}/clone-records.json")
        for record in records if isinstance(records, list) else []:
            refs, sha = record.get("refs") or {}, record.get("final_sha")
            if refs.get("org") and refs.get("repo") and sha:
                repo_commits[f"{refs['org']}/{refs['repo']}"] = sha
    except FetchError as e:
        record_failure(info, "clone-records.json", e)
    info["repo_commits"] = repo_commits

    full = []
    info["failures"] = []
    for f in failures[: args.max_failures]:
        location = failure_location(f["text"])
        sig_owner, feature = test_components(f["name"], f["classname"])
        info["failures"].append({
            "name": f["name"],
            "classname": f["classname"],
            "sig": sig_owner,
            "feature": feature,
            "signature": signature(f["text"], location),
            "location": location,
            "source": source_frames(f["text"], f["classname"], f["name"], commit),
            "recurrence": find_recurrence(recurrence, f["classname"], f["name"]),
            "setup": bool(SETUP_TEST_RE.search(f["name"])),
            "test_keys": test_keys(f["name"], f["classname"], f["text"]),
            "excerpt": excerpt(f["text"]),
        })
        full.append(f"===== {f['name']}\n{f['text']}\n")
    if len(failures) > args.max_failures:
        info["truncated_failures"] = len(failures) - args.max_failures
    if full:
        (out_dir / "tabs" / f"{fname}.failures.txt").write_text("\n".join(full))
        info["failures_file"] = f"tabs/{fname}.failures.txt"

    if info["failures"] and all(f["setup"] for f in info["failures"]):
        info["outcome"] = "setup_failure"
    elif info["failures"]:
        info["outcome"] = "test_failures"
    elif timeout:
        info["outcome"] = "job_timeout"
    elif not junit["files"]:
        info["outcome"] = "no_junit"
    else:
        info["outcome"] = "infra_failure"
    if info["outcome"] in ("job_timeout", "no_junit", "infra_failure"):
        # Scoped to the job: one log line is too weak to group infra failures
        # across jobs, so the agent decides that from the excerpts.
        result = (info.get("finished") or {}).get("result", "")
        info["last_error_line"] = last_error.strip()[:300]
        info["infra_signature"] = signature(f"{result}\n{timeout or last_error}", f"infra:{info['job']}")
    return info


def collect_tab_safe(tab, summary, args, last_triaged, out_dir):
    try:
        return collect_tab(tab, summary, args, last_triaged, out_dir)
    except Exception as e:  # one tab's unexpected failure must not lose the whole run
        return {"tab": tab, "status": summary.get("overall_status"), "errors": [f"collector error: {e!r}"],
                "missing": []}


def parse_time(text):
    try:
        return datetime.datetime.fromisoformat(text.replace("Z", "+00:00")) if text else None
    except ValueError:
        return None


def fetch_issues(repo, labels, state="open", since=None):
    query = f"state={state}&per_page=100&labels={urllib.parse.quote(labels)}"
    if since:
        query += f"&since={since}"
    issues = github_json(f"/repos/{repo}/issues?{query}")
    return [i for i in issues if "pull_request" not in i]


def issue_record(repo, issue):
    texts = [issue.get("body") or ""]
    if issue.get("comments"):
        comments = github_json(f"/repos/{repo}/issues/{issue['number']}/comments?per_page=100")
        texts += [c.get("body") or "" for c in comments]
    return {
        "number": issue["number"],
        "title": issue["title"],
        "url": issue["html_url"],
        "labels": [l["name"] for l in issue.get("labels", [])],
        # A second coding-agent session on the same issue would duplicate work.
        "copilot_assigned": any("copilot" in (a.get("login") or "").lower() for a in issue.get("assignees") or []),
        "signatures": sorted({s for t in texts for s in LOCAL_SIGNATURE_RE.findall(t)}),
        "test_keys": sorted({k for t in texts for k in LOCAL_TEST_RE.findall(t)}),
    }


def collect_local_issues(repo):
    return [issue_record(repo, i) for i in fetch_issues(repo, "sigwin-ci")]


def collect_closed_issues(repo, now=None):
    """`sigwin-ci` issues closed in the last CLOSED_LOOKBACK_DAYS days, with how and when they were closed."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    cutoff = now - datetime.timedelta(days=CLOSED_LOOKBACK_DAYS)
    since = cutoff.isoformat(timespec="seconds").replace("+00:00", "Z")
    out = []
    for issue in fetch_issues(repo, "sigwin-ci", state="closed", since=since):
        closed_at = parse_time(issue.get("closed_at"))
        if not closed_at or closed_at < cutoff:
            continue
        out.append({
            **issue_record(repo, issue),
            "state_reason": issue.get("state_reason") or "completed",
            "closed_at": issue["closed_at"],
            "days_closed": (now - closed_at).days,
        })
    return out


def upstream_search_terms(cluster):
    """(phrase, directory) pairs to find open upstream PRs for a cluster: each Go test name with its package, and for
    an e2e test the longest plain part of its name with `test/e2e`. Package-level failures without test names and
    infrastructure failures get none: a bare package or job name would match hundreds of PRs."""
    terms = []
    for key in cluster.get("test_keys", []):
        if not key.startswith("case."):
            directory, _, test = key.rpartition(".")
            terms.append((test, directory))
    if not terms and cluster.get("kind") == "test":
        for name in cluster.get("tests", []):
            if " " not in name:
                continue
            parts = [p.strip() for p in re.split(r"\[[^\]]*\]", re.sub(r"^.*?suite\.", "", name))]
            best = re.sub(r'["\\]', " ", max(parts, key=len, default=""))[:100].strip()
            if len(best) >= 20:
                terms.append((best, "test/e2e"))
    return terms


def find_upstream_prs(clusters, errors, sleep=time.sleep):
    """Attach `upstream_prs`: open kubernetes/kubernetes PRs that name a failing test in their title or description and
    change files where that test lives. Naming alone isn't enough: kubernetes/kubernetes#142372 lists a failing kubelet
    test but only changes pkg/kubelet/userns. Verification drafts are skipped; their issue tracks them already.
    `upstream_prs_checked` is false when a lookup failed, so the agent doesn't start a fix that may already exist."""
    found, pulls = {}, {}

    def search(phrase):
        if phrase not in found:
            if found:
                sleep(SEARCH_SPACING_SECONDS)  # the search API allows 30 requests a minute
            q = f'repo:{UPSTREAM_REPO} is:pr is:open in:title,body "{phrase}"'
            items = github_json(f"/search/issues?q={urllib.parse.quote(q)}&per_page=20").get("items", [])
            found[phrase] = [i["number"] for i in items]
        return found[phrase]

    def pull(n):
        if n not in pulls:
            pr = github_json(f"/repos/{UPSTREAM_REPO}/pulls/{n}")
            files = github_json(f"/repos/{UPSTREAM_REPO}/pulls/{n}/files?per_page=100")
            pulls[n] = {"pr": pr, "files": [f["filename"] for f in files]}
        return pulls[n]

    for c in clusters:
        c["upstream_prs"], c["upstream_prs_checked"] = [], True
        seen = set()
        for phrase, directory in upstream_search_terms(c):
            try:
                for n in search(phrase):
                    p = pull(n)
                    if n in seen or p["pr"]["head"]["ref"].startswith(VERIFY_BRANCH_PREFIX):
                        continue
                    if directory == "test/e2e":
                        hit = any(f.startswith("test/e2e") for f in p["files"])
                    else:
                        hit = any(os.path.dirname(f) == directory for f in p["files"])
                    if hit:
                        seen.add(n)
                        c["upstream_prs"].append({
                            "number": n, "title": p["pr"]["title"], "url": p["pr"]["html_url"],
                            "author": p["pr"]["user"]["login"], "draft": p["pr"].get("draft", False),
                        })
            except (FetchError, KeyError) as e:
                c["upstream_prs_checked"] = False
                errors.append(f"upstream PRs for {phrase!r}: {e}")


def collect_upstream_issues():
    seen = {}
    for kind in ("kind/failing-test", "kind/flake"):
        for issue in fetch_issues(UPSTREAM_REPO, f"sig/windows,{kind}"):
            seen[issue["number"]] = {
                "number": issue["number"],
                "title": issue["title"],
                "url": issue["html_url"],
                "labels": [l["name"] for l in issue.get("labels", [])],
                "author_association": issue.get("author_association"),
                "updated_at": issue.get("updated_at"),
                "body_excerpt": (issue.get("body") or "")[:1500],
            }
    return sorted(seen.values(), key=lambda i: i["number"], reverse=True)


def build_clusters(tabs, local_issues, upstream, closed_issues=()):
    by_sig = {}
    priority = {t["tab"]: t.get("priority", 2) for t in tabs}
    for t in tabs:
        sel = t.get("selected") or {}
        if not sel.get("new"):
            continue
        entries = [
            (f["signature"], f["name"], f["excerpt"], "setup" if f["setup"] else "test", f.get("sig"),
             f.get("test_keys") or [])
            for f in t.get("failures", [])
        ]
        if t.get("infra_signature"):
            entries.append((
                t["infra_signature"], f"{t.get('job')}.Overall",
                t.get("job_timeout") or t.get("last_error_line") or "", t["outcome"], None, [],
            ))
        for sig, name, ex, kind, owner, keys in entries:
            c = by_sig.setdefault(sig, {
                "signature": sig,
                "priority": 2,
                "kind": kind,
                "tabs": [],
                "tests": [],
                "test_keys": [],
                "sigs": [],
                "example_excerpt": ex,
            })
            c["test_keys"] = sorted(set(c["test_keys"]) | set(keys))
            if t["tab"] not in c["tabs"]:
                c["tabs"].append(t["tab"])
            if name not in c["tests"]:
                c["tests"].append(name)
            if owner and owner not in c["sigs"]:
                c["sigs"].append(owner)
            c["priority"] = min(c["priority"], priority[t["tab"]])

    # An issue tracks a cluster if it carries the cluster's signature or a test key of its tests: the signature
    # changes with the error text, the test keys don't.
    def tracks(issue, c):
        return c["signature"] in issue["signatures"] or bool(set(c["test_keys"]) & set(issue.get("test_keys", [])))

    upstream_text = {i["number"]: (i["title"] + "\n" + i["body_excerpt"]).lower() for i in upstream}
    for c in by_sig.values():
        c["local_issues"] = sorted(i["number"] for i in local_issues if tracks(i, c))
        c["closed_issues"] = [
            {k: i[k] for k in ("number", "state_reason", "closed_at", "days_closed", "copilot_assigned")}
            for i in sorted(closed_issues, key=lambda i: i["closed_at"], reverse=True) if tracks(i, c)
        ]
        keys = [k[:60] for k in (short_test_name(n) for n in c["tests"]) if len(k) >= 25]
        c["upstream_candidates"] = [n for n, text in upstream_text.items() if any(k in text for k in keys)]
    return sorted(
        by_sig.values(),
        key=lambda c: (c["priority"], -len(c["tabs"]), c["signature"]),
    )


def test_counts(t):
    """JUnit counts for a tab's latest finished build; None when it has no JUnit."""
    junit = t.get("junit") or {}
    if not junit.get("files"):
        return {"passed": None, "failed": None, "skipped": None, "total": None}
    ran = junit["cases"] - junit["skipped"]
    return {"passed": ran - junit["failed"], "failed": junit["failed"], "skipped": junit["skipped"], "total": ran}


RESULT_ORDER = {"passed": 0, "failed": 1}
RESULT_ICON = {"passed": "✅ passed", "failed": "❌ failed"}


def ci_summary(tabs, nclusters, now=None):
    """What the status issue needs to show this run's table: the columns of render_summary, with errors and missing
    evidence as counts to keep the file small."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    run_id = os.environ.get("GITHUB_RUN_ID")
    repo, server = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    return {
        "generated_at": now.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "run_url": f"{server}/{repo}/actions/runs/{run_id}" if run_id and repo else None,
        "clusters": nclusters,
        "tabs": [{**{k: t.get(k) for k in SUMMARY_FIELDS}, "errors": len(t.get("errors") or []),
                  "missing": len(t.get("missing") or [])} for t in tabs],
    }


def render_summary(tabs, nclusters):
    """Markdown status table: passing tabs first, then failing, then unknown; priority second."""
    rows = sorted(tabs, key=lambda t: (RESULT_ORDER.get(t["result"], 2), t["priority"], t["tab"]))
    count = lambda r: sum(1 for t in tabs if t["result"] == r)
    unknown = len(tabs) - count("passed") - count("failed")
    new = sum(1 for t in tabs if t["new"])
    skipped = sum(t["skipped"] or 0 for t in tabs)
    num = lambda v: "—" if v is None else str(v)
    many = lambda v: v if isinstance(v, int) else len(v or [])  # lists here, counts in ci_summary.json
    out = [
        f"### SIG Windows CI: ✅ {count('passed')} passing, ❌ {count('failed')} failing"
        + (f", ⚪ {unknown} unknown" if unknown else "")
        + f" ({new} new to triage, {nclusters} signature clusters)",
        "",
        "| Result | P | Tab | Latest build | Recent (newest first) | Passed | Failed | Total | Outcome | Errors | Missing |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for t in rows:
        build = f"[{t['latest_build']}]({t['prow_url']})" if t.get("latest_build") else "—"
        outcome = ""
        if t["result"] == "failed":
            outcome = (t["outcome"] or "") if t["new"] else "triaged earlier"
        out.append(
            f"| {RESULT_ICON.get(t['result'], '⚪ unknown')} | {t['priority']} | {t['tab']} | {build} | "
            f"`{t['recent'] or ''}` | {num(t['passed'])} | {num(t['failed'])} | {num(t['total'])} | {outcome} | "
            f"{many(t['errors'])} | {many(t['missing'])} |"
        )
    out += [
        "",
        "- **Result**: the tab's latest finished build; running builds are skipped. ⚪ means no finished build "
        "was found or it could not be determined.",
        f"- **Passed / Failed / Total**: JUnit test cases in that build. Total is passed plus failed; skipped tests "
        f"are excluded ({skipped} skipped across all tabs). — means the build produced no JUnit, for example "
        "after a Prow job timeout.",
        "- **Outcome**: why a new failure failed. *triaged earlier* means a previous run already handled this build.",
        "- **Errors**: transient fetch failures (network errors, timeouts, HTTP 5xx after 3 retries). A new failure "
        "with errors is retried next run.",
        "- **Missing**: evidence that doesn't exist or can't be read (HTTP 404, file over the size cap, invalid JSON "
        "or XML). It is not retried.",
    ]
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--dashboard", default="sig-windows-signal")
    p.add_argument("--out", default="/tmp/gh-aw/agent/sigwin")
    p.add_argument("--memory-dir", default="/tmp/gh-aw/repo-memory/default",
                   help="gh-aw repo-memory folder holding the triage state; created if missing")
    p.add_argument("--priorities", default=str(Path(__file__).resolve().parent.parent / "sigwin-priorities.json"),
                   help="JSON file listing priority-1 tabs")
    p.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", "zylxjtu/sigwindows-ci-triage"))
    p.add_argument("--tabs", help="comma-separated subset of tabs")
    p.add_argument("--lookback", type=int, default=10,
                   help="recent builds shown in the `recent` pattern and counted in recurrence; "
                        "only the latest finished build is triaged")
    p.add_argument("--max-failures", type=int, default=30, help="failed cases kept per build")
    p.add_argument("--workers", type=int, default=6)
    args = p.parse_args()

    out_dir = Path(args.out)
    (out_dir / "tabs").mkdir(parents=True, exist_ok=True)
    memory_dir = Path(args.memory_dir)
    memory_dir.mkdir(parents=True, exist_ok=True)
    previous, errors = load_state(memory_dir / STATE_FILE)
    previous, applied, state_notes = apply_reported(previous, memory_dir)
    (memory_dir / STATE_FILE).write_text(json.dumps(previous, indent=2, sort_keys=True) + "\n")
    # The agent creates this file from scratch; `create` cannot overwrite.
    (memory_dir / REPORTED_FILE).unlink(missing_ok=True)
    token = "-".join([
        os.environ.get("GITHUB_RUN_ID", "local"), os.environ.get("GITHUB_RUN_ATTEMPT", "1"), str(int(time.time())),
    ])

    summary = fetch_json(f"{TESTGRID}/{args.dashboard}/summary")
    priority_1, notes = load_priorities(args.priorities, summary)
    errors += notes
    tabs = sorted(summary, key=lambda t: (t not in priority_1, t))
    if args.tabs:
        wanted = set(args.tabs.split(","))
        tabs = [t for t in tabs if t in wanted]

    with concurrent.futures.ThreadPoolExecutor(args.workers) as pool:
        results = list(pool.map(lambda t: collect_tab_safe(t, summary[t], args, previous.get(t), out_dir), tabs))
    for t in results:
        t["priority"] = 1 if t["tab"] in priority_1 else 2

    try:
        local_issues = collect_local_issues(args.repo)
    except FetchError as e:
        local_issues = []
        errors.append(f"local issues: {e}")
    try:
        closed_issues = collect_closed_issues(args.repo)
    except FetchError as e:
        closed_issues = []
        errors.append(f"closed issues: {e}")
    try:
        upstream = collect_upstream_issues()
    except FetchError as e:
        upstream = []
        errors.append(f"upstream issues: {e}")

    next_state = advance_state(previous, results)
    (memory_dir / PENDING_FILE).write_text(
        json.dumps({"token": token, "state": next_state}, indent=2, sort_keys=True) + "\n"
    )
    for t in results:
        (out_dir / "tabs" / f"{safe_name(t['tab'])}.json").write_text(json.dumps(t, indent=2))

    clusters = build_clusters(results, local_issues, upstream, closed_issues)
    find_upstream_prs(clusters, errors)
    manifest = {
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "dashboard": args.dashboard,
        "lookback": args.lookback,
        "new": [t["tab"] for t in results if (t.get("selected") or {}).get("new")],
        "tabs": [
            {
                "tab": t["tab"],
                "priority": t["priority"],
                "status": t.get("status"),
                "recent": t.get("recent"),
                "latest_build": t.get("latest_build"),
                "result": t.get("result"),
                **test_counts(t),
                "selected_build": (t.get("selected") or {}).get("build"),
                "new": bool((t.get("selected") or {}).get("new")),
                "outcome": t.get("outcome"),
                "prow_url": t.get("prow_url"),
                "file": f"tabs/{safe_name(t['tab'])}.json",
                "truncated_failures": t.get("truncated_failures", 0),
                "errors": t["errors"],
                "missing": t["missing"],
            }
            for t in results
        ],
        "clusters": clusters,
        "state_token": token,
        "state": {"applied_from_previous_run": applied, "notes": state_notes},
        "errors": errors,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2))
    (out_dir / "local_issues.json").write_text(json.dumps(local_issues, indent=2))
    (out_dir / "closed_issues.json").write_text(json.dumps(closed_issues, indent=2))
    (out_dir / "upstream_issues.json").write_text(json.dumps(upstream, indent=2))

    report = render_summary(manifest["tabs"], len(manifest["clusters"]))
    (memory_dir / SUMMARY_FILE).write_text(
        json.dumps(ci_summary(manifest["tabs"], len(manifest["clusters"])), indent=1) + "\n")
    print("\n".join(report))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as fh:
            fh.write("\n".join(report) + "\n")
    if tabs and all("recent" not in t for t in results):
        sys.exit("TestGrid tables could not be fetched for any tab")


if __name__ == "__main__":
    main()
