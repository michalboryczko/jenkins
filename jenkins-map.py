#!/usr/bin/env python3
"""
jenkins-map — enumerate and map the entity model of a Jenkins controller.

Read-only. Maps the object tree from jenkins-entity-model.md onto whatever a live
controller exposes:

    Item / Job / Run   (the "what runs" axis — recursed through folders)
    Node / Computer    (the "where it runs" axis)
    Queue              (where the two axes meet)
    View               (filters over the item tree)
    Credentials        (metadata only — ids/types/descriptions, NEVER secrets)
    Plugins            (the extension mechanism)
    Users              (optional; enumeration is best-effort)

Two transports:
  * http  (default) — the Stapler /api/json REST API. Rich, nested, tested.
  * cli             — jenkins-cli.jar (HTTP or WebSocket) or SSH. Coarser output,
                      for estates where only the CLI/SSH port is reachable.

Version-difference handling is DATA-DRIVEN. Rules live in an external file
(jenkins-version-rules.json by default, override with --rules). The tool detects
the running version, applies every matching rule to build a capability profile
(built-in-node naming, CLI transport availability, SSH algorithms, crumb model,
Groovy auth API, ...), and *also* live-probes the instance so an unknown/new
version still gets sensible behaviour. Adding a new version = edit the JSON.

Stdlib only — no pip install required.

Quick start:
    export JENKINS_URL=https://jenkins.example.com
    export JENKINS_USER=michal
    export JENKINS_TOKEN=11abc...            # API token, not your password

    ./jenkins-map.py                          # full map over HTTP, human tree
    ./jenkins-map.py --discover               # just the version/capability profile
    ./jenkins-map.py --transport cli          # map via jenkins-cli.jar (auto-fetched)
    ./jenkins-map.py --transport cli --ssh --ssh-port 53801
    ./jenkins-map.py --all --json -o map.json # everything, machine-readable
"""

from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------

ALL_SECTIONS = ["jobs", "nodes", "views", "queue", "credentials", "plugins", "users"]
DEFAULT_SECTIONS = ["jobs", "nodes", "views", "queue", "credentials", "plugins"]

CONTAINER_HINTS = ("Folder", "MultiBranchProject", "OrganizationFolder")

DEFAULT_RULES_FILENAME = "jenkins-version-rules.json"

# Safety-net rules, used only if the external rules file cannot be found. The
# JSON file is the editable source of truth; this mirror keeps the tool working
# standalone. Keep the two in sync when changing behaviour.
BUILTIN_RULES = {
    "defaults": {
        "builtin_node_label": "(built-in)",
        "cli_websocket": True,
        "cli_remoting": "removed",
        "agent_jnlp": "jenkins-agent.jnlp",
        "crumb_session_bound": True,
        "groovy_auth": "spring-security (ACL.SYSTEM2, lookupCredentialsInItem)",
        "ssh_legacy_algos": False,
        "weekly": False,
    },
    "rules": [
        {"id": "builtin-master-naming", "when": {"lt": "2.319"},
         "set": {"builtin_node_label": "(master)"},
         "note": "built-in node is named '(master)' in URLs (URL-encode as %28master%29)"},
        {"id": "agent-jnlp-slave", "when": {"lt": "2.319"},
         "set": {"agent_jnlp": "slave-agent.jnlp"},
         "note": "agent JNLP descriptor is 'slave-agent.jnlp', not 'jenkins-agent.jnlp'"},
        {"id": "cli-no-websocket", "when": {"lt": "2.222"},
         "set": {"cli_websocket": False},
         "note": "CLI '-webSocket' transport does not exist before 2.222 — use HTTP transport"},
        {"id": "cli-remoting-enabled", "when": {"lt": "2.165"},
         "set": {"cli_remoting": "enabled"},
         "note": "remoting-based CLI still enabled (attack surface — disable if reachable)"},
        {"id": "cli-remoting-disabled", "when": {"ge": "2.165", "lt": "2.222"},
         "set": {"cli_remoting": "disabled"},
         "note": "remoting-based CLI disabled by default (removed in 2.222)"},
        {"id": "crumb-reusable", "when": {"lt": "2.176.2"},
         "set": {"crumb_session_bound": False},
         "note": "CSRF crumbs reusable without a session cookie (pre SECURITY-626)"},
        {"id": "crumb-session-bound", "when": {"ge": "2.176.2", "lt": "2.400"},
         "set": {"crumb_session_bound": True},
         "note": "CSRF crumbs are session-bound (SECURITY-626) — API tokens sidestep this"},
        {"id": "groovy-acegi", "when": {"lt": "2.266"},
         "set": {"groovy_auth": "acegi (ACL.SYSTEM, lookupCredentials)"},
         "note": "Groovy uses org.acegisecurity.Authentication + ACL.SYSTEM; lookupCredentials(...)"},
        {"id": "ssh-legacy-algos", "when": {"lt": "2.319"},
         "set": {"ssh_legacy_algos": True},
         "note": "SSHD offers only ssh-rsa; OpenSSH 8.8+ needs -o PubkeyAcceptedAlgorithms=+ssh-rsa"},
        {"id": "weekly-2143", "when": {"in": ["2.143"]},
         "set": {"weekly": True},
         "note": "2.143 is a WEEKLY, not an LTS — no security backports"},
        {"id": "version-unknown", "when": {"unknown": True},
         "note": "could not read the version — falling back to live probing and modern defaults"},
    ],
}


class JenkinsError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------------------
# Config (.env) and per-host output recording
# ---------------------------------------------------------------------------


def load_dotenv(path: str | None) -> dict:
    """Minimal KEY=VALUE .env parser (no third-party dependency)."""
    data: dict = {}
    if not path or not os.path.isfile(path):
        return data
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("export "):
                    line = line[len("export "):]
                if "=" not in line:
                    continue
                key, val = line.split("=", 1)
                key, val = key.strip(), val.strip()
                # strip an inline comment on unquoted values
                if val and val[0] not in "\"'" and "#" in val:
                    val = val.split("#", 1)[0].strip()
                if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
                    val = val[1:-1]
                data[key] = val
    except OSError:
        pass
    return data


def _env_path(explicit: str | None) -> str | None:
    if explicit:
        return explicit
    here = os.path.dirname(os.path.abspath(__file__))
    for cand in (".env", os.path.join(here, ".env")):
        if os.path.isfile(cand):
            return cand
    return None


def _now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def slug_host(url_or_host: str) -> str:
    s = url_or_host or "unknown-host"
    if "://" in s:
        p = urllib.parse.urlparse(s)
        s = p.netloc or p.path
    s = s.split("@")[-1]                          # drop any embedded credentials
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", s).strip("._-")
    return s or "unknown-host"


