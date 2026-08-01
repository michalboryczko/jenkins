# Jenkins HTTP API and CLI Reference

What is reachable where, mapped onto the entity model.

---

## 1. How the HTTP API works

Jenkins has no separately designed REST API. Stapler maps the *object tree* onto
URLs: `jenkins.getItem("foo").getBuild("42")` becomes `/job/foo/42/`. Any object
in that tree exposing an `Api` sub-object gains `/api/` endpoints for free.

Three representations:

| Suffix | Notes |
|---|---|
| `/api/json` | Most common. Add `pretty=true` for readable output |
| `/api/xml` | Supports `xpath=` and `wrapper=` for extraction |
| `/api/python` | Python literal, occasionally handy |

Two control parameters:

- `depth=N` — how deep to expand nested objects. Expensive; avoid above 1.
- `tree=a[b,c]` — explicit field selection. **Always prefer this over `depth`.**

```
/api/json?tree=jobs[name,color,lastBuild[number,result,timestamp]]
/job/foo/api/json?tree=builds[number,result,duration]{0,20}
/api/xml?xpath=/hudson/job[name='foo']/color
```

The `{0,20}` range syntax works on list fields and is the only pagination
mechanism available.

Nested folders are addressed by repeating `/job/`:

```
/job/platform/job/api/job/build/api/json
```

### Authentication

Use an API token, never a password:

```bash
curl -u "michal:11abcdef..." https://jenkins.example.com/api/json
```

Tokens are created per user under `/me/configure` and stored in
`ApiTokenProperty`. Since Jenkins 2.96 a CSRF crumb is **not** required when
authenticating with an API token. If you authenticate with a session cookie, POST
requests need a crumb:

```bash
CRUMB=$(curl -s -u "$U:$T" 'https://jenkins/crumbIssuer/api/xml?xpath=concat(//crumbRequestField,":",//crumb)')
curl -u "$U:$T" -H "$CRUMB" -X POST https://jenkins/job/foo/build
```

Check who you are: `/whoAmI/api/json` (identity + granted authorities).

---

## 2. Endpoints by entity

### Jenkins root

| Endpoint | Method | Purpose |
|---|---|---|
| `/api/json` | GET | Instance overview: jobs, views, nodes, mode |
| `/manage` | GET | Management UI |
| `/systemInfo` | GET | JVM, env, thread state |
| `/log/all` | GET | System log |
| `/reload` | POST | Reload all config from disk |
| `/restart`, `/safeRestart` | POST | Restart (safe = wait for builds) |
| `/exit`, `/safeExit` | POST | Shut down |
| `/quietDown`, `/cancelQuietDown` | POST | Stop/resume accepting new builds |
| `/script` | GET/POST | Groovy console (HTML) |
| `/scriptText` | POST | Groovy console, plain-text result |

`/scriptText` is the escape hatch for everything the API does not expose:

```bash
curl -u "$U:$T" -d "script=println(Jenkins.get().nodes*.nodeName)" \
     https://jenkins/scriptText
```

It requires `Overall/RunScripts` and is effectively root on the controller. Treat
access to it as equivalent to shell access.

### Item / Job

| Endpoint | Method | Purpose |
|---|---|---|
| `/job/<name>/api/json` | GET | Job metadata, builds list, health |
| `/job/<name>/config.xml` | GET | Read job definition |
| `/job/<name>/config.xml` | POST | Replace job definition (`Content-Type: application/xml`) |
| `/createItem?name=<name>` | POST | Create from posted `config.xml` |
| `/createItem?name=<n>&mode=copy&from=<src>` | POST | Copy job |
| `/job/<name>/doDelete` | POST | Delete |
| `/job/<name>/enable`, `/disable` | POST | Toggle |
| `/job/<name>/build` | POST | Trigger |
| `/job/<name>/buildWithParameters?FOO=bar` | POST | Trigger with parameters |
| `/job/<name>/polling` | POST | Trigger SCM polling |
| `/job/<name>/description` | POST | Set description |

Creating a folder is the same `createItem` call with a folder `config.xml`;
creating *inside* a folder means posting to `/job/<folder>/createItem`.

Triggering returns `201` with a `Location` header pointing at the queue item —
that is the only way to correlate a trigger with a resulting build number:

