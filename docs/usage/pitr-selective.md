# Point-in-time recovery from selected databases and collections

Use selective point-in-time recovery (PITR) to restore specific databases or collections from a logical backup. Starting in PBM 2.18.0, you can also use this procedure on sharded clusters. PBM replays chunk splits, merges, and moves for the selected collections up to the recovery time.

## Before you start

!!! important "Sharded cluster versions"

    Use this procedure with sharded clusters running Percona Server for MongoDB 7.0 or 8.0. Selective PITR on sharded Percona Server for MongoDB 9.0 clusters requires further validation.

1. Check the [known limitations for selective backups and restores](../features/known-limitations.md#selective-backups-and-restores).
2. Run `pbm list` to identify a logical backup and a recovery time. You need continuous oplog coverage from the backup to that time.
3. On a sharded cluster, check whether the primary shard of any database you want to restore changed between the base backup and the recovery time. If it did, use a new logical backup taken after the change and choose a recovery time after that backup.

## Restore the specified database or collection to a designated point in time

Run `pbm restore` with the base snapshot, recovery time, and namespace:

```bash
pbm restore --base-snapshot '<backup-name>' --time '<timestamp>' \
    --ns 'sales.orders'
```

Replace `<backup-name>` and `<timestamp>` with values from `pbm list`. With a full logical backup, you can specify several namespaces as a comma-separated list. To include all collections in a database, use a quoted pattern such as `'sales.*'`.

To use a selective logical backup, specify it with `--base-snapshot`. PBM can restore only the namespaces included in that backup. If you omit `--base-snapshot`, PBM selects the most recent full backup that precedes the recovery time. Specify a logical backup explicitly if that backup is physical.

To restore a database along with its users and roles, use a database wildcard and add `--with-users-and-roles`:

```bash
pbm restore --time '<timestamp>' --ns 'sales.*' --with-users-and-roles
```

!!! admonition "Version added: [2.14.0](../release-notes/2.14.0.md)"

    Confirm the restore when prompted. To skip confirmation, add `-y` or `--yes`.

For information about monitoring the restore, see [View restore progress](restore-progress.md).