def _slug_path(url: str) -> str:
    p = urllib.parse.urlparse(url)
    s = re.sub(r"[^A-Za-z0-9]+", "-", p.path.strip("/")).strip("-")
    return (s or "root")[:50]


def _redact_header(key: str, value: str) -> str:
    if key.lower() == "authorization":
        scheme = value.split(" ", 1)[0] if " " in value else "Basic"
        return f"{scheme} <redacted>"
    return value


def count_tree(items: list) -> tuple[int, int]:
    jobs = folders = 0
    for it in items or []:
        if it.get("container"):
            folders += 1
            cj, cf = count_tree(it.get("children", []))
            jobs += cj
            folders += cf
        else:
            jobs += 1
    return jobs, folders


class Recorder:
    """Writes per-host output under <base>/hosts/<host>/:

        map.json / map.txt   the parsed map (structured + human)
        manifest.json        run metadata + counts
        calls.jsonl          one line per HTTP/CLI call (index)
        raw/NNNN_*.txt       full request/response (or argv+stdout/stderr) per call

    Request Authorization headers are redacted. The output tree is meant to stay
    local (it is gitignored) — raw bodies are stored as received.
    """

    def __init__(self, host_dir: str, capture_raw: bool = True):
        self.dir = host_dir
        self.raw_dir = os.path.join(host_dir, "raw")
        self.capture_raw = capture_raw
        self.seq = 0
        self.index: list = []
        os.makedirs(self.dir, exist_ok=True)
        if capture_raw:
            if os.path.isdir(self.raw_dir):
                shutil.rmtree(self.raw_dir)      # start each run with a clean raw/
            os.makedirs(self.raw_dir, exist_ok=True)

    def _next(self) -> int:
        self.seq += 1
        return self.seq

    def _write(self, fname: str, text: str):
        with open(os.path.join(self.raw_dir, fname), "w", encoding="utf-8") as fh:
            fh.write(text if text.endswith("\n") else text + "\n")

    def record_http(self, method, url, req_headers, status, resp_headers, body, error=None):
        seq = self._next()
        fname = f"{seq:04d}_{method}_{_slug_path(url)}.txt"
        self.index.append({"seq": seq, "kind": "http", "method": method, "url": url,
                           "status": status, "bytes": len(body or b""), "error": error,
                           "ts": _now_iso(), "file": fname if self.capture_raw else None})
        if not self.capture_raw:
            return
        lines = [f"# jenkins-map HTTP call #{seq}  {_now_iso()}", f"{method} {url}"]
        for k, v in req_headers:
            lines.append(f"> {k}: {_redact_header(k, v)}")
        lines.append("")
        if status is None:
            lines.append(f"< ERROR: {error}")
        else:
            lines.append(f"< HTTP {status}")
            for k, v in resp_headers:
                lines.append(f"< {k}: {v}")
            lines.append("")
            try:
                lines.append(body.decode("utf-8"))
            except (UnicodeDecodeError, AttributeError):
                lines.append(f"<{len(body or b'')} bytes of non-text body>")
        self._write(fname, "\n".join(lines))

    def record_cli(self, argv, rc, stdout, stderr):
        seq = self._next()
        cmd = argv[-1] if argv else "cmd"
        slug = re.sub(r"[^A-Za-z0-9]+", "-", cmd)[:40] or "cmd"
        fname = f"{seq:04d}_cli_{slug}.txt"
        self.index.append({"seq": seq, "kind": "cli", "argv": argv, "rc": rc,
                           "ts": _now_iso(), "file": fname if self.capture_raw else None})
        if not self.capture_raw:
            return
        lines = [f"# jenkins-map CLI call #{seq}  {_now_iso()}",
                 "$ " + " ".join(argv), f"(rc={rc})", "",
                 "--- stdout ---", stdout or "", "--- stderr ---", stderr or ""]
        self._write(fname, "\n".join(lines))

    def finalize(self, result: dict, json_text: str, human_text: str) -> dict:
        inst = result.get("instance", {})
        jobs, folders = count_tree(result.get("jobs", []))
        creds = 0
        for store in (result.get("credentials") or {}).values():
            if isinstance(store, dict):
                for dd in store.get("domains", {}).values():
                    if isinstance(dd, dict):
                        creds += len(dd.get("credentials", []))
        nodes = result.get("nodes")
        manifest = {
            "generated": _now_iso(),
            "tool": "jenkins-map/1.1",
            "source": result.get("source"),
            "version": inst.get("version"),
            "transport": inst.get("transport"),
            "sections": [s for s in ALL_SECTIONS if s in result],
            "counts": {
                "folders": folders, "jobs": jobs,
                "nodes": len(nodes.get("computers", [])) if isinstance(nodes, dict) else 0,
                "views": len(result.get("views") or []),
                "plugins": len(result.get("plugins") or []),
                "credentials": creds,
                "raw_calls": self.seq,
            },
            "capabilities": inst.get("capabilities"),
            "warnings": result.get("errors") or {},
        }
        written = {}
        for name, text in (("map.json", json_text + "\n"), ("map.txt", human_text + "\n"),
                           ("manifest.json", json.dumps(manifest, indent=2) + "\n")):
            path = os.path.join(self.dir, name)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
            written[name] = path
        with open(os.path.join(self.dir, "calls.jsonl"), "w", encoding="utf-8") as fh:
            for entry in self.index:
                fh.write(json.dumps(entry) + "\n")
        written["calls.jsonl"] = os.path.join(self.dir, "calls.jsonl")
        return written


# ---------------------------------------------------------------------------
# Version profile (data-driven; see jenkins-version-rules.json)
# ---------------------------------------------------------------------------


def _vt(ver: str | None) -> tuple[int, ...] | None:
    """Parse a version string to a 3-tuple padded with zeros, or None."""
    if not ver:
        return None
    parts: list[int] = []
    for chunk in str(ver).split(".")[:3]:
        num = ""
        for ch in chunk:
            if ch.isdigit():
                num += ch
            else:
                break
        if num == "":
            break
        parts.append(int(num))
    if not parts:
        return None
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def _match(when: dict | None, vt: tuple | None) -> bool:
    if not when:
        return True
    if when.get("always"):
        return True
    wants_unknown = bool(when.get("unknown"))
    if vt is None:
        # An unreadable version matches only 'unknown' (or 'always', above) rules;
        # version comparisons can't be evaluated without a version.
        return wants_unknown
    if wants_unknown:
        # An 'unknown'-gated rule must NOT match a version we *did* read.
        return False
    for op, val in when.items():
        if op in ("always", "unknown"):
            continue
        if op == "eq":
            if vt != _vt(val):
                return False
        elif op == "in":
            if vt not in [_vt(x) for x in val]:
                return False
        elif op == "lt":
            if not (vt < _vt(val)):
                return False
        elif op == "le":
            if not (vt <= _vt(val)):
                return False
        elif op == "gt":
            if not (vt > _vt(val)):
                return False
        elif op == "ge":
            if not (vt >= _vt(val)):
                return False
        else:
            return False  # unknown operator -> fail safe
    return True


