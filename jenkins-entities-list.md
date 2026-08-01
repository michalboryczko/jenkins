# Jenkins Entities — Name List

## Core tree

- ModelObject
- Jenkins
- AbstractCIBase
- Item
- TopLevelItem
- ItemGroup
- AbstractItem
- AbstractFolder
- Folder
- ComputedFolder
- OrganizationFolder
- Job
- AbstractProject
- Project
- FreeStyleProject
- MatrixProject
- MatrixConfiguration
- WorkflowJob
- WorkflowMultiBranchProject
- Run
- RunMap
- AbstractBuild
- FreeStyleBuild
- WorkflowRun
- Actionable
- Action
- TransientActionFactory
- Cause
- CauseAction
- Fingerprint
- Saveable
- PersistenceRoot
- XmlFile
- XStream2

## Queue and scheduling

- Queue
- Queue.Item
- Queue.WaitingItem
- Queue.BlockedItem
- Queue.BuildableItem
- Queue.LeftItem
- Queue.Task
- Queue.FlyweightTask
- Queue.Executable
- Queue.NonBlockingTask
- SubTask
- QueueTaskDispatcher
- QueueTaskFuture
- QueueDecisionHandler
- LoadBalancer
- MappingWorksheet
- ExecutorStepExecution.PlaceholderTask

## Nodes and execution

- Node
- Slave
- DumbSlave
- Computer
- SlaveComputer
- Jenkins.MasterComputer
- Executor
- OneOffExecutor
- Channel
- ComputerLauncher
- JNLPLauncher
- SSHLauncher
- CommandLauncher
- RetentionStrategy
- NodeProperty
- NodePropertyDescriptor
- NodeProvisioner
- Cloud
- Label
- LabelAtom
- LabelExpression
- FilePath
- Launcher
- WorkspaceList
- VirtualChannel

## Extension system

- Plugin
- PluginWrapper
- PluginManager
- UpdateCenter
- UpdateSite
- ExtensionPoint
- Extension
- ExtensionList
- DescriptorExtensionList
- ExtensionFinder
- Describable
- Descriptor
- DescriptorVisibilityFilter
- Stapler
- Api
- RootAction
- UnprotectedRootAction
- ManagementLink
- CrumbIssuer

## Build steps and configuration

- BuildStep
- Builder
- Publisher
- Notifier
- Recorder
- BuildWrapper
- SimpleBuildStep
- SimpleBuildWrapper
- SCM
- SCMSource
- SCMNavigator
- SCMTrigger
- Trigger
- TimerTrigger
- JobProperty
- ParametersDefinitionProperty
- ParameterDefinition
- ParameterValue
- ToolInstallation
- ToolInstaller
- ToolProperty
- EnvironmentContributor
- EnvVars
- TaskListener
- ConsoleLogFilter
- ConsoleAnnotator

## Views

- View
- ViewGroup
- ListView
- AllView
- MyView
- ViewJobFilter

## Security and users

- SecurityRealm
- AuthorizationStrategy
- ACL
- AccessControlled
- Permission
- PermissionGroup
- PermissionScope
- Authentication
- QueueItemAuthenticator
- User
- UserProperty
- ApiTokenProperty
- SecurityListener

## Credentials

- Credentials
- IdCredentials
- StandardCredentials
- StandardUsernameCredentials
- UsernamePasswordCredentials
- StandardUsernamePasswordCredentials
- SSHUserPrivateKey
- StringCredentials
- FileCredentials
- StandardCertificateCredentials
- CredentialsScope
- CredentialsStore
- CredentialsStoreAction
- CredentialsProvider
- SystemCredentialsProvider
- UserCredentialsProvider
- FolderCredentialsProvider
- Domain
- DomainSpecification
- DomainRequirement
- CredentialsMatcher
- CredentialsMatchers
- CredentialsSnapshotTaker
- CredentialsBinding
- MultiBinding
- CredentialsParameterDefinition
- CredentialsUseListener
- Secret
- ConfidentialStore
- ConfidentialKey

## Pipeline

- FlowDefinition
- CpsFlowDefinition
- CpsScmFlowDefinition
- FlowExecution
- FlowExecutionOwner
- FlowExecutionList
- FlowNode
- FlowGraphWalker
- LabelAction
- Step
- StepDescriptor
- StepExecution
- StepContext
- SynchronousNonBlockingStepExecution
- GeneralNonBlockingStepExecution
- ExecutorStepExecution
- BodyExecution
- BodyInvoker
- LibraryConfiguration
- GlobalVariable
- BranchSource
- BranchProperty
- SCMBinder

## Listeners

- RunListener
- ItemListener
- ComputerListener
- QueueListener
- SaveableListener
- SCMListener
- FlowExecutionListener
- LabelFinder
