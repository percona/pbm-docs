# Restore from a snapshot-based backup

--8<-- "restore-intro.md"

## Considerations

1. Shut down all `mongos` nodes. If you have set up the automatic restart of the database, disable it.
2. Stop the arbiter nodes manually since there’s no `pbm-agent` on these nodes to do that automatically.
   
## Restore a database

### Restore from a backup made through PBM

The following procedure describes the restore process from backups [made through PBM](backup-external.md). It is also possible to attempt restoring from snapshots made without PBM (this feature is experimental). See [Restore from a backup made outside PBM](#restore-from-a-backup-made-outside-pbm).
{.power-number}

1. To perform a restore, run the following command:

    ```bash
    pbm restore --external 
    ```    

    !!! admonition "Version added: [2.14.0](../release-notes/2.14.0.md)"
        Before a restore operation is executed you have to confirm the action (to bypass it, add the `-y` or `--yes` flag).

    Percona Backup for MongoDB stops the database, cleans up data directories on all nodes, provides the restore name and prompts you to copy the data:    

    ```{.text .no-copy}
    Starting restore <restore_name> from '[external]'.................................................................................................................................Ready to copy data to the nodes data directory.
        After the copy is done, run: pbm restore-finish <restore_name> -c </path/to/pbm.conf.yaml>
        Check restore status with: pbm describe-restore <restore_name> -c </path/to/pbm.conf.yaml>
        No other pbm command is available while the restore is running!
    ``` 

2. Copy the data back. While a backup is made from a single node of a replica set, for the restore you must **copy the data to every node of the corresponding replica set in the cluster**. For example, given a backup of a 3-node replica set `rs1` where backup was taken from `node3`, copy back the data to all 3 nodes in `rs1`.

3. After you copied the files to the nodes, complete the restore with the following command:    

    ```bash
    pbm restore-finish <restore_name> -c </path/to/pbm-config.yaml>
    ```    

    At this stage, Percona Backup for MongoDB reads the metadata from the backup, prepares the data for the cluster / replica set start and ensures its consistency. The database is restored to the timestamp specified in the `last_write_time` of the metadata.

    !!! note

        If you use a filesystem as the remote backup storage, both `pbm-agent` and `pbm` CLI must have the same permissions to it. To achieve this, run the `pbm restore-finish` command as the `mongod` user:

        ```bash
        sudo -u mongod -s pbm restore-finish <restore_name> -c </path/to/pbm-config.yaml> --mongodb-uri=MONGODB_URI
        ```

4. Optional. You can track the restore progress by running the [`pbm describe-restore`](../reference/pbm-commands.md#pbm-describe-restore) command.

#### Post-restore steps 

After the restore is complete, do the following:
{.power-number}

1. Start all `mongod` nodes

2. Start all `pbm-agents`

3. Run the following command to resync the backup list with the storage:

    ```bash
    pbm config --force-resync
    ``` 

4. Optional. Perform point in time recovery by running [`pbm oplog-replay`](./oplog-replay.md#oplog-replay-for-storage-level-snapshots) using the `last_write_time` as the start, for example:

    ```bash
    pbm oplog-replay --start="2026-01-02T15:00:00" --end="2026-01-03T15:00:00"
    ```
    
5. Start the balancer and start `mongos` nodes.

6. Make a fresh logical, physical, or incremental backup in the main backup storage. PBM can't use an external snapshot as the base for point-in-time recovery. If you use PITR, [enable it](../features/point-in-time-recovery.md#enable-point-in-time-recovery) after the backup completes. See [Oplog slices after a restore](../features/point-in-time-recovery.md#oplog-slices-after-a-restore).

### Recover to a point in time with native oplog replay

!!! warning "Experimental"

    Native point-in-time recovery is experimental. Use it only in test environments and not in production.

On a large replica set, replaying a long oplog window with [`pbm oplog-replay`](oplog-replay.md#oplog-replay-for-storage-level-snapshots) can take a long time, because PBM applies the oplog entries one at a time. Native point-in-time recovery hands that work to MongoDB. During `pbm restore-finish`, PBM loads the oplog slices up to your target time into the oplog of the restored nodes, and `mongod` replays them with its own oplog applier when it starts. You get the snapshot restore and the point-in-time recovery in a single run, with no separate `pbm oplog-replay` step.

#### Before you start

Check that your setup meets these requirements:

* Use PBM 2.18.0 or later. The experimental `--native-pitr` option was introduced in PBM 2.18.0.
* You're restoring a non-sharded replica set from an external backup [made through PBM](backup-external.md). PBM rejects native point-in-time recovery on sharded clusters.
* The backup was taken before your target time.
* [Point-in-time recovery oplog slices](../features/point-in-time-recovery.md#oplog-slicing) cover the whole interval from the backup's `last_write_time` to the target time, with no gaps. Run [`pbm list`](../reference/pbm-commands.md#pbm-list) to check the ranges in the `PITR` section, and [`pbm describe-backup`](describe-backup.md) to find the backup's `last_write_time`.
* Choose a target time in UTC using the `YYYY-MM-DDTHH:MM:SS` format.

#### Restore and replay the oplog

Follow these steps:
{.power-number}

1. Start the external restore and pass the target time to `--native-pitr`:

    ```bash
    pbm restore --external --native-pitr=2026-12-16T10:55:10
    ```

    To specify an operation within a second, use a MongoDB cluster timestamp in `<seconds>,<increment>` format. The `--native-pitr` option is incompatible with `--ts` and `--exit`. Before the restore starts, PBM checks that the oplog slices reach the target time and stops with an error if they don't.

    !!! note

        The `--native-pitr` flag doesn't appear in the `pbm restore --help` output.

2. Copy the snapshot data to every node of the replica set, as described in [Restore from a backup made through PBM](#restore-from-a-backup-made-through-pbm).
3. Finish the restore:

    ```bash
    pbm restore-finish '<restore_name>' -c '/path/to/pbm-config.yaml'
    ```

    This is where the replay happens. PBM prepares the data, loads the oplog slices, and `mongod` replays them up to the target time. If the target time isn't later than the backup's `last_write_time`, the restore fails at this step.

4. Optional. Track the restore with [`pbm describe-restore`](../reference/pbm-commands.md#pbm-describe-restore).
5. Complete the [post-restore steps](#post-restore-steps). Skip step 4, since the oplog is already replayed, and step 5, which applies only to sharded clusters.

### Restore from a backup made outside PBM

!!! Warning

    This feature is experimental.
    
!!! important

    For external backups made through PBM, PBM performs compatibility checks for the backup and the target cluster. If you restore a backup made without PBM, it cannot ensure that the backup was made properly and in a consistent manner. Therefore, the backup compatibility is your responsibility.

To restore an external backup made without PBM, you need to specify the following for the `pbm restore` command:

* a path to the configuration file of the `mongod` node on the source cluster from where the backup was made. This is the configuration file that PBM will use during the restore. It should contain the [storage options :octicons-link-external-16:](https://www.mongodb.com/docs/manual/reference/configuration-options/#storage-options) per replica set name, for example:

   ```yaml
   rs1:
       storage:
           directoryPerDB: true
   rs2:
       storage:
           directoryPerDB: true
   ```

   To restore data that was encrypted at rest, make sure data-at-rest encryption settings on the source and target clusters are the same. 

* a timestamp to restore to

To restore from a backup, do the following:
{.power-number}

1. Start a restore

    ```bash
    pbm restore --external -c </path/to/mongod.conf> --ts 
    ```

    !!! admonition "Version added: [2.14.0](../release-notes/2.14.0.md)"
        Before a restore operation is executed you have to confirm the action (to bypass it, add the `-y` or `--yes` flag).

    If the path to the source cluster `mongod.conf` is undefined, PBM tries to retrieve the required configuration options from the `mongod.conf` of the target cluster.    

    If the timestamp to restore to is undefined, PBM looks into the actual data during the restore and defines the most recent common cluster time across all shards. PBM restores the database up to this time.

2. Next, copy the data files. Note that you must copy the data **to every data-bearing node of your cluster / replica set**.

3. Complete the restore by running:

    ```bash
    pbm restore-finish <restore_name> -c </path/to/pbm-config.yaml>
    ```    

    At this stage, Percona Backup for MongoDB prepares the data for the cluster / replica set start and ensures its consistency. 

    !!! note

        If you use a filesystem as the remote backup storage, both `pbm-agent` and `pbm` CLI must have the same permissions to it. To achieve this, run the `pbm restore-finish` command as the `mongod` user:

        ```bash
        sudo -u mongod -s pbm restore-finish <restore_name> -c </path/to/pbm-config.yaml> --mongodb-uri=MONGODB_URI
        ```

4. Don't forget to complete the [post-restore steps](#post-restore-steps).

## Useful links 

* [View restore progress](../usage/restore-progress.md)




  



