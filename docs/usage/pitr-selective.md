# Point-in-time recovery from selected databases and collections

When a bad update hits one collection or someone drops the wrong database, you rarely want to roll back the whole cluster. Selective point-in-time recovery (PITR) lets you bring back only the databases and collections you need. Percona Backup for MongoDB (PBM) restores them from a logical backup and replays their oplog events up to the time you choose. Everything else stays as it is.

!!! admonition "Version added: [2.18.0](../release-notes/2.18.0.md)"

    Selective PITR works on sharded clusters. If the balancer split, merged, or moved chunks of the selected collections during the recovery period, PBM replays those changes as well.

!!! warning "Primary shard changes"

    PBM can't replay a change of a database's primary shard. Whenever you change the primary shard of a database, for example with [`movePrimary` :octicons-link-external-16:](https://www.mongodb.com/docs/manual/reference/command/movePrimary/){:target="_blank"}, take a new logical backup after the change. This also applies if you drop a database and recreate it on a different primary shard. Use the new backup as the base for recovery to a point after the change.

!!! note "Dropped databases"

    If a database is dropped during the recovery period and you restore only some of its collections, PBM drops only the collections you selected. Other collections in that database stay as they are. To replay the drop of the whole database, restore it with a database pattern such as `--ns='sales.*'`.

## Before you start

Check the following before you run the restore:
{.power-number}

1. Read the [known limitations for selective backups and restores](../features/known-limitations.md#selective-backups-and-restores). Pay attention to multi-collection transactions, since a selective restore can leave related collections out of sync.
2. Run [`pbm list`](../reference/pbm-commands.md#pbm-list). Make sure you have a logical backup to start from and that your recovery time falls within one of the ranges in the `PITR` section. The oplog must be continuous from the backup up to that time.
3. On a sharded cluster, stop the balancer and shut down all `mongos` nodes, as you would for any logical restore. See [Before you start](restore.md#before-you-start) in the logical restore guide.
4. Check [what PBM drops before it restores the selected namespaces](restore-selective.md#data-removed-before-a-selective-restore). If you renamed a collection after the backup, drop the renamed collection first, as described there.

## Choose a base backup

Selective PITR always starts from a logical backup. By default, PBM picks the most recent full backup that finished before the recovery time. If PBM selects a physical backup, the selective restore fails. Use `--base-snapshot` to select a logical backup explicitly in that case or to use a different backup.

With a full logical backup, you can restore any database or collection it contains. To use a selective logical backup, specify it with `--base-snapshot` and restore only namespaces included in that backup.

Whichever backup you choose, the recovery time must be later than that backup.

## Restore selected namespaces

Pass the recovery time and the namespaces to [`pbm restore`](../reference/pbm-commands.md#pbm-restore):

```bash
pbm restore --time='<timestamp>' --ns='<database.collection>'
```

Take the timestamp from a `PITR` range in `pbm list`, in `YYYY-MM-DDTHH:MM:SS` format. To [choose a different base backup](#choose-a-base-backup), add `--base-snapshot='<backup_name>'` with the value from the `NAME` column.

!!! admonition "Version added: [2.14.0](../release-notes/2.14.0.md)"

    PBM asks you to confirm the restore before it starts. To skip the prompt, add `-y` or `--yes`.

### Restore a single collection

Say a faulty update reached `sales.orders` at 14:32 on December 11, and you want the collection back as it was a minute earlier:

```bash
pbm restore --time="2026-12-11T14:31:00" --ns=sales.orders
```

### Restore several databases and collections

List the namespaces separated by commas. To include every collection in a database, use `<database>.*`. Quote the value so your shell doesn't expand the asterisk.

```bash
pbm restore --base-snapshot=2026-12-10T22:00:05Z --time="2026-12-11T14:31:00" \
    --ns="sales.orders,sales.customers,inventory.*"
```

You can restore several namespaces from a full backup, or from a selective backup that includes all of them.

### Restore a database with its users and roles

Specify the whole database and add `--with-users-and-roles`:

```bash
pbm restore --base-snapshot=2026-12-10T22:00:05Z --time="2026-12-11T14:31:00" \
    --ns="sales.*" --with-users-and-roles
```

!!! note

    The flag restores only users and roles defined in that database, not the ones defined at the cluster level. It also overwrites existing definitions in the target database. Read the [warnings in the selective restore guide](restore-selective.md#restore-a-database-with-users-and-roles) before you use it.

To follow the restore while it runs, see [View restore progress](restore-progress.md).

## Post-restore steps

When the restore finishes, complete the following steps:
{.power-number}

1. On a sharded cluster, start the balancer and all `mongos` nodes so they reload the sharding metadata.
2. Make a fresh backup. The restore changes the oplog timeline, so oplog slices made after the recovery time are no longer valid.
3. Re-enable point-in-time recovery to resume saving oplog slices.

For the commands, see [Post-restore steps](pitr-tutorial.md#post-restore-steps) in the point-in-time recovery guide.

## Useful links

* [Point-in-time recovery overview](../features/point-in-time-recovery.md)
* [Make a selective logical backup](backup-selective.md)
* [Make a selective restore from a logical backup](restore-selective.md)
