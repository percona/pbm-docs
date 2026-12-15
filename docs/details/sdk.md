# PBM Go SDK

Percona Backup for MongoDB includes a Go package, `sdk`, that lets you work with PBM from your own Go programs. The `pbm` CLI is built on the same package, so the SDK sees exactly what `pbm` sees.

The SDK talks to PBM the same way the CLI does: it reads and writes the [PBM control collections](control-collections.md). It doesn't talk to `pbm-agent` processes directly. Read operations return data straight from these collections. Operations that change something, like a resync or a backup deletion, send a command to the agents and return its [OPID](../reference/glossary.md#opid). The agents then do the work in the background.

Use the SDK when you want to build monitoring, reporting, or automation tools around PBM without parsing the `pbm` CLI output.

!!! warning "Things to keep in mind"

    * The SDK has no separate versioning or compatibility guarantees. Its API can change between PBM releases. Use the SDK from the same PBM release as the `pbm-agent` processes in your cluster.
    * You can't start backups or restores with the SDK yet. The `RunLogicalBackup()`, `RunPhysicalBackup()`, `RunIncrementalBackup()`, and `Restore()` methods return `sdk.ErrNotImplemented`. Use the [`pbm backup`](../reference/pbm-commands.md#pbm-backup) and [`pbm restore`](../reference/pbm-commands.md#pbm-restore) commands instead.