class VersionProfile:
    def __init__(self, defaults: dict, rules: list):
        self.defaults = defaults
        self.rules = rules

    @classmethod
    def load(cls, path: str | None) -> "VersionProfile":
        candidates = []
        if path:
            candidates.append(path)
        else:
            here = os.path.dirname(os.path.abspath(__file__))
            candidates.append(os.path.join(here, DEFAULT_RULES_FILENAME))
            candidates.append(DEFAULT_RULES_FILENAME)
        for cand in candidates:
            if cand and os.path.isfile(cand):
                try:
                    with open(cand, "r", encoding="utf-8") as fh:
                        data = json.load(fh)
                    return cls(data.get("defaults", {}), data.get("rules", []))
                except (ValueError, OSError) as e:
                    print(f"warning: could not load rules from {cand}: {e}; "
                          f"using built-in rules", file=sys.stderr)
                    break
        if path:
            print(f"warning: rules file {path!r} not found; using built-in rules",
                  file=sys.stderr)
        return cls(BUILTIN_RULES["defaults"], BUILTIN_RULES["rules"])

    def resolve(self, version: str | None) -> dict:
        vt = _vt(version)
        caps = dict(self.defaults)
        notes: list[str] = []
        matched: list[str] = []
        for rule in self.rules:
            if _match(rule.get("when"), vt):
                matched.append(rule.get("id", "?"))
                for k, v in (rule.get("set") or {}).items():
                    caps[k] = v
                if rule.get("note"):
                    notes.append(rule["note"])
        return {"version": version, "capabilities": caps,
                "notes": notes, "matched_rules": matched}


# ---------------------------------------------------------------------------
# HTTP transport
# ---------------------------------------------------------------------------


class HttpTransport:
    def __init__(self, base: str, user: str | None, token: str | None,
                 timeout: float = 30.0, insecure: bool = False):
        if not base:
            raise JenkinsError("no Jenkins URL (pass --url or set JENKINS_URL)")
        self.base = base.rstrip("/") + "/"
        self.timeout = timeout
        self.insecure = insecure
        self.version: str | None = None

        handlers = []
        if insecure:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            handlers.append(urllib.request.HTTPSHandler(context=ctx))
        self._opener = urllib.request.build_opener(*handlers)

        self._headers = {"Accept": "application/json", "User-Agent": "jenkins-map/1.1"}
        if user is not None and token is not None:
            raw = f"{user}:{token}".encode("utf-8")
            self._headers["Authorization"] = "Basic " + base64.b64encode(raw).decode("ascii")
        self.recorder: Recorder | None = None

    def _record(self, method, url, status, resp_headers, body, error=None):
        if self.recorder:
            self.recorder.record_http(
                method, url, list(self._headers.items()), status,
                list(resp_headers.items()) if resp_headers else [], body, error=error)

    def _full_url(self, path: str) -> str:
        if path.startswith("http://") or path.startswith("https://"):
            return path
        return self.base + path.lstrip("/")

    def get_json(self, path: str, tree: str | None = None,
                 params: dict | None = None) -> dict:
        query = dict(params or {})
        if tree:
            query["tree"] = tree
        url = self._full_url(path)
        if "api/json" not in url:
            url = url.rstrip("/") + "/api/json"
        if query:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(query)

        req = urllib.request.Request(url, headers=self._headers, method="GET")
        try:
            resp = self._opener.open(req, timeout=self.timeout)
        except urllib.error.HTTPError as e:
            err_body = b""
            try:
                err_body = e.read()
            except Exception:  # noqa: BLE001 — best-effort capture of the error body
                pass
            self._record("GET", url, e.code, getattr(e, "headers", None), err_body,
                         error=f"{e.code} {e.reason}")
            hint = {401: " (auth failed — check --user/--token)",
                    403: " (forbidden — account lacks permission)",
                    404: " (not found — endpoint may not exist on this version)"}.get(e.code, "")
            raise JenkinsError(f"HTTP {e.code} {e.reason} for {url}{hint}", status=e.code)
        except urllib.error.URLError as e:
            self._record("GET", url, None, None, b"", error=str(e.reason))
            raise JenkinsError(f"cannot reach {url}: {e.reason}")
        except (socket.timeout, TimeoutError):
            self._record("GET", url, None, None, b"", error="timeout")
            raise JenkinsError(f"timed out after {self.timeout}s for {url}")

        if self.version is None:
            self.version = resp.headers.get("X-Jenkins")
        body = resp.read()
        self._record("GET", url, getattr(resp, "status", 200), resp.headers, body)
        try:
            return json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as e:
            raise JenkinsError(f"non-JSON response from {url}: {e}")

    def detect_version(self) -> str | None:
        try:
            self.get_json("api/json", tree="mode")
        except JenkinsError:
            pass
        return self.version


# ---------------------------------------------------------------------------
# CLI / SSH transport
# ---------------------------------------------------------------------------


