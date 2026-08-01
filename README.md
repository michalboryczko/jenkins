# jenkins-scanner

A small toolkit for understanding and **mapping** a Jenkins controller: a set of
reference documents describing Jenkins' domain model and HTTP/CLI surface, plus a
read-only CLI tool that walks a live instance and prints its structure.

Everything here is **read-only** and oriented at inventory / audit / recon of
controllers you are authorised to inspect. The tool never triggers builds, never
mutates configuration, and never surfaces secret values — credential mapping is
metadata-only by construction.

---

## Contents

| File | What it is |
|---|---|
| [`jenkins-map.py`](jenkins-map.py) | The tool. Maps a controller over HTTP or the Jenkins CLI. Stdlib-only Python 3. |
| [`jenkins-version-rules.json`](jenkins-version-rules.json) | Data-driven version-difference rules the tool loads. **Edit this to teach it a new version — no code change.** |
| [`jenkins-entity-model.md`](jenkins-entity-model.md) | The conceptual model: the two axes (Item/Job/Run and Node/Computer/Executor), the queue, credentials, plugins, pipeline, on-disk layout. |
| [`jenkins-entities-list.md`](jenkins-entities-list.md) | Flat name-index of ~230 Jenkins Java types, grouped by area. Companion to the model. |
| [`jenkins-api-cli-reference.md`](jenkins-api-cli-reference.md) | How each entity is reached over the HTTP API and the CLI, with a REST-vs-CLI capability matrix. |
| [`jenkins-version-discrepancies.md`](jenkins-version-discrepancies.md) | What differs on Jenkins 2.143 → 2.249.x versus a modern controller. The source material behind the rules file. |

How they fit together: read the **entity model** for the concepts, the **API/CLI
reference** for the endpoints, and the **discrepancies** doc for legacy caveats.
`jenkins-map.py` operationalises all three — it walks the object tree from the
model, using the endpoints from the reference, adapting to the versions from the
discrepancies via `jenkins-version-rules.json`.

---

## Quick start

No dependencies — Python 3.9+ standard library only. A virtualenv is optional
(there is nothing to install); [`requirements.txt`](requirements.txt) is provided
for a consistent workflow:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt          # installs nothing — expected
```

```bash
export JENKINS_URL=https://jenkins.example.com
export JENKINS_USER=michal
export JENKINS_TOKEN=11abc...            # an API token, not your password

./jenkins-map.py                          # full structural map over HTTP
```

Create the token under `/me/configure` on your instance. Authenticating with a
token (rather than a password) avoids CSRF-crumb handling on every version.

---

## Configuration (`.env`)

Instead of env vars or flags, drop a `.env` file in the project (copy
[`.env.example`](.env.example)). It is loaded automatically; precedence for every
value is **CLI flag > real environment variable > `.env`**.

```ini
JENKINS_URL=https://jenkins.example.com
JENKINS_USER=michal
JENKINS_TOKEN=11abc...
JENKINS_OUTPUT_DIR=./output
```

`.env` is gitignored — never commit real tokens. Point at an alternate file with
`--env path/to/file`.

---

## Saved output (per host, with raw calls)

Set a base directory (`JENKINS_OUTPUT_DIR` or `--output-dir DIR`) and every run is
persisted under `DIR/hosts/<host>/`:

```
<output-dir>/hosts/jenkins.example.com/
├── map.json          parsed map (structured)
├── map.txt           parsed map (human-readable, same as stdout)
├── manifest.json     run metadata: version, transport, counts, capabilities
├── calls.jsonl       one line per call — seq, method, url, status, bytes, file
└── raw/
    ├── 0001_GET_api-json.txt           full request + response, headers + body
    ├── 0002_GET_whoAmI-api-json.txt
    └── ...                             (CLI runs record argv + rc + stdout/stderr)
```

Both parsed artifacts **and** the raw request/response of every call are stored,
so a map is fully auditable and reproducible. The `Authorization` header is
redacted in the raw transcripts; the output tree is gitignored and meant to stay
local. Re-running refreshes `raw/` from scratch. Use `--no-raw` to keep only the
parsed artifacts.

```bash
./jenkins-map.py --output-dir ./output          # or set JENKINS_OUTPUT_DIR in .env
./jenkins-map.py --output-dir ./output --no-raw # parsed map only, no raw capture
```

---

## What it maps

The default run maps the full structure:

- **Items / Jobs** — the folder tree, recursed to any depth, with build status
- **Nodes / Computers** — online/offline state, executors, labels, offline cause
- **Queue** — waiting/blocked items and the `why` reason
- **Views**
- **Credentials** — store → domain → credential **id / type / description only**
- **Plugins** — versions, update-available, enabled/disabled

Add `--users` (best-effort enumeration) or `--all` to include everything. Name
any subset of sections to narrow the run:

```bash
./jenkins-map.py --jobs --nodes           # only these two
./jenkins-map.py --all --json -o map.json # everything, machine-readable
```

---

## Transports

`--transport {http,cli,auto}` (default `http`):

| Transport | How | Notes |
|---|---|---|
| `http` | Stapler `/api/json` REST API | Default. Rich, nested output. Recommended. |
| `cli`  | `jenkins-cli.jar` (HTTP or WebSocket) | Auto-fetches the jar from `<url>/jnlpJars/jenkins-cli.jar` unless `--cli-jar` is given. Coarser output. |
| `cli --ssh` | the `ssh` client | For estates where only the SSH CLI port is reachable. Needs `--ssh-port` and a key on the account. |
| `auto` | HTTP if URL+token present, else CLI | |

```bash
# CLI over the jar (jar fetched and cached automatically)
./jenkins-map.py --transport cli

