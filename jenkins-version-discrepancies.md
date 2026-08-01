# Version Discrepancies — Jenkins 2.143 → 2.249.x

Companion to `jenkins-entity-model.md` and `jenkins-api-cli-reference.md`, which
describe a modern controller (roughly 2.4xx / 2.5xx era). This file lists what
differs on the six versions in scope.

**Confidence convention** used below:

- **[C]** — confident, safe to rely on
- **[V]** — behaviour changed somewhere in this window and the exact release is
  worth confirming against the changelog or `help` output on your instance

All six versions are long past end of life. Between the oldest here (2018) and
today there are well over a hundred published Jenkins security advisories, a
substantial number of them affecting core in this range. Treat everything below
as "how to operate a legacy estate", not "how to run Jenkins".

---

## 1. Version overview

| Version | Type | Released ≈ | Java | Notes |
|---|---|---|---|---|
| 2.143 | **Weekly** | Sep 2018 | 8 only | Not an LTS — no backported fixes at all |
| 2.164.3 | LTS | May 2019 | 8, 11 | First LTS line with Java 11 support |
| 2.176.2 | LTS | Jul 2019 | 8, 11 | CSRF crumbs become session-bound |
| 2.190.3 | LTS | Dec 2019 | 8, 11 | |
| 2.222.1 | LTS | Mar 2020 | 8, 11 | WebSocket transport lands; remoting CLI gone |
| 2.249.x | LTS | Aug–Nov 2020 | 8, 11 | 2.249.1 / 2.249.3 |

2.143 being a weekly is the single most important line in this table. If it is in
production, it received no security backports after the following weekly, and
several LTS lines shipped between it and 2.164.

---

## 2. Terminology and naming

Everything in the main documents that says "built-in node" says **"master"** on
all six versions. **[C]**

| Modern | These versions |
|---|---|
| `(built-in)` in URLs | `(master)` — URL-encode as `%28master%29` |
| "Built-in node" in UI | "master" |
| `/computer/(built-in)/api/json` | `/computer/(master)/api/json` |
| `jenkins-agent.jnlp` | `slave-agent.jnlp` **[V]** |
| "Agent" in some UI strings | "Slave" in several places |

The rename to "built-in node" happened around 2.307/2.319 (late 2021), well
after this window. **[C]**

Java class names did **not** change: `hudson.slaves.DumbSlave`,
`hudson.slaves.SlaveComputer`, `Jenkins.MasterComputer` are still correct today,
so `type=hudson.slaves.DumbSlave` in `doCreateItem` works identically across all
versions. **[C]**

---

## 3. CLI — the biggest practical differences

### Transport availability

| Transport | 2.143 | 2.164.3 | 2.176.2 | 2.190.3 | 2.222.1 | 2.249.x |
|---|---|---|---|---|---|---|
| HTTP (`-http`, default) | yes | yes | yes | yes | yes | yes |
| SSH (`-ssh` / `ssh` client) | yes | yes | yes | yes | yes | yes |
| WebSocket (`-webSocket`) | **no** | **no** | **no** | **no** | yes | yes |
| Remoting (`-remoting`) | yes | disabled by default | disabled | disabled | **removed** | **removed** |

The `-webSocket` flag used in `jenkins-api-cli-reference.md` **does not exist**
before 2.222. On 2.143–2.190.3 drop it and use the default HTTP transport: **[C]**

```bash
java -jar jenkins-cli.jar -s https://jenkins.example.com/ -auth "$U:$T" list-jobs
```

The remoting-based CLI was disabled by default from 2.165 and removed in
2.222. **[V]** On 2.143 it is still enabled, which is itself a well-known attack
surface — disable it if the instance is reachable.

### SSH transport gotcha on modern clients

Jenkins in this era ships an SSHD that only offers `ssh-rsa` (RSA/SHA-1) host and
public key algorithms. OpenSSH 8.8+ (most 2022+ distros) disables that by
default, so `ssh -l user -p 53801 jenkins ...` fails with "no mutual signature
algorithm" or silently rejects the key. Workaround: **[C]**

```bash
ssh -o PubkeyAcceptedAlgorithms=+ssh-rsa \
    -o HostKeyAlgorithms=+ssh-rsa \
    -l michal -p 53801 jenkins.example.com who-am-i
```