class CliTransport:
    """Wraps jenkins-cli.jar (HTTP/WebSocket) or the SSH client."""

    def __init__(self, base_url: str, user: str | None, token: str | None,
                 caps: dict, jar: str | None = None, java: str = "java",
                 ssh: bool = False, ssh_host: str | None = None,
                 ssh_port: int | None = None, insecure: bool = False,
                 timeout: float = 60.0, extra_flags: list | None = None):
        self.base_url = base_url.rstrip("/") + "/" if base_url else base_url
        self.user = user
        self.token = token
        self.caps = caps
        self.java = java
        self.timeout = timeout
        self.insecure = insecure
        self.extra_flags = extra_flags or []
        self.mode = "ssh" if ssh else "jar"
        self._authfile: str | None = None
        self.transport_desc = ""
        self.recorder: Recorder | None = None

        parsed = urllib.parse.urlparse(self.base_url) if self.base_url else None
        if self.mode == "ssh":
            self.ssh_host = ssh_host or (parsed.hostname if parsed else None)
            self.ssh_port = ssh_port or 22
            if not self.ssh_host:
                raise JenkinsError("SSH transport needs a host (--ssh-host or a --url)")
            if not self.user:
                raise JenkinsError("SSH transport needs --user")
            algos = " +ssh-rsa" if caps.get("ssh_legacy_algos") else ""
            self.transport_desc = f"ssh {self.user}@{self.ssh_host}:{self.ssh_port}{algos}"
        else:
            if not self.base_url:
                raise JenkinsError("CLI (jar) transport needs --url")
            self.jar = jar or self._ensure_jar()
            if not (self.user and self.token):
                raise JenkinsError("CLI (jar) transport needs --user and --token")
            self._authfile = self._write_authfile()
            ws = bool(caps.get("cli_websocket"))
            self.transport_desc = f"jar {self.jar} ({'-webSocket' if ws else 'HTTP'})"

    # -- setup helpers --
    def _ensure_jar(self) -> str:
        host = urllib.parse.urlparse(self.base_url).hostname or "jenkins"
        key = hashlib.sha1(self.base_url.encode()).hexdigest()[:10]
        cache = os.path.join(tempfile.gettempdir(), f"jenkins-map-cli-{host}-{key}.jar")
        if os.path.isfile(cache) and os.path.getsize(cache) > 0:
            return cache
        url = self.base_url + "jnlpJars/jenkins-cli.jar"
        ctx = None
        if self.insecure:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        try:
            with urllib.request.urlopen(url, timeout=self.timeout, context=ctx) as r:
                data = r.read()
            with open(cache, "wb") as fh:
                fh.write(data)
        except Exception as e:  # noqa: BLE001 — surface a clear, actionable error
            raise JenkinsError(f"could not fetch jenkins-cli.jar from {url}: {e}; "
                               f"pass --cli-jar with a local copy")
        return cache

    def _write_authfile(self) -> str:
        fd, path = tempfile.mkstemp(prefix="jenkins-map-auth-")
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(f"{self.user}:{self.token}")
        return path

    def close(self):
        if self._authfile and os.path.isfile(self._authfile):
            try:
                os.remove(self._authfile)
            except OSError:
                pass
            self._authfile = None

    # -- command execution --
    def _build_argv(self, cmd_args: list) -> list:
        if self.mode == "ssh":
            opts = []
            if self.caps.get("ssh_legacy_algos"):
                opts += ["-o", "PubkeyAcceptedAlgorithms=+ssh-rsa",
                         "-o", "HostKeyAlgorithms=+ssh-rsa"]
            return (["ssh", *opts, "-p", str(self.ssh_port), "-l", str(self.user),
                     self.ssh_host] + list(cmd_args))
        argv = [self.java, "-jar", self.jar, "-s", self.base_url]
        if self.insecure:
            argv.append("-noCertificateCheck")
        if self.caps.get("cli_websocket"):
            argv.append("-webSocket")
        argv += self.extra_flags
        argv += ["-auth", f"@{self._authfile}"]
        return argv + list(cmd_args)

    def run(self, cmd_args: list, stdin: str | None = None) -> tuple[int, str, str]:
        argv = self._build_argv(cmd_args)
        try:
            proc = subprocess.run(
                argv, input=stdin, capture_output=True, text=True,
                timeout=self.timeout,
            )
        except FileNotFoundError as e:
            if self.recorder:
                self.recorder.record_cli(argv, None, "", f"{argv[0]!r} not found: {e}")
            raise JenkinsError(f"cannot run CLI ({argv[0]!r} not found): {e}")
        except subprocess.TimeoutExpired:
            if self.recorder:
                self.recorder.record_cli(argv, None, "", "timeout")
            raise JenkinsError(f"CLI command timed out after {self.timeout}s: "
                               f"{' '.join(cmd_args)}")
        if self.recorder:
            self.recorder.record_cli(argv, proc.returncode, proc.stdout, proc.stderr)
        return proc.returncode, proc.stdout, proc.stderr

    def run_ok(self, cmd_args: list, stdin: str | None = None) -> str:
        rc, out, err = self.run(cmd_args, stdin=stdin)
        if rc != 0:
            raise JenkinsError(f"CLI '{' '.join(cmd_args)}' failed (rc={rc}): "
                               f"{err.strip() or out.strip()}")
        return out

    def detect_version(self) -> str | None:
        try:
            return self.run_ok(["version"]).strip() or None
        except JenkinsError:
            return None

    def help_commands(self) -> list:
        rc, out, err = self.run(["help"])
        return parse_help_commands(out + "\n" + err)


# ---------------------------------------------------------------------------
# CLI output parsers (pure functions — unit-tested offline)
# ---------------------------------------------------------------------------


def parse_help_commands(text: str) -> list:
    cmds = []
    for line in text.splitlines():
        m = re.match(r"^  ([a-zA-Z][\w-]+)\s*$", line)
        if m:
            cmds.append(m.group(1))
    return sorted(set(cmds))


def parse_cli_computers(text: str) -> list:
    out = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        parts = s.split()
        if parts[0].lower() == "name" and parts[-1].lower() in ("status", "offline"):
            continue  # header
        name = parts[0]
        status = parts[-1] if len(parts) > 1 else ""
        offline = "offline" in status.lower() or "offline" in s.lower()
        out.append({"name": name, "status": status, "offline": offline,
                    "class": "?", "labels": []})
    return out


def parse_cli_views(text: str) -> list:
    out = []
    for line in text.splitlines():
        s = line.strip()
        if s:
            out.append({"name": s, "class": "?"})
    return out


def parse_cli_plugins(text: str) -> list:
    out = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        parts = s.split()
        short = parts[0]
        version = None
        for tok in reversed(parts[1:]):
            if re.match(r"^\d+(\.\d+)+", tok) or re.match(r"^v?\d", tok):
                version = tok
                break
        disabled = "(disabled)" in s.lower() or "disabled" in [p.lower() for p in parts]
        out.append({"shortName": short, "version": version,
                    "enabled": (not disabled), "active": None, "hasUpdate": None})
    return out


def parse_credentials_xml(xml_text: str) -> list:
    """Extract credential metadata from list-credentials-as-xml output.

    Any element carrying a child <id> is treated as a credential; we keep id,
    description and the element's local type name and DROP every other field so
    no secret material is surfaced.
    """
    out = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return out

    def localname(tag: str) -> str:
        return tag.rsplit("}", 1)[-1].rsplit(".", 1)[-1]

    for el in root.iter():
        id_el = el.find("id")
        if id_el is not None and (id_el.text or "").strip():
            desc_el = el.find("description")
            out.append({
                "id": (id_el.text or "").strip(),
                "type": localname(el.tag),
                "description": (desc_el.text or "").strip() if desc_el is not None else None,
            })
    return out


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def is_container(_class: str | None) -> bool:
    return bool(_class) and any(_class.endswith(h) or h in _class for h in CONTAINER_HINTS)


