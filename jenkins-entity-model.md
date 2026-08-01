# The Jenkins Entity Model

A structural overview of how Jenkins organises its domain objects: what the core
abstractions are, how they relate, and where the common misconceptions are.

The mental model that makes the rest of it click: Jenkins has **two orthogonal
axes** plus **two cross-cutting concerns**.

- Axis 1 — *what runs*: `Item` → `Job` → `Run`
- Axis 2 — *where it runs*: `Node` → `Computer` → `Executor`
- The two axes meet in the **queue**
- **Credentials** and **plugins/extensions** cut across both

---

## 1. The configuration axis: Item, Job, Run

### Item

`Item` is the base entity of the object tree. Anything reachable at a URL of the
form `/job/foo/` is an `Item`. Two related interfaces matter:

- `TopLevelItem` — an item that can sit directly inside an `ItemGroup`
- `ItemGroup<T extends Item>` — an item container

`Folder` (from the `cloudbees-folder` plugin) implements **both**, which is
exactly what makes nesting possible. `Jenkins` itself is the root `ItemGroup`.
`AbstractItem` is the common base class providing name, display name, description
and on-disk persistence.

Folders are not cosmetic. They are the unit of:

- namespacing (`platform/api/build` is a full item name)
- permission inheritance
- credential scoping (see §5)
- shared library and tool configuration overrides

### Job

`Job<JobT, RunT>` extends `AbstractItem` and represents a *definition* plus the
history of its runs. This is where terminology usually goes wrong. "Project" is
**not** a synonym for "job" — it is a subclass:

- `AbstractProject extends Job` — the classic freestyle/matrix model. Owns an
  `SCM`, a list of `Builder`s, a list of `Publisher`s, `BuildWrapper`s, triggers
  and an assigned label. `FreeStyleProject` and `MatrixProject` live here.
- `WorkflowJob extends Job` — Pipeline. It is **not** an `AbstractProject`.

That second point explains a large share of Jenkins plugin frustration. Plugins
written before Pipeline typecast to `AbstractProject` or `AbstractBuild`, so they
simply do not appear for Pipeline jobs. The migration path plugins were supposed
to take was to depend on `Job`/`Run` and on `SimpleBuildStep` instead.

`WorkflowMultiBranchProject` and `OrganizationFolder` are computed folders: they
are `ItemGroup`s whose children are generated from an `SCMSource` /
`SCMNavigator` rather than created by a user.

### Run

`Run<JobT, RunT>` is a single execution — build `#42`. It owns the build number,
result, timestamps, console log, artifacts, `Cause`s and `Action`s.

- `AbstractBuild extends Run` — for `AbstractProject`, adds workspace and changelog
- `WorkflowRun extends Run` — for Pipeline, delegates execution to a `FlowExecution`

Runs are loaded lazily through `RunMap`; only build metadata is kept in memory,
the rest is read from `$JENKINS_HOME/jobs/<name>/builds/<n>/` on demand.

---

## 2. The resource axis: Node, Computer, Executor

### Node

`Node` is the abstraction of a machine that can run work. The single most
useful fact here: **Jenkins itself is a Node.**

```
Jenkins extends AbstractCIBase extends Node
```

That is the built-in node (called "master" before Jenkins 2.319). Agents are
`Slave` subclasses, most commonly `DumbSlave` for statically configured agents.
Dynamic agents come from a `Cloud` implementation (EC2, Kubernetes, Docker) via
`NodeProvisioner`, which watches queue pressure and provisions on demand.

A `Node` carries: number of executors, remote filesystem root, usage mode
(`NORMAL` / `EXCLUSIVE`), labels, a `ComputerLauncher`, a `RetentionStrategy` and
a list of `NodeProperty` entries (environment variables, tool locations).

### Computer

`Computer` is the *runtime* counterpart of a `Node`. A `Node` is configuration
that exists whether or not anything is connected; a `Computer` holds the live
`Channel` (the remoting connection), the agent log, the connection state and the
list of executors.

- `SlaveComputer` — for agents
- `Jenkins.MasterComputer` — for the built-in node

An offline agent still has a `Computer` object; it just has no channel. This
distinction is why "delete node" and "disconnect node" are different operations
in both the UI and the CLI.

### Executor

`Executor extends Thread`. It is a single execution slot. `numExecutors` on a
node determines how many builds can run there concurrently, and one executor
runs exactly one `Queue.Executable` at a time.

`OneOffExecutor` is a special case: it is created on demand, outside the
configured executor count, to host flyweight tasks (see §3).

---

## 3. Where the axes meet: the queue

The queue is the scheduler, and it deals in two interfaces:

- `Queue.Task` — something that *can* be run
- `Queue.Executable` — a concrete run of a task

`AbstractProject implements Queue.Task`; `Run implements Queue.Executable`. An
item moves through queue states: waiting (quiet period) → blocked (upstream,
concurrency, `QueueTaskDispatcher` veto) → buildable → executing → left.