```bash
Q=$(curl -s -u "$U:$T" -D- -X POST https://jenkins/job/foo/build | awk '/^Location:/{print $2}')
curl -s -u "$U:$T" "${Q%$'\r'}api/json" | jq .executable.number
```

Permalinks that resolve to a build: `lastBuild`, `lastCompletedBuild`,
`lastSuccessfulBuild`, `lastStableBuild`, `lastFailedBuild`,
`lastUnsuccessfulBuild`.

### Run / Build

| Endpoint | Method | Purpose |
|---|---|---|
| `/job/<name>/<n>/api/json` | GET | Build metadata, result, causes, actions |
| `/job/<name>/<n>/consoleText` | GET | Full console log, plain text |
| `/job/<name>/<n>/logText/progressiveText?start=<byte>` | GET | Incremental log; `X-More-Data` and `X-Text-Size` headers drive polling |
| `/job/<name>/<n>/stop` | POST | Graceful abort |
| `/job/<name>/<n>/term` | POST | Harder abort |
| `/job/<name>/<n>/kill` | POST | Hardest abort (Pipeline) |
| `/job/<name>/<n>/doDelete` | POST | Delete build |
| `/job/<name>/<n>/toggleLogKeep` | POST | Keep forever |
| `/job/<name>/<n>/artifact/<path>` | GET | Single artifact |
| `/job/<name>/<n>/artifact/*zip*/archive.zip` | GET | All artifacts |
| `/job/<name>/<n>/testReport/api/json` | GET | JUnit results (`junit` plugin) |
| `/job/<name>/<n>/wfapi/describe` | GET | Pipeline stage graph (`pipeline-stage-view`) |
| `/job/<name>/<n>/wfapi/changesets` | GET | Pipeline changesets |
| `/job/<name>/<n>/input/<id>/proceedEmpty` | POST | Approve an `input` step |
| `/job/<name>/<n>/input/<id>/abort` | POST | Reject an `input` step |
| `/job/<name>/<n>/replay` | GET/POST | Pipeline replay form |

### Queue

| Endpoint | Method | Purpose |
|---|---|---|
| `/queue/api/json` | GET | Everything waiting/blocked/buildable, with `why` |
| `/queue/item/<id>/api/json` | GET | Single item; `executable` appears once it starts |
| `/queue/cancelItem?id=<id>` | POST | Cancel |

The `why` field is the diagnostic for "why is nothing running" — it names the
blocking label, upstream job or throttle.

### Node / Computer / Executor

Everything lives under `/computer/`. The built-in node is `(built-in)`
(`(master)` before 2.319) and must be URL-encoded: `%28built-in%29`.

| Endpoint | Method | Purpose |
|---|---|---|
| `/computer/api/json` | GET | All computers, busy/idle executor counts |
| `/computer/<name>/api/json` | GET | One computer, `offline`, `temporarilyOffline`, `monitorData` |
| `/computer/<name>/config.xml` | GET/POST | Node definition |
| `/computer/doCreateItem?name=<n>&type=hudson.slaves.DumbSlave` | POST | Create node |
| `/computer/<name>/doDelete` | POST | Delete node |
| `/computer/<name>/toggleOffline?offlineMessage=<msg>` | POST | Mark temporarily offline |
| `/computer/<name>/changeOfflineCause?offlineMessage=<msg>` | POST | Update the reason |
| `/computer/<name>/launchSlaveAgent` | POST | Connect |
| `/computer/<name>/doDisconnect?offlineMessage=<msg>` | POST | Disconnect |
| `/computer/<name>/jenkins-agent.jnlp` | GET | Agent connection descriptor |
| `/label/<label>/api/json` | GET | Nodes and jobs matching a label |

Executors are not individually addressable. They appear as the `executors[]`
array inside a computer's JSON, each with `idle`, `likelyStuck`, `progress` and
`currentExecutable`.

### View

| Endpoint | Method | Purpose |
|---|---|---|
| `/view/<name>/api/json` | GET | View contents |
| `/view/<name>/config.xml` | GET/POST | View definition |
| `/createView?name=<name>` | POST | Create from posted XML |
| `/view/<name>/doDelete` | POST | Delete |
| `/view/<name>/addJobToView?name=<job>` | POST | Add job |
| `/view/<name>/removeJobFromView?name=<job>` | POST | Remove job |