def short_class(_class: str | None) -> str:
    return _class.rsplit(".", 1)[-1] if _class else "?"


def collect_folders(items: list) -> list:
    out = []
    for it in items:
        if it.get("container"):
            out.append(it)
            out.extend(collect_folders(it.get("children", []) or []))
    return out


# ---------------------------------------------------------------------------
# HTTP mapping
# ---------------------------------------------------------------------------


def http_map_items(jk: HttpTransport, api_base_url: str, depth: int, max_depth: int,
                   seen: set | None = None) -> list:
    seen = seen if seen is not None else set()
    data = jk.get_json(api_base_url, tree="jobs[name,url,color,_class,buildable,disabled]")
    items = []
    for j in data.get("jobs", []) or []:
        cls = j.get("_class")
        node = {"name": j.get("name"), "url": j.get("url"), "class": short_class(cls),
                "_class": cls, "color": j.get("color"), "buildable": j.get("buildable"),
                "disabled": j.get("disabled"), "container": is_container(cls)}
        if node["container"] and (max_depth < 0 or depth < max_depth):
            child = j.get("url")
            if child in seen:                       # guard against pathological cycles
                node["children"], node["error"] = [], "cycle detected, not recursed"
            else:
                seen.add(child)
                try:
                    node["children"] = http_map_items(jk, child, depth + 1, max_depth, seen)
                except JenkinsError as e:
                    node["children"], node["error"] = [], str(e)
        items.append(node)
    return items


def http_discover_domains(jk: HttpTransport, store_base: str) -> list:
    try:
        data = jk.get_json(store_base, tree="domains[urlName]")
    except JenkinsError:
        return ["_"]
    dom = data.get("domains")
    names = []
    if isinstance(dom, dict):
        for key, val in dom.items():
            names.append((val or {}).get("urlName") or key)
    elif isinstance(dom, list):
        for val in dom:
            if isinstance(val, dict) and val.get("urlName"):
                names.append(val["urlName"])
    return names or ["_"]


def http_map_credential_store(jk: HttpTransport, store_base: str) -> dict:
    result = {"domains": {}}
    for domain in http_discover_domains(jk, store_base):
        path = f"{store_base}/domain/{urllib.parse.quote(domain)}"
        try:
            data = jk.get_json(path, tree="credentials[id,typeName,description]")
        except JenkinsError as e:
            result["domains"][domain] = {"error": str(e)}
            continue
        result["domains"][domain] = {"credentials": [
            {"id": c.get("id"), "type": c.get("typeName"), "description": c.get("description")}
            for c in data.get("credentials", []) or []
        ]}
    return result


def run_http_map(jk: HttpTransport, sections: list, max_depth: int) -> dict:
    result = {"errors": {}}

    try:
        who = jk.get_json("whoAmI/api/json", tree="name,authenticated,anonymous,authorities")
        result["whoami"] = {"name": who.get("name"), "authenticated": who.get("authenticated"),
                            "anonymous": who.get("anonymous"), "authorities": who.get("authorities")}
    except JenkinsError as e:
        result["errors"]["whoami"] = str(e)

    if "jobs" in sections:
        try:
            result["jobs"] = http_map_items(jk, "api/json", 0, max_depth)
        except JenkinsError as e:
            result["errors"]["jobs"] = str(e)

    if "nodes" in sections:
        try:
            data = jk.get_json("computer/api/json",
                               tree="busyExecutors,totalExecutors,computer[displayName,offline,"
                                    "temporarilyOffline,idle,numExecutors,offlineCauseReason,"
                                    "assignedLabels[name],_class]")
            comps = []
            for c in data.get("computer", []) or []:
                comps.append({"name": c.get("displayName"), "class": short_class(c.get("_class")),
                              "offline": c.get("offline"), "temporarilyOffline": c.get("temporarilyOffline"),
                              "idle": c.get("idle"), "executors": c.get("numExecutors"),
                              "offlineCause": c.get("offlineCauseReason"),
                              "labels": [l.get("name") for l in c.get("assignedLabels", []) or []]})
            result["nodes"] = {"busyExecutors": data.get("busyExecutors"),
                               "totalExecutors": data.get("totalExecutors"), "computers": comps}
        except JenkinsError as e:
            result["errors"]["nodes"] = str(e)

    if "views" in sections:
        try:
            data = jk.get_json("api/json", tree="views[name,url,_class]")
            result["views"] = [{"name": v.get("name"), "url": v.get("url"),
                                "class": short_class(v.get("_class"))}
                               for v in data.get("views", []) or []]
        except JenkinsError as e:
            result["errors"]["views"] = str(e)

    if "queue" in sections:
        try:
            data = jk.get_json("queue/api/json",
                               tree="items[id,why,stuck,blocked,buildable,task[name]]")
            result["queue"] = [{"id": q.get("id"), "task": (q.get("task") or {}).get("name"),
                                "why": q.get("why"), "stuck": q.get("stuck"),
                                "blocked": q.get("blocked"), "buildable": q.get("buildable")}
                               for q in data.get("items", []) or []]
        except JenkinsError as e:
            result["errors"]["queue"] = str(e)

    if "plugins" in sections:
        try:
            data = jk.get_json("pluginManager/api/json",
                               tree="plugins[shortName,version,enabled,active,hasUpdate,bundled]")
            plugins = [{"shortName": p.get("shortName"), "version": p.get("version"),
                        "enabled": p.get("enabled"), "active": p.get("active"),
                        "hasUpdate": p.get("hasUpdate"), "bundled": p.get("bundled")}
                       for p in data.get("plugins", []) or []]
            plugins.sort(key=lambda p: (p.get("shortName") or ""))
            result["plugins"] = plugins
        except JenkinsError as e:
            result["errors"]["plugins"] = str(e)

    if "credentials" in sections:
        stores = {}
        try:
            stores["system"] = http_map_credential_store(jk, "credentials/store/system")
        except JenkinsError as e:
            stores["system"] = {"error": str(e)}
        for f in collect_folders(result.get("jobs", []) or []):
            base = f["url"].rstrip("/") + "/credentials/store/folder"
            try:
                store = http_map_credential_store(jk, base)
                if any(d.get("credentials") for d in store.get("domains", {}).values()):
                    stores[f["url"]] = store
            except JenkinsError:
                pass
        result["credentials"] = stores

    if "users" in sections:
        try:
            data = jk.get_json("asynchPeople/api/json", tree="users[user[id,fullName,absoluteUrl]]")
            users = [{"id": (u.get("user") or {}).get("id"),
                      "fullName": (u.get("user") or {}).get("fullName"),
                      "url": (u.get("user") or {}).get("absoluteUrl")}
                     for u in data.get("users", []) or []]
            result["users"] = users
            if not users:
                result["errors"]["users"] = "no users returned (realm may not expose a directory)"
        except JenkinsError as e:
            result["errors"]["users"] = str(e)

    return result