Same applies to `~/.ssh/config` entries for these hosts. Easiest alternative is
to skip SSH entirely and use the HTTP transport with an API token.

### Command availability

Core commands (`list-jobs`, `get-job`, `create-job`, `build`, `console`,
`get-node`, `create-node`, `connect-node`, `offline-node`, `groovy`,
`safe-restart`, `reload-configuration`, `who-am-i`) are present across all
six. **[C]**

Worth checking with `help` on the specific instance rather than assuming: **[V]**

- `stop-builds`
- `quiet-down` with `-block` / `-timeout` options
- `replay-pipeline`
- `restart-from-stage` (plugin-provided, later addition)

Credentials CLI commands (`list-credentials`, `list-credentials-as-xml`,
`create-credentials-by-xml`, `import-credentials-as-xml`) come from the
`credentials` plugin, not core, so availability depends on the plugin version
pinned on that controller, not on the core version. **[C]** The
`system::system::jenkins` store addressing is stable across this whole
range. **[C]**

---

## 4. HTTP API differences

### CSRF crumbs became session-bound in 2.176.2

This is the discrepancy most likely to break a working script. **[V — confirm
against your instance, the fix was SECURITY-626]**

- **2.143, 2.164.3** — a crumb fetched from `/crumbIssuer/api/xml` can be reused
  in a separate request with no cookie. Scripts that fetch a crumb and then POST
  work fine.
- **2.176.2 and later** — the crumb is tied to the HTTP session. The cookie from
  the crumb request must be sent with the subsequent POST:

```bash
COOKIE=$(mktemp)
CRUMB=$(curl -s -u "$U:$P" --cookie-jar "$COOKIE" \
  'https://jenkins/crumbIssuer/api/xml?xpath=concat(//crumbRequestField,":",//crumb)')
curl -u "$U:$P" --cookie "$COOKIE" -H "$CRUMB" -X POST https://jenkins/job/foo/build
```

None of this applies if you authenticate with an **API token**, which has been
exempt from the crumb requirement since 2.96 — before this whole window. **[C]**
Use API tokens and the problem disappears on every version here.

### Build triggering via GET

On these versions, `GET /job/<name>/build?token=<authToken>` still works with the
per-job authentication token. **[V]** Modern Jenkins tightened this. If you have
webhooks or cron jobs relying on GET triggers, they will work on the legacy
instances and are a migration blocker later.

### Endpoints that do not exist yet

| Endpoint | Status in this window |
|---|---|
| `/manage/computer/...` | Not present — node management is only at `/computer/` **[C]** |
| `/manage/cloud/` (separate Clouds page) | Not present or partial; clouds live in `/configure` **[V]** |
| `/whoAmI/api/json` | Present **[C]** |
| `/crumbIssuer/api/json` | Present **[C]** |
| `/user/<id>/descriptorByName/jenkins.security.ApiTokenProperty/generateNewToken` | Present from 2.129, so all six **[C]** |

Since the main reference uses `/computer/` (not `/manage/computer/`), it is
correct as written for all six versions.

### API token model

Jenkins 2.129 replaced the single recoverable API token with multiple named,
hashed, non-recoverable tokens. That predates 2.143, so all six versions behave
the same: **[C]**

- Tokens cannot be read back after creation
- `/me/api/json` does **not** expose the token value
- Legacy pre-2.129 tokens may still exist on upgraded instances and continue to
  work until explicitly revoked

---

## 5. Credentials differences

### API method names

The main document uses `CredentialsProvider.lookupCredentialsInItem(...)`. That
overload is recent (credentials plugin ~2023). On every version here you must use
the older, now-deprecated form: **[C]**

```groovy
CredentialsProvider.lookupCredentials(
    StandardUsernameCredentials.class,
    item,                 // or Jenkins.get() for the root context
    ACL.SYSTEM,           // or the run's Authentication
    Collections.emptyList()
)
```

`ACL.SYSTEM` is correct here; the `ACL.SYSTEM2` / Spring Security 5 migration
(`org.springframework.security.core.Authentication` replacing
`org.acegisecurity.Authentication`) happened in Jenkins 2.266, i.e. **after**
2.249.x. **[C]** So all Groovy snippets on these versions use Acegi types.