You can find the source code in the [`sdk` :octicons-link-external-16:](https://github.com/percona/percona-backup-mongodb/tree/dev/sdk) directory of the PBM repository. The generated API reference is on [pkg.go.dev :octicons-link-external-16:](https://pkg.go.dev/github.com/percona/percona-backup-mongodb/sdk).

## Requirements

* A Go toolchain that matches the `go` directive in the PBM `go.mod` file of the release you use.
* A MongoDB user with the same privileges as the PBM user. See [Configure authentication in MongoDB](../install/configure-authentication.md).
* A connection string that uses the `mongodb://` scheme. The SDK doesn't support `mongodb+srv://` connection strings.
* Connection to a `mongod` node. You can't connect through `mongos`.

## Add the SDK to your project

The PBM module path doesn't have a `/v2` suffix. This means you can't add it with a release tag like `@v2.17.1`. Go rejects it with the `module path must match major version` error.

Instead, use a branch name or a commit hash. Go converts it into a pseudo-version for you.

* To get the latest PBM release, use the `main` branch. It holds the latest release.

    ```bash
    go get github.com/percona/percona-backup-mongodb@main
    ```

* To get a specific PBM release, use the commit that its tag points to. You can see the commit on the release page on GitHub, or get it with `git ls-remote https://github.com/percona/percona-backup-mongodb refs/tags/v2.17.1`. A short hash is enough. For example, for PBM 2.17.1:

    ```bash
    go get github.com/percona/percona-backup-mongodb@8d843e5
    ```

??? example "Sample output"

    ```{.text .no-copy}
    go: added github.com/percona/percona-backup-mongodb v1.8.1-0.20261210125828-8d843e5010bd
    ```

The `v1.8.1-0...` pseudo-version is expected. It points to the PBM 2.17.1 code. Both commands give the same result while 2.17.1 is the latest release. Then import the `sdk` package in your code and run `go mod tidy`.

!!! note

    Always pass the branch or commit as shown above. If you run `go mod tidy` or `go get` without a version and before the module is in your `go.mod` file, Go picks the latest tagged version, which is the old PBM 1.8.1. It doesn't have the `sdk` package.

The SDK imports the clients for all storage types that PBM supports. Expect your binary to grow by several dozen megabytes.

## Connect to PBM

Create a client with `sdk.NewClient()` and pass it the MongoDB connection string. Use the same connection string format as for the [`PBM_MONGODB_URI`](../install/configure-authentication.md#set-the-mongodb-connection-uri-for-pbm-cli) variable.

In a sharded cluster, you can connect to any `mongod` node. The SDK finds the config server replica set and connects to it, because that's where PBM keeps its control collections.

```go
package main

import (
	"context"
	"fmt"
	"log"
	"os"
	"time"

	"github.com/percona/percona-backup-mongodb/sdk"
)

func main() {
	ctx, cancel := context.WithTimeout(context.Background(), time.Minute)
	defer cancel()

	client, err := sdk.NewClient(ctx, os.Getenv("PBM_MONGODB_URI"))
	if err != nil {
		log.Fatalf("connect: %v", err)
	}
	defer client.Close(context.Background())

	cfg, err := client.GetConfig(ctx)
	if err != nil {
		log.Fatalf("get config: %v", err)
	}
	fmt.Printf("storage: %s, PITR enabled: %t\n", cfg.Storage.Type, cfg.PITR.Enabled)
}
```

Most SDK calls are one or a few queries to MongoDB. Pass a context with a timeout to every call, especially to the `WaitFor*` functions. They wait until the operation ends or the context is canceled.

## What's available

### Cluster and agents

| Function | Description |
| -------- | ----------- |
| `sdk.ClusterMembers(ctx, client)` | Returns the replica sets in the cluster. In a sharded cluster, this includes the config server replica set (with the `config` ID) and all shards. |
| `sdk.AgentStatuses(ctx, client)` | Returns the status of every `pbm-agent`: node, replica set, node state, agent and MongoDB versions, health checks, and the last heartbeat. |
| `sdk.ClusterTime(ctx, client)` | Returns the current cluster time. Compare it with agent or lock heartbeats. |
| `sdk.IsHeartbeatStale(clusterTime, heartbeat)` | Reports whether a heartbeat is older than 30 seconds. PBM uses this threshold to mark an agent as lost. |
| `cli.ClusterStatus(ctx, client, cli.RSConfGetter(uri))` | Returns the same per-node view as the `Cluster` section of [`pbm status`](../reference/pbm-commands.md#pbm-status): role, agent version, health, and backup and PITR priorities. Lives in the `sdk/cli` package. |
| `sdk.Diagnostic(ctx, client, opid)` | Collects the cluster time, MongoDB version, FCV, the command, cluster members, agent statuses, and locks into one report. It's the same data that [`pbm diagnostic`](../reference/pbm-commands.md#pbm-diagnostic) collects. |

`cli.ClusterStatus()` connects to every replica set to read its configuration. Your program needs network access to all members, and the connection string must have credentials that work on every replica set.

### Configuration

| Method | Description |
| ------ | ----------- |
| `GetConfig(ctx)` | Returns the main PBM configuration. Returns an error if PBM isn't configured yet. |
| `SetConfig(ctx, cfg)` | Validates and saves the main configuration. |
| `GetAllConfigProfiles(ctx)`, `GetConfigProfile(ctx, name)` | Return the [external storage profiles](../features/multi-storage.md). |
| `AddConfigProfile(ctx, name, cfg)`, `RemoveConfigProfile(ctx, name)` | Add or remove a profile. Wait for the result with `sdk.WaitForAddProfile()` or `sdk.WaitForRemoveProfile()`. |

!!! important

    `SetConfig()` only saves the configuration. Unlike `pbm config --file`, it doesn't start a resync when the storage changes. If you change the storage, call `SyncFromStorage()` afterwards.

### Backups and restores

| Method | Description |
| ------ | ----------- |
| `GetAllBackups(ctx)` | Returns the metadata of all backups in the main storage, the newest first. |
| `GetBackupByName(ctx, name, opts)`, `GetBackupByOpID(ctx, opid, opts)` | Return one backup. Set `FetchIncrements` to load the whole chain of an incremental base backup. Set `FetchFilelist` to load the list of files for physical backups. It reads from the storage. |
| `GetAllRestores(ctx, nil, opts)` | Returns the restores, the newest first. Set `opts.Limit` to limit the number of results. The second argument isn't used, pass `nil`. |
| `GetRestoreByName(ctx, name)`, `GetRestoreByOpID(ctx, opid)` | Return one restore. |
| `CancelBackup(ctx)` | Cancels the running backup. |

Backup metadata includes the name, type, status, size, start and last write time, storage profile, and per-replica-set details. Physical, incremental, and snapshot-based restores show up in the restore list only after a resync with restores included.

### Storage resync

| Method | Description |
| ------ | ----------- |
| `SyncFromStorage(ctx, includeRestores)` | Resyncs the backup list from the main storage. Set `includeRestores` to also load the metadata of physical restores. Same as `pbm config --force-resync`. |
| `SyncFromExternalStorage(ctx, name)`, `SyncFromAllExternalStorages(ctx)` | Resync backups from one or all external storage profiles. |
| `ClearSyncFromExternalStorage(ctx, name)`, `ClearSyncFromAllExternalStorages(ctx)` | Remove backups of one or all profiles from the backup list. |

Wait for a resync to finish with `sdk.WaitForResync()`.

### Deletion and cleanup

| Method | Description |
| ------ | ----------- |
| `DeleteBackupByName(ctx, name)` | Deletes a backup. It first runs the same checks as [`pbm delete-backup`](../reference/pbm-commands.md#pbm-delete-backup): you can't delete a running backup, an increment that isn't a base, or the base backup for point-in-time recovery. |
| `DeleteBackupBefore(ctx, ts, opts)` | Deletes backups created before the timestamp. Filter by type and profile in `opts`. Preview the result with `sdk.ListDeleteBackupBefore()`. |
| `DeleteOplogRange(ctx, ts)` | Deletes oplog chunks created before the timestamp. Preview the result with `sdk.ListDeleteChunksBefore()`. |
| `CleanupReport(ctx, ts, profile)` | Returns the backups and oplog chunks that a cleanup would delete. |
| `RunCleanup(ctx, ts, profile)` | Deletes outdated backups and oplog chunks. Same as [`pbm cleanup`](../reference/pbm-commands.md#pbm-cleanup). |
| `RunLifecycleCleanup(ctx, ts, profile)` | Runs the [backup lifecycle management](../usage/backup-lifecycle-management.md) cleanup for a profile. |

Use `sdk.ParseDeleteBackupType()` to turn a string like `logical` or `physical` into a backup type. Wait for the result with `sdk.WaitForDeleteBackup()`, `sdk.WaitForDeleteOplogRange()`, `sdk.WaitForCleanup()`, or `sdk.WaitForCommandWithErrorLog()`.

### Running operations, commands, and logs

| Function | Description |
| -------- | ----------- |
| `client.OpLocks(ctx)` | Returns the locks of running operations: type, OPID, replica set, node, and heartbeat. If `lock.Err()` returns `sdk.ErrStaleHeartbeat`, the agent holding the lock stopped sending heartbeats. |
| `client.CommandInfo(ctx, opid)` | Returns the command with the given OPID. |
| `sdk.FindCommandIDByName(ctx, client, name)` | Finds the OPID of a backup or restore by its name. |
| `sdk.CommandLogCursor(ctx, client, opid)` | Returns a cursor over the PBM log entries of a command. |
| `sdk.WaitForCommandWithErrorLog(ctx, client, opid)` | Waits for a command to finish and returns the last error from its log, if any. |
| `sdk.WaitForErrorLog(ctx, client, cmd)` | Waits for the first error logged for the command type after the command was sent, and returns its message. |

The `WaitFor*` functions check the operation lock every second. They return when the lock is gone, or with an error when its heartbeat is older than 30 seconds. If no agent picks up the command, for example because all agents are down, they return without an error. Check the result of the operation afterwards.

The exception is `sdk.WaitForResync()`. It waits for the success or error message in the PBM log. If no agent runs the resync, it waits until the context is canceled.

### Errors

Use `errors.Is()` to check for these errors:

| Error | Returned when |
| ----- | ------------- |
| `sdk.ErrNotFound` | The backup, restore, or command doesn't exist. |
| `sdk.ErrInvalidCommandID` | The OPID has an invalid format. |
| `sdk.ErrNotImplemented` | You call a method that isn't implemented yet. |
| `sdk.ErrBackupInProgress` | You try to delete a backup that is running. |
| `sdk.ErrNotBaseIncrement` | You try to delete an increment that isn't the base of the chain, or fetch increments of a non-base backup. |
| `sdk.ErrBaseForPITR` | You try to delete the backup that point-in-time recovery depends on. |
| `sdk.ErrInvalidDeleteBackupType` | `ParseDeleteBackupType()` gets an unknown backup type. |
| `sdk.ErrStaleHeartbeat` | Returned by `OpLock.Err()` when the lock holder stopped sending heartbeats. |
| `sdk.ErrMissedClusterTime` | The node didn't return the cluster time. |

## Examples

The examples below are fragments. Each one goes into the `main()` function from [Connect to PBM](#connect-to-pbm), in place of the `GetConfig()` call, and uses its `ctx` and `client` variables. Add the imports that an example needs to the `import` block of that program.

### Check agent health

This example prints the state of every agent in the cluster, the same way as the `Cluster` section of `pbm status`. Add the `github.com/percona/percona-backup-mongodb/sdk/cli` package to the imports.

```go
uri := os.Getenv("PBM_MONGODB_URI")

status, err := cli.ClusterStatus(ctx, client, cli.RSConfGetter(uri))
if err != nil {
	log.Fatalf("cluster status: %v", err)
}

for rs, nodes := range status {
	for _, n := range nodes {
		fmt.Printf("%s %s role=%s agent=%s ok=%t lost=%t\n",
			rs, n.Host, n.Role, n.Ver, n.OK, n.IsAgentLost())
		for _, e := range n.Errs {
			fmt.Println("  error:", e)
		}
	}
}
```

??? example "Sample output"

    ```{.text .no-copy}
    rs0 mongo1:27017 role=P agent=v2.17.1 ok=true lost=false
    ```

### List backups and running operations

Add the `errors` package to the imports.

```go
backups, err := client.GetAllBackups(ctx)
if err != nil {
	log.Fatalf("list backups: %v", err)
}
for _, b := range backups {
	fmt.Printf("%s type=%s status=%s size=%d\n", b.Name, b.Type, b.Status, b.Size)
}

locks, err := client.OpLocks(ctx)
if err != nil {
	log.Fatalf("op locks: %v", err)
}
for _, l := range locks {
	stale := errors.Is(l.Err(), sdk.ErrStaleHeartbeat)
	fmt.Printf("running: %s opid=%s rs=%s stale=%t\n", l.Cmd, l.OpID, l.Replset, stale)
}
```

??? example "Sample output"

    ```{.text .no-copy}
    2026-12-15T13:07:08Z type=logical status=done size=22067
    2026-12-15T13:07:00Z type=logical status=done size=19921
    ```

### Resync the storage and delete a backup

A resync can take a while on a storage with many backups, so this example gives it a separate timeout. The timeout also limits how long `sdk.WaitForResync()` waits if no agent runs the resync. Without it, the call can block forever.

```go
resyncCtx, resyncCancel := context.WithTimeout(context.Background(), 5*time.Minute)
defer resyncCancel()

cid, err := client.SyncFromStorage(resyncCtx, false)
if err != nil {
	log.Fatalf("resync: %v", err)
}
if err := sdk.WaitForResync(resyncCtx, client, cid); err != nil {
	log.Fatalf("wait for resync: %v", err)
}

cid, err = client.DeleteBackupByName(ctx, "2026-12-15T13:07:00Z")
if err != nil {
	log.Fatalf("delete backup: %v", err)
}
if err := sdk.WaitForCommandWithErrorLog(ctx, client, cid); err != nil {
	log.Fatalf("wait for delete: %v", err)
}
```