def http_detect_builtin_label(nodes: dict | None) -> str | None:
    """Autodiscover the built-in node's URL token from the live computer list."""
    if not nodes:
        return None
    for c in nodes.get("computers", []) or []:
        if str(c.get("class", "")).endswith("MasterComputer"):
            name = (c.get("name") or "").strip().lower()
            if name in ("master", ""):
                return "(master)"
            return "(built-in)"
    return None


# ---------------------------------------------------------------------------
# CLI mapping (coarser; best-effort text parsing)
# ---------------------------------------------------------------------------


def cli_map_items(cli: CliTransport, path: str, depth: int, max_depth: int) -> list:
    """Recurse the job tree via `list-jobs`. A name is a folder iff list-jobs on
    its path succeeds and returns children."""
    rc, out, err = cli.run(["list-jobs"] + ([path] if path else []))
    if rc != 0:
        return []
    items = []
    for line in out.splitlines():
        name = line.strip()
        if not name:
            continue
        child_path = f"{path}/{name}" if path else name
        node = {"name": name, "class": "?", "container": False}
        if max_depth < 0 or depth < max_depth:
            crc, cout, _ = cli.run(["list-jobs", child_path])
            has_children = crc == 0 and any(l.strip() for l in cout.splitlines())
            if has_children:
                node["class"] = "Folder"
                node["container"] = True
                node["children"] = cli_map_items(cli, child_path, depth + 1, max_depth)
        items.append(node)
    return items


def run_cli_map(cli: CliTransport, sections: list, max_depth: int) -> dict:
    result = {"errors": {}, "note": "CLI transport — output is coarser than HTTP "
                                     "(no colours, limited node/plugin detail)."}
    try:
        result["whoami"] = {"name": cli.run_ok(["who-am-i"]).strip()}
    except JenkinsError as e:
        result["errors"]["whoami"] = str(e)

    if "jobs" in sections:
        try:
            result["jobs"] = cli_map_items(cli, "", 0, max_depth)
        except JenkinsError as e:
            result["errors"]["jobs"] = str(e)

    if "nodes" in sections:
        try:
            result["nodes"] = {"computers": parse_cli_computers(cli.run_ok(["list-computers"]))}
        except JenkinsError as e:
            result["errors"]["nodes"] = str(e)

    if "views" in sections:
        try:
            result["views"] = parse_cli_views(cli.run_ok(["list-views"]))
        except JenkinsError as e:
            result["errors"]["views"] = str(e)

    if "plugins" in sections:
        try:
            result["plugins"] = parse_cli_plugins(cli.run_ok(["list-plugins"]))
        except JenkinsError as e:
            result["errors"]["plugins"] = str(e)

    if "credentials" in sections:
        try:
            xml = cli.run_ok(["list-credentials-as-xml", "system::system::jenkins"])
            result["credentials"] = {"system": {"domains": {"_": {
                "credentials": parse_credentials_xml(xml)}}}}
        except JenkinsError as e:
            result["errors"]["credentials"] = str(e)
            result["credentials"] = {}

    if "queue" in sections:
        result["errors"]["queue"] = "queue listing is not available over the CLI (REST only)"
    if "users" in sections:
        result["errors"]["users"] = "user enumeration is not available over the CLI"

    return result


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

COLOR_STATUS = {"blue": "ok", "red": "FAIL", "yellow": "unstable", "aborted": "aborted",
                "grey": "pending", "disabled": "disabled", "notbuilt": "not-built"}


def color_status(color: str | None) -> str:
    if not color:
        return ""
    building = color.endswith("_anime")
    base = color[:-6] if building else color
    return COLOR_STATUS.get(base, base) + (" (building)" if building else "")


def render_tree(items: list, indent: int, lines: list) -> tuple[int, int]:
    jobs = folders = 0
    pad = "  " * indent
    for it in items:
        if it.get("container"):
            folders += 1
            lines.append(f"{pad}📁 {it['name']}/  [{it['class']}]")
            cj, cf = render_tree(it.get("children", []) or [], indent + 1, lines)
            jobs += cj
            folders += cf
            if "error" in it:
                lines.append(f"{pad}  ! {it['error']}")
        else:
            jobs += 1
            status = color_status(it.get("color"))
            suffix = (f"  {status}" if status else "")
            if it.get("disabled"):
                suffix += "  [disabled]"
            lines.append(f"{pad}• {it['name']}  ({it['class']}){suffix}")
    return jobs, folders