This matters for script console work and for any custom plugin: code written
against a modern controller will not compile or run here.

### Behaviour that is unchanged

These all hold across the full range and match the main document: **[C]**

- Store hierarchy: root → folder → nested folder, nearest-first ordering
- Folder credentials shadowing root credentials with the same ID
- `CredentialsScope` values `SYSTEM` / `GLOBAL` / `USER`
- `hudson.util.Secret` encryption using `$JENKINS_HOME/secrets/`
- `credentials.xml` at the root, folder credentials inside the folder's `config.xml`
- REST store paths: `/credentials/store/system/domain/_/`, and the folder form
  `/job/<folder>/credentials/store/folder/domain/_/`
- `withCredentials` and `environment { X = credentials('id') }`

### Secret masking is weaker

Log masking in `credentials-binding` improved substantially after this window.
On these versions expect: **[C]**

- Multi-line secrets (private keys) masked unreliably
- No masking of values that the build transforms before printing
- Weaker coverage in Pipeline `sh` output under some durable task versions

Do not rely on masking as a control on these instances.

---

## 6. Configuration as Code (JCasC)

| Version | JCasC viability |
|---|---|
| 2.143 | Plugin exists but 1.0 landed around this time; coverage thin **[V]** |
| 2.164.3 | Workable; plugin requires ≥2.138.4 / 2.164 depending on version **[V]** |
| 2.176.2 – 2.249.x | Reasonable; still far less plugin coverage than today **[C]** |

The recommendation in the main document to "prefer JCasC over API and CLI" holds
much more weakly here. On 2.143 in particular, expect to fall back to
`/scriptText` for global configuration.

---

## 7. Plugin version ceiling

This is the constraint that bites hardest in practice. Modern plugin versions
declare high core requirements, so a controller in this range is pinned to old
plugin releases: **[C]**

- Anything requiring core ≥ 2.361, ≥ 2.387, ≥ 2.426 etc. is unavailable
- The `credentials`, `workflow-*`, `git`, `configuration-as-code` and
  `kubernetes` plugins all have hard floors well above 2.249
- Update Center for old cores serves a filtered plugin list, so "no update
  available" often means "no *compatible* update available", not "you are current"

Consequence: security fixes in plugins are frequently unreachable without a core
upgrade. When auditing a legacy controller, check plugin versions against the
advisories, not against what the Update Center offers.

Also relevant: JEP-200 (the XStream deserialisation allowlist) landed in 2.102,
before this window, so all six enforce it. **[C]** Very old plugin JARs carried
over from 1.x may fail to load their persisted data.

---

## 8. Pipeline

Unchanged across the window and matching the main document: **[C]**

- `WorkflowJob` is a flyweight task; `node { }` enqueues a heavyweight
  `PlaceholderTask`
- `FlowExecution` / `FlowNode` graph persisted separately from the `Run`
- `/wfapi/describe` from `pipeline-stage-view`
- `/blue/rest/...` from Blue Ocean
- `declarative-linter` CLI and `POST /pipeline-model-converter/validate`

Differences: **[V]**

- Blue Ocean version is pinned by core; 1.24+ required 2.222.4+, so on 2.143 and
  2.164.3 you are on a noticeably older Blue Ocean
- Durable task / `sh` step reliability under agent disconnects improved through
  this window; 2.222+ with WebSocket agents is meaningfully more robust than
  2.143 with JNLP over TCP

---

## 9. Quick migration checklist

If you are adapting the main reference to one of these controllers:

1. Replace `(built-in)` with `(master)` in every `/computer/` URL
2. Drop `-webSocket` from CLI invocations below 2.222
3. Add `-o PubkeyAcceptedAlgorithms=+ssh-rsa` if using the SSH CLI transport
4. Authenticate with an API token, not a password, to sidestep crumb handling
5. If you must use crumbs on ≥2.176.2, carry the session cookie
6. Replace `lookupCredentialsInItem` with `lookupCredentials` in any Groovy
7. Use `org.acegisecurity.Authentication` and `ACL.SYSTEM`, not the Spring
   Security 5 equivalents, in anything below 2.266
8. Run `help` against the CLI on each instance and diff the command list rather
   than assuming parity between the six