### Flyweight vs heavyweight

This is the detail worth internalising:

- A **heavyweight** task consumes a real executor on a node
- A **flyweight** task runs on a `OneOffExecutor` and does not consume a slot

`WorkflowJob` is a flyweight task. The Pipeline run itself occupies only a
one-off executor on the built-in node — it is mostly a coordinator. It is the
`node { }` step that enqueues an `ExecutorStepExecution.PlaceholderTask`, which
*is* heavyweight and does take an executor on an agent.

Practical consequences:

- A pipeline sitting in a `stage` without `node { }` blocks nothing
- A pipeline waiting *inside* `node { }` holds an agent executor hostage
- `input` steps should always live outside `node { }` blocks
- The built-in node's executor count does not limit how many pipelines can be
  "running" — but it does limit how many heavyweight builds run on the controller

### Labels and matching

`Label` / `LabelAtom` is the matching layer between the two axes. A task declares
a label expression (`linux && docker && !gpu`), `Node.getAssignedLabels()`
returns the atoms a node satisfies, and the queue resolves the intersection.
`LoadBalancer` and `MappingWorksheet` then decide which specific executor gets
the work.

### Workspaces

A workspace is a `FilePath` — a path plus the channel of the node it lives on.
`WorkspaceList` handles leasing, which is where the `@2`, `@3` directory suffixes
come from when concurrent builds of the same job land on the same node.

---

## 4. Plugins and the extension system

Plugins are not an entity in the tree above. They are the mechanism by which
entities are contributed.

- `PluginWrapper` — the unit of loading: a `.jpi`/`.hpi`, its classloader, its
  dependency graph and its optional dependencies
- `PluginManager` — the registry, the update centre client, the dynamic loader
- `ExtensionPoint` — a marker interface declaring "this may be extended"
- `@Extension` + `ExtensionList` — the registry of singletons discovered at boot
- `Describable<T>` + `Descriptor<T>` — the pair that makes configuration work

The `Describable`/`Descriptor` pair is the backbone. A `Describable` is a
configured instance stored in XML; its `Descriptor` is a singleton holding the
display name, the Jelly/Groovy form fragment, the `doCheckXxx` validation methods
and `newInstance()` for binding submitted form data (via Stapler) back into an
object.

Almost everything configurable is a `Describable`: `Builder`, `Publisher`,
`BuildWrapper`, `SCM`, `Trigger`, `JobProperty`, `NodeProperty`,
`ParameterDefinition`, `Cloud`, `ComputerLauncher`, `RetentionStrategy`,
`SecurityRealm`, `AuthorizationStrategy`, `ToolInstallation`.

Two more contribution mechanisms worth knowing:

- `Action` — attaches data and a UI tab to a `Job`, `Run`, `Node` or `Jenkins`.
  `TransientActionFactory` adds them without mutating persisted state.
- Listeners — `RunListener`, `ItemListener`, `ComputerListener`, `QueueListener`,
  `SaveableListener`, `SCMListener` — the event hooks into the lifecycle.

---

## 5. Credentials: the third, orthogonal axis

Credentials belong to neither axis. They live in a separate store attached to a
context object, and resolution works by walking *up* the `ItemGroup` tree.

### The four entities

- `Credentials` — a marker interface. In practice you always deal with
  `IdCredentials` → `StandardCredentials` (id + description) and then a concrete
  type: `StandardUsernamePasswordCredentials`, `SSHUserPrivateKey`,
  `StringCredentials` (secret text, from `plain-credentials`), `FileCredentials`,
  `StandardCertificateCredentials`.
- `CredentialsStore` — a magazine bound to exactly one `ModelObject`: the Jenkins
  root, a `Folder`, or a `User`.
- `CredentialsProvider` — an `ExtensionPoint` that yields stores for a given
  context. This is the integration seam: HashiCorp Vault, AWS Secrets Manager and
  the Kubernetes credentials provider all plug in here, and consumers see no
  difference.