def render_text(result: dict) -> str:
    L = []
    inst = result.get("instance", {})
    caps = inst.get("capabilities", {})

    L.append("=" * 72)
    L.append(f"Jenkins map — {result.get('source')}")
    L.append("=" * 72)
    L.append(f"version        : {inst.get('version') or 'unknown'}")
    L.append(f"transport      : {inst.get('transport')}")
    L.append(f"built-in node  : {caps.get('builtin_node_label')}"
             f"{'  (live-confirmed)' if inst.get('builtin_label_live') else ''}")
    if inst.get("mode") is not None:
        L.append(f"mode           : {inst.get('mode')}"
                 f"{'   (quieting down)' if inst.get('quietingDown') else ''}")
    who = result.get("whoami")
    if who:
        auth = "authenticated" if who.get("authenticated") else \
               ("anonymous" if who.get("anonymous") else "")
        L.append(f"connected as   : {who.get('name')}{('  (' + auth + ')') if auth else ''}")

    if caps:
        L.append("")
        L.append("capabilities (resolved from rules + live probe):")
        for k in ("builtin_node_label", "cli_websocket", "cli_remoting", "agent_jnlp",
                  "crumb_session_bound", "groovy_auth", "ssh_legacy_algos", "weekly"):
            if k in caps:
                L.append(f"  {k:<20}: {caps[k]}")
        if inst.get("matched_rules"):
            L.append(f"  matched rules       : {', '.join(inst['matched_rules'])}")

    if inst.get("version_notes"):
        L.append("")
        L.append("version notes (legacy behaviours — see jenkins-version-discrepancies.md):")
        for n in inst["version_notes"]:
            L.append(f"  - {n}")

    cli = result.get("cli_discovery")
    if cli:
        L.append("")
        L.append("── CLI discovery " + "─" * 55)
        L.append(f"transport tried : {cli.get('transport')}")
        L.append(f"cli version     : {cli.get('version')}")
        cmds = cli.get("commands") or []
        L.append(f"commands        : {len(cmds)} available")
        if cli.get("list_commands") and cmds:
            for i in range(0, len(cmds), 4):
                L.append("  " + "  ".join(f"{c:<20}" for c in cmds[i:i + 4]).rstrip())

    if result.get("note"):
        L.append("")
        L.append(f"note: {result['note']}")

    if "jobs" in result:
        L.append("")
        L.append("── Items / Jobs " + "─" * 56)
        tl = []
        jobs, folders = render_tree(result["jobs"], 0, tl)
        L.append(f"({folders} folders, {jobs} jobs)")
        L.extend(tl or ["  (none)"])

    if "nodes" in result:
        n = result["nodes"]
        L.append("")
        L.append("── Nodes / Computers " + "─" * 51)
        if "busyExecutors" in n:
            L.append(f"executors: {n.get('busyExecutors')} busy / {n.get('totalExecutors')} total")
        for c in n.get("computers", []) or []:
            if "offline" in c and "idle" in c:
                state = "offline" if c.get("offline") else ("idle" if c.get("idle") else "busy")
                if c.get("temporarilyOffline"):
                    state = "temp-offline"
            else:
                state = c.get("status") or ("offline" if c.get("offline") else "?")
            labels = (" {" + ", ".join(c["labels"]) + "}") if c.get("labels") else ""
            exec_s = f"{c.get('executors')} exec  " if c.get("executors") is not None else ""
            L.append(f"  • {c['name']}  [{c.get('class')}]  {state}  {exec_s}{labels}".rstrip())
            if c.get("offline") and c.get("offlineCause"):
                L.append(f"      cause: {c['offlineCause']}")

    if "views" in result:
        L.append("")
        L.append("── Views " + "─" * 63)
        for v in result["views"] or []:
            L.append(f"  • {v['name']}  ({v.get('class')})")

    if "queue" in result:
        L.append("")
        L.append("── Queue " + "─" * 63)
        if not result["queue"]:
            L.append("  (empty)")
        for item in result["queue"]:
            marks = [m for m, on in (("stuck", item.get("stuck")),
                                     ("blocked", item.get("blocked"))) if on]
            tag = f"  [{', '.join(marks)}]" if marks else ""
            L.append(f"  • {item.get('task')}{tag}")
            if item.get("why"):
                L.append(f"      why: {item['why']}")

    if "credentials" in result:
        L.append("")
        L.append("── Credentials (metadata only — no secret values) " + "─" * 22)
        for store_name, store in result["credentials"].items():
            if "error" in store:
                L.append(f"  {store_name}: {store['error']}")
                continue
            label = "system (global)" if store_name == "system" else store_name
            L.append(f"  store: {label}")
            for domain, dd in store.get("domains", {}).items():
                if "error" in dd:
                    L.append(f"    domain '{domain}': {dd['error']}")
                    continue
                creds = dd.get("credentials", [])
                L.append(f"    domain '{domain}': {len(creds)} credential(s)")
                for c in creds:
                    desc = f" — {c['description']}" if c.get("description") else ""
                    L.append(f"      - {c.get('id')}  [{c.get('type')}]{desc}")

    if "plugins" in result:
        plugins = result["plugins"] or []
        updates = [p for p in plugins if p.get("hasUpdate")]
        disabled = [p for p in plugins if p.get("enabled") is False]
        L.append("")
        L.append("── Plugins " + "─" * 61)
        L.append(f"{len(plugins)} installed, {len(updates)} with updates, {len(disabled)} disabled")
        for p in plugins:
            flags = [f for f, on in (("update", p.get("hasUpdate")),
                                     ("disabled", p.get("enabled") is False),
                                     ("inactive", p.get("active") is False)) if on]
            tag = f"  [{', '.join(flags)}]" if flags else ""
            L.append(f"  • {p.get('shortName')} {p.get('version')}{tag}")

    if "users" in result:
        L.append("")
        L.append("── Users " + "─" * 63)
        for u in result["users"] or []:
            L.append(f"  • {u.get('id')}  ({u.get('fullName')})")
        if not result["users"]:
            L.append("  (none returned)")

    if result.get("errors"):
        L.append("")
        L.append("── Warnings " + "─" * 60)
        for section, msg in result["errors"].items():
            L.append(f"  ! {section}: {msg}")

    return "\n".join(L)


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------


def resolve_auth(args, dotenv: dict | None = None) -> tuple[str | None, str | None]:
    dotenv = dotenv or {}
    if args.auth_file:
        with open(args.auth_file, "r", encoding="utf-8") as fh:
            content = fh.read().strip()
        if ":" not in content:
            raise JenkinsError("--auth-file must contain 'user:token'")
        user, token = content.split(":", 1)
        return user, token
    user = args.user or os.environ.get("JENKINS_USER") or dotenv.get("JENKINS_USER")
    token = (args.token or os.environ.get("JENKINS_TOKEN") or os.environ.get("JENKINS_PASSWORD")
             or dotenv.get("JENKINS_TOKEN") or dotenv.get("JENKINS_PASSWORD"))
    return user, token


def choose_transport(args, user, token) -> str:
    if args.transport != "auto":
        return args.transport
    if args.ssh:
        return "cli"
    if args.url and user and token:
        return "http"
    return "cli" if (args.ssh or args.cli_jar) else "http"