### Credentials

Addressed through the store that owns them. Global store:

```
/credentials/store/system/domain/_/
```

Folder store:

```
/job/<folder>/credentials/store/folder/domain/_/
```

User store:

```
/user/<id>/credentials/store/user/domain/_/
```

| Endpoint | Method | Purpose |
|---|---|---|
| `<store>/api/json?tree=credentials[id,description,typeName]` | GET | List (metadata only — never the secret) |
| `<store>/createCredentials` | POST | Create from posted credential XML |
| `<store>/credential/<id>/config.xml` | GET | Read (secrets come back encrypted, not plain) |
| `<store>/credential/<id>/config.xml` | POST | Update |
| `<store>/credential/<id>/doDelete` | POST | Delete |
| `/credentials/store/system/createDomain` | POST | Create a domain |

Example create:

```bash
curl -u "$U:$T" -X POST -H 'Content-Type: application/xml' \
  --data-binary @cred.xml \
  https://jenkins/credentials/store/system/domain/_/createCredentials
```

```xml
<com.cloudbees.plugins.credentials.impl.UsernamePasswordCredentialsImpl>
  <scope>GLOBAL</scope>
  <id>gitlab-token</id>
  <description>GitLab CI token</description>
  <username>ci</username>
  <password>s3cret</password>
</com.cloudbees.plugins.credentials.impl.UsernamePasswordCredentialsImpl>
```

The API never returns a plaintext secret. `config.xml` gives you the
`{AQAAABAAAA...}` form, which is only decryptable by that controller's
`secrets/` keys.

### Plugins

| Endpoint | Method | Purpose |
|---|---|---|
| `/pluginManager/api/json?depth=1` | GET | Installed plugins, versions, `hasUpdate`, `enabled` |
| `/updateCenter/api/json?depth=1` | GET | Update centre state, ongoing installs |
| `/pluginManager/installNecessaryPlugins` | POST | Install by posting `<jenkins><install plugin="git@5.0.0"/></jenkins>` |
| `/pluginManager/plugin/<id>/uninstall` | POST | Uninstall |
| `/pluginManager/plugin/<id>/makeDisabled` | POST | Disable |

### Users

| Endpoint | Method | Purpose |
|---|---|---|
| `/whoAmI/api/json` | GET | Current identity and authorities |
| `/me/api/json` | GET | Own user object |
| `/user/<id>/api/json` | GET | A user |
| `/user/<id>/descriptorByName/jenkins.security.ApiTokenProperty/generateNewToken` | POST | Generate an API token (returns the value once) |
| `/user/<id>/doDelete` | POST | Delete |

### Blue Ocean (if installed)

A genuinely designed REST API, unlike the Stapler-derived one:

```
/blue/rest/organizations/jenkins/pipelines/
/blue/rest/organizations/jenkins/pipelines/<job>/runs/
/blue/rest/organizations/jenkins/pipelines/<job>/runs/<n>/nodes/
/blue/rest/organizations/jenkins/pipelines/<job>/runs/<n>/steps/<id>/log/
```

Best available source for per-stage and per-step Pipeline status.

---

## 3. CLI

Two transports for the same command set.

**HTTP / WebSocket** (works through reverse proxies):

```bash
curl -O https://jenkins.example.com/jnlpJars/jenkins-cli.jar
java -jar jenkins-cli.jar -s https://jenkins.example.com/ -webSocket \
     -auth michal:$TOKEN <command> [args]
```

**SSH** (needs the SSH port enabled and a public key on the user):

```bash
ssh -l michal -p 53801 jenkins.example.com <command> [args]
```

`-auth @/path/to/file` reads `user:token` from a file. `help` lists everything
the instance offers, including plugin-contributed commands.

### Jobs

```
list-jobs [view-or-folder]
get-job <name>                        # config.xml to stdout
create-job <name>                     # config.xml from stdin
update-job <name>                     # config.xml from stdin
copy-job <src> <dst>
delete-job <name> ...
disable-job <name> / enable-job <name>
reload-job <name>
build <job> [-p K=V]... [-s] [-f] [-v] [-w]
```