- `Domain` + `DomainSpecification` — an optional narrowing ("this credential only
  applies to `*.gitlab.com` over HTTPS"). Consumers declare a
  `DomainRequirement`; the matcher filters. Most installations only use the
  global domain, `_`.

### Resolution

The modern API is:

```java
CredentialsProvider.lookupCredentialsInItem(type, item, authentication, domainRequirements)
```

(The older `lookupCredentials(...)` overloads are deprecated.) The result is a
**flat, ordered list** aggregated from every store on the path, nearest context
first, root last.

The practical consequence: `CredentialsMatchers.firstOrNull(list, withId("gitlab-token"))`
returns the first match, so **a folder credential shadows a root credential with
the same ID**. This is the main multi-tenancy pattern in Jenkins — same pipeline,
same `credentialsId`, different secret depending on which folder the job lives
in. Note that it is a convention resting on list ordering, not an enforced
isolation boundary.

### Scope

`CredentialsScope` has three values and it decides who may reach a credential at all:

| Scope | Visible to | Typical use |
|---|---|---|
| `SYSTEM` | Jenkins itself only — never jobs | SSH agent launchers, `Cloud` config, global tools |
| `GLOBAL` | The context object and all its children | Anything used from `withCredentials` |
| `USER` | Only the owning user's store | Per-user credentials with build-as-user setups |

`SYSTEM` is the correct default for anything that serves infrastructure. A job
cannot enumerate or bind a `SYSTEM`-scoped credential.

### The authentication dimension

Lookup also takes an `Authentication`. By default builds run as `ACL.SYSTEM`.
With the Authorize Project plugin (`QueueItemAuthenticator`) a run instead
carries a specific user identity, and therefore sees a different credential set.

Without that, anyone who can edit a job in a folder effectively has access to
every `GLOBAL` credential from that folder upward — a `sh 'echo $TOKEN | base64'`
away. This is the single most common Jenkins security gap.

### Consumption

Jobs never store secrets. They store a `credentialsId` string; resolution happens
at runtime:

- `withCredentials([usernamePassword(credentialsId: 'x', ...)]) { }` — from
  `credentials-binding`; a `MultiBinding` injects environment variables and
  registers masking with a `ConsoleLogFilter`
- Declarative: `environment { TOKEN = credentials('x') }` — expands to several
  variables for composite types (`TOKEN_USR`, `TOKEN_PSW`)
- `CredentialsParameterDefinition` — a build parameter picking from the store
- `CredentialsSnapshotTaker` — when work runs on an agent the credential is
  snapshotted and serialised over remoting, because the agent has no access to
  the store. Credential types must support this explicitly.

Masking is best-effort. It matches literal secret values in the log stream; a
secret that the build transforms (base64, URL-encoding, splitting) will not be
masked.

### Persistence

Everything is wrapped in `hudson.util.Secret`, encrypted with keys under
`$JENKINS_HOME/secrets/` (`master.key` plus the `ConfidentialStore`). Locations:

- Root store → `$JENKINS_HOME/credentials.xml`
- Folder store → that folder's `config.xml`
- User store → `$JENKINS_HOME/users/<id>/config.xml`

So `credentials.xml` without `secrets/` is useless, and *with* it is a complete
secret dump. This is the strongest argument for external providers: with Vault or
AWS Secrets Manager the `CredentialsProvider` fetches on demand and there is
nothing in `JENKINS_HOME` to exfiltrate.

---

## 6. Pipeline: a second model layered on top

Pipeline introduces its own object graph, persisted independently of `Run`:

- `FlowDefinition` — where the script comes from (`CpsFlowDefinition` for inline,
  `CpsScmFlowDefinition` for `Jenkinsfile` in SCM)
- `FlowExecution` — the running CPS program, with its own serialised
  continuation state (this is why Pipeline survives controller restarts)
- `FlowNode` — a node in the execution graph. A *stage* is not a Jenkins model
  entity; it is a `FlowNode` with a `LabelAction`.
- `Step` / `StepDescriptor` / `StepExecution` / `StepContext` — the extension
  point for pipeline steps

`StepContext` is how a step reaches the surrounding model: it can ask for the
current `Run`, `FilePath`, `Launcher`, `TaskListener`, `EnvVars` or `Computer`.

Shared libraries (`LibraryConfiguration`, `GlobalVariable`) attach at the Jenkins
root or per-folder — another place where folder scoping matters.

---

## 7. Things that are not what they look like

- **`View` is not a container.** It is a filter over an `ItemGroup`. An item can
  appear in many views; removing it from a view deletes nothing. `ViewGroup` is
  the interface for objects that hold views (`Jenkins`, `Folder`).
- **"Stage" is not a model entity.** It is a `FlowNode` in the `workflow-api`
  graph, stored separately from the `Run`.
- **"Master" is a `Node`.** Renamed to "built-in node"; the internal name in URLs
  is `(built-in)`, previously `(master)`.
- **A build number is not an ID.** `Run.getId()` was historically a timestamp;
  today it equals the number as a string, but `getNumber()` is what you want.
- **Deleting a plugin does not delete its data.** `Describable` instances it
  contributed remain in the XML and become unreadable — this is what produces the
  "old data" warnings in Manage Jenkins.

---

## 8. Where the data lives

```
$JENKINS_HOME/
├── config.xml                  Jenkins root: nodes, views, global config
├── credentials.xml             SystemCredentialsProvider store
├── secrets/                    master.key + ConfidentialStore keys
├── jobs/<name>/
│   ├── config.xml              Job definition
│   └── builds/<n>/             Run: build.xml, log, artifacts, changelog
├── nodes/<name>/config.xml     Node definition (agents)
├── users/<id>/config.xml       User + UserProperty (incl. API tokens)
└── plugins/                    .jpi files + expanded directories
```

Serialisation is XStream (`XStream2`) through `XmlFile`. Every `Saveable` writes
itself; `PersistenceRoot` marks the objects that own a directory.