# CLI over SSH
./jenkins-map.py --transport cli --ssh --ssh-port 53801
```

The CLI transport picks its own flags from the resolved version profile: it only
adds `-webSocket` where the version supports it (≥ 2.222) and applies the
`ssh-rsa` legacy-algorithm workaround automatically on old controllers. CLI
output is intentionally best-effort (parsed from text) and lacks the queue,
per-node detail and build colours that the HTTP path provides — prefer HTTP
unless only the CLI is reachable.

---

## Version awareness

The tool detects the running version (the `X-Jenkins` header over HTTP, the
`version` command over CLI), then resolves a **capability profile** from
[`jenkins-version-rules.json`](jenkins-version-rules.json) and reports it:

```
capabilities (resolved from rules + live probe):
  builtin_node_label  : (master)
  cli_websocket       : False
  agent_jnlp          : slave-agent.jnlp
  crumb_session_bound : True
  groovy_auth         : acegi (ACL.SYSTEM, lookupCredentials)
  ssh_legacy_algos    : True
  matched rules       : builtin-master-naming, cli-no-websocket, ...
```

It also **live-probes** where it can — e.g. the real built-in-node URL token is
read from the computer list, so even an unknown or future version resolves
`(master)` vs `(built-in)` correctly.

Use `--discover` to print just the version/capability profile (and, for the CLI
transport, the instance's `help` command list) without doing a full map:

```bash
./jenkins-map.py --discover
```

### Adding a new version (no code change)

Edit `jenkins-version-rules.json`. Each rule has a `when` predicate matched
against the detected version; matching rules contribute `note` lines and merge
their `set` block into the capability profile (later rules win).

```json
{
  "id": "my-new-rule",
  "when": { "ge": "2.500", "lt": "2.520" },
  "set": { "some_capability": "value" },
  "note": "human-readable explanation shown in the report"
}
```

Predicate operators: `lt` `le` `gt` `ge` `eq` (a version string), `in` (a list),
`always` (bool), `unknown` (bool — matches only when the version can't be read).
Multiple operators in one `when` are AND-ed. Point the tool at an alternate file
with `--rules path/to/rules.json`.

---

## All options

```
connection:
  --url URL            Jenkins base URL (env JENKINS_URL)
  --user USER          username (env JENKINS_USER)
  --token TOKEN        API token or password (env JENKINS_TOKEN/JENKINS_PASSWORD)
  --auth-file FILE     file containing 'user:token'
  --insecure           skip TLS certificate verification
  --timeout SECS       per-request timeout (default 30)
  --env FILE           path to a .env file (default: ./.env or next to the script)

transport:
  --transport {http,cli,auto}   default: http
  --cli-jar PATH       jenkins-cli.jar (auto-fetched from --url if omitted)
  --java PATH          java executable for the CLI jar
  --cli-flags "..."    extra flags passed through to jenkins-cli.jar
  --ssh                use the SSH CLI transport instead of the jar
  --ssh-host HOST      SSH host (defaults to the --url host)
  --ssh-port PORT      SSH port (e.g. 53801)

scope (default: full structural map):
  --all                every section, including user enumeration
  --jobs --nodes --views --queue --credentials --plugins --users

output:
  --rules FILE         version-rules JSON (default: jenkins-version-rules.json)
  --discover           only resolve version/capabilities; skip mapping
  --depth N            max folder recursion depth (-1 = unlimited)
  --json               emit JSON instead of the human tree
  -o, --output FILE    write to FILE instead of stdout
  --output-dir DIR     save per-host output to DIR/hosts/<host>/ (env JENKINS_OUTPUT_DIR)
  --no-raw             when saving, skip raw request/response capture
```

---

## Notes & scope

- **Read-only.** Every request is a GET (HTTP) or a read command (CLI), so no
  CSRF crumb is needed and nothing is mutated.
- **No secrets.** Credential mapping requests only `id`, `type` and
  `description`; the CLI credential parser explicitly drops every other field.
  The API never returns plaintext secrets in any case.
- **Partial permissions degrade gracefully.** Each section is independent; a
  `403` on one (e.g. credentials) is reported as a warning and the rest of the
  map still completes.
- **Authorisation.** Use this only against controllers you are authorised to
  inspect.