def build(args, profile: VersionProfile, sections: list,
          dotenv: dict | None = None, recorder: "Recorder | None" = None) -> dict:
    user, token = resolve_auth(args, dotenv)
    transport = choose_transport(args, user, token)
    result: dict = {"source": args.url or (args.ssh_host or ""), "errors": {}}
    cli = None

    try:
        if transport == "http":
            if not args.url:
                raise JenkinsError("no Jenkins URL (pass --url or set JENKINS_URL)")
            if not (user and token):
                print("warning: no credentials — mapping only what anonymous can see",
                      file=sys.stderr)
                user = token = None
            jk = HttpTransport(args.url, user, token, timeout=args.timeout, insecure=args.insecure)
            jk.recorder = recorder
            version = jk.detect_version()
            prof = profile.resolve(version)
            caps = prof["capabilities"]

            if args.discover:
                mapped = {"errors": {}}
            else:
                mapped = run_http_map(jk, sections, args.depth)
            result.update(mapped)

            live_label = http_detect_builtin_label(result.get("nodes"))
            if live_label:
                caps = dict(caps)
                caps["builtin_node_label"] = live_label

            # try to enrich instance metadata
            mode = quiet = descr = None
            try:
                info = jk.get_json("api/json", tree="mode,quietingDown,numExecutors,description")
                mode, quiet, descr = info.get("mode"), info.get("quietingDown"), info.get("description")
            except JenkinsError:
                pass
            result["instance"] = {"version": version, "transport": "http",
                                  "capabilities": caps, "version_notes": prof["notes"],
                                  "matched_rules": prof["matched_rules"],
                                  "builtin_label_live": bool(live_label),
                                  "mode": mode, "quietingDown": quiet, "description": descr}

        else:  # cli / ssh
            caps0 = profile.resolve(None)["capabilities"]  # provisional (need version first)
            cli = CliTransport(args.url or "", user, token, caps0, jar=args.cli_jar,
                               java=args.java, ssh=args.ssh, ssh_host=args.ssh_host,
                               ssh_port=args.ssh_port, insecure=args.insecure,
                               timeout=args.timeout,
                               extra_flags=(args.cli_flags.split() if args.cli_flags else None))
            cli.recorder = recorder
            version = cli.detect_version()
            prof = profile.resolve(version)
            cli.caps = prof["capabilities"]  # refine transport flags now version is known

            cli_disc = {"transport": cli.transport_desc, "version": version,
                        "commands": cli.help_commands(), "list_commands": args.discover}
            result["cli_discovery"] = cli_disc

            if args.discover:
                mapped = {"errors": {}}
            else:
                mapped = run_cli_map(cli, sections, args.depth)
            result.update(mapped)
            result["instance"] = {"version": version, "transport": cli.transport_desc.split()[0],
                                  "capabilities": prof["capabilities"], "version_notes": prof["notes"],
                                  "matched_rules": prof["matched_rules"], "builtin_label_live": False,
                                  "mode": None, "quietingDown": None, "description": None}
    finally:
        if cli:
            cli.close()

    return result


def main(argv: list) -> int:
    p = argparse.ArgumentParser(
        prog="jenkins-map",
        description="Map the entity model of a Jenkins controller (read-only, HTTP or CLI).",
        formatter_class=argparse.RawDescriptionHelpFormatter)

    conn = p.add_argument_group("connection")
    conn.add_argument("--url", default=os.environ.get("JENKINS_URL"),
                      help="Jenkins base URL (env JENKINS_URL)")
    conn.add_argument("--user", help="username (env JENKINS_USER)")
    conn.add_argument("--token", help="API token or password (env JENKINS_TOKEN/JENKINS_PASSWORD)")
    conn.add_argument("--auth-file", help="file containing 'user:token'")
    conn.add_argument("--insecure", action="store_true", help="skip TLS certificate verification")
    conn.add_argument("--timeout", type=float, default=30.0, help="per-request timeout (s)")
    conn.add_argument("--env", help="path to a .env file (default: ./.env or one next to this script)")

    tr = p.add_argument_group("transport")
    tr.add_argument("--transport", choices=["http", "cli", "auto"], default="http",
                    help="how to talk to Jenkins (default: http)")
    tr.add_argument("--cli-jar", help="path to jenkins-cli.jar (auto-fetched from --url if omitted)")
    tr.add_argument("--java", default="java", help="java executable for the CLI jar")
    tr.add_argument("--cli-flags", help="extra flags passed through to jenkins-cli.jar")
    tr.add_argument("--ssh", action="store_true", help="use the SSH CLI transport instead of the jar")
    tr.add_argument("--ssh-host", help="SSH host (defaults to the --url host)")
    tr.add_argument("--ssh-port", type=int, help="SSH port (e.g. 53801)")

    scope = p.add_argument_group("scope (default: full structural map)")
    scope.add_argument("--all", action="store_true", help="every section, including user enumeration")
    for s in ALL_SECTIONS:
        scope.add_argument(f"--{s}", action="store_true", help=f"map {s}")

    out = p.add_argument_group("output")
    out.add_argument("--rules", help=f"version-rules JSON (default: {DEFAULT_RULES_FILENAME} "
                                     f"next to this script)")
    out.add_argument("--discover", action="store_true",
                     help="only resolve version/capabilities (and CLI command list); skip mapping")
    out.add_argument("--depth", type=int, default=-1, help="max folder recursion depth (-1 = unlimited)")
    out.add_argument("--json", action="store_true", help="emit JSON instead of the human tree")
    out.add_argument("-o", "--output", help="write to FILE instead of stdout")
    out.add_argument("--output-dir", help="base dir for saved per-host output "
                                          "(env JENKINS_OUTPUT_DIR); writes <dir>/hosts/<host>/")
    out.add_argument("--no-raw", action="store_true",
                     help="when saving to --output-dir, skip raw request/response capture")

    args = p.parse_args(argv)

    # Resolve config: CLI flag > real env var > .env file.
    dotenv = load_dotenv(_env_path(args.env))
    if not args.url:
        args.url = dotenv.get("JENKINS_URL")
    output_dir = (args.output_dir or os.environ.get("JENKINS_OUTPUT_DIR")
                  or dotenv.get("JENKINS_OUTPUT_DIR"))
    if not args.insecure and str(dotenv.get("JENKINS_INSECURE", "")).lower() in ("1", "true", "yes", "on"):
        args.insecure = True

    chosen = [s for s in ALL_SECTIONS if getattr(args, s)]
    if args.all:
        sections = list(ALL_SECTIONS)
    elif chosen:
        sections = chosen
    else:
        sections = list(DEFAULT_SECTIONS)
    if "credentials" in sections and "jobs" not in sections:
        sections = ["jobs"] + sections

    recorder = None
    if output_dir:
        host = slug_host(args.url or args.ssh_host or "unknown-host")
        recorder = Recorder(os.path.join(output_dir, "hosts", host), capture_raw=not args.no_raw)

    try:
        profile = VersionProfile.load(args.rules)
        result = build(args, profile, sections, dotenv=dotenv, recorder=recorder)
    except JenkinsError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130

    human = render_text(result)
    json_text = json.dumps(result, indent=2)
    text = json_text if args.json else human
    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
        print(f"wrote {args.output}", file=sys.stderr)
    else:
        print(text)

    if recorder:
        recorder.finalize(result, json_text, human)
        kind = "parsed only" if args.no_raw else f"{recorder.seq} raw calls"
        print(f"saved map + {kind} to {recorder.dir}/", file=sys.stderr)

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