`build -s` follows the build synchronously, `-v` streams the console, `-f`
returns a non-zero exit code on failure. Together they make Jenkins usable from
another CI system or a deploy script.

### Builds

```
console <job> [build] [-f] [-n <tail>]
stop-builds <job> ...
delete-builds <job> <ranges>          # e.g. 1-9,15,20-25
set-build-description <job> <build> <desc>
set-build-display-name <job> <build> <name>
keep-build <job> <build>
list-changes <job> [-format XML|CSV|PLAIN]
clear-queue
```

### Nodes

```
list-computers
get-node <name>                       # config.xml
create-node [name]                    # config.xml from stdin
update-node <name>
delete-node <name> ...
connect-node <name> [-f]
disconnect-node <name> [-m <msg>]
offline-node <name> [-m <msg>]
online-node <name>
wait-node-online <name> / wait-node-offline <name>
```

### Views

```
list-views
get-view <name> / create-view / update-view / delete-view
add-job-to-view <view> <job>...
remove-job-from-view <view> <job>...
```

### Credentials (from the `credentials` plugin)

```
list-credentials <store>
list-credentials-as-xml <store>
create-credentials-by-xml <store> <domain>
update-credentials-by-xml <store> <domain> <id>
delete-credentials <store> <domain> <id>
create-credentials-domain-by-xml <store>
delete-credentials-domain <store> <domain>
import-credentials-as-xml <store>
```

Stores are addressed as `system::system::jenkins` for the global store, and the
domain as `_` for the global domain. Folder stores use a different context
string — run `list-credentials-as-xml system::system::jenkins` first and use
`list-credentials` on a folder to discover the exact form for your instance, as
it depends on the folder's full name.

`import-credentials-as-xml` round-trips the output of `list-credentials-as-xml`,
which makes it the practical way to migrate credentials between controllers
(secrets are re-encrypted on import only if you export in plaintext form, which
requires script-console access).

### Plugins

```
list-plugins [name]
install-plugin <source>... [-deploy] [-restart]
disable-plugin <name>... [-restart]
enable-plugin <name>...
```

### Instance

```
who-am-i
version
session-id
groovy <script|=>  [args]             # '=' reads from stdin
groovysh
declarative-linter                    # Jenkinsfile on stdin
replay-pipeline <job> [-n <build>] [-s <script>]
restart / safe-restart
shutdown / safe-shutdown
quiet-down [-block] [-timeout <ms>] / cancel-quiet-down
reload-configuration
```

`declarative-linter` is worth wiring into a pre-commit hook:

```bash
java -jar jenkins-cli.jar -s "$JENKINS" -auth "$AUTH" declarative-linter < Jenkinsfile
```

The HTTP equivalent is `POST /pipeline-model-converter/validate` with the
Jenkinsfile as the `jenkinsfile` form field.

---

## 4. Capability matrix

| Entity | REST | CLI | Notes |
|---|---|---|---|
| Jenkins root config | partial | `reload-configuration` | Full config only via `config.xml` on disk or JCasC |
| Item / Job | full | full | `config.xml` is the canonical interface both ways |
| Folder | full | full | Same endpoints, nested `/job/` path |
| Run | full | full | Log streaming only via REST (`progressiveText`) |
| Queue | read + cancel | `clear-queue` only | No per-item CLI cancel |
| Node | full | full | |
| Computer | full | full | Connect/disconnect/offline all covered |
| Executor | read only | none | Visible only inside computer JSON |
| Label | read only | none | |
| View | full | full | |
| Credentials | full | full | Secrets never readable in plaintext either way |
| Domain | full | full | |
| Plugin | full | full | |
| User | read + token | `who-am-i` | User creation depends on the `SecurityRealm` |
| Permissions / ACL | none | none | Script console or JCasC only |
| Pipeline stages | `wfapi`, Blue Ocean | none | Both plugin-provided |
| Shared libraries | none | none | Script console or JCasC only |

Everything in the "none" rows is reachable through `/scriptText` or JCasC. For
anything declarative and repeatable, prefer Configuration as Code
(`jenkins.yaml`) over both the API and the CLI — it is the only interface that
covers global configuration, security realms and authorisation strategies
coherently.
