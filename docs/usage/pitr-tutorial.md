# Point-in-time restore from logical backups

--8<-- "pitr-preparation.md"


If your backup includes time series collections, refer to [Restore time series collections](restore.md#restore-time-series-collections) before you start. Collections with expiration need extra steps.

!!! warning

    A full point-in-time restore from a logical backup drops all databases on the destination except `admin`, `config` and `local`. PBM then restores the backup and replays the oplog. See [Data removed before a full logical restore](restore.md#data-removed-before-a-full-logical-restore) for details.

## Procedure

Run [`pbm restore`](../reference/pbm-commands.md#pbm-restore) and specify the timestamp from the valid range:    

```bash
pbm restore --time="2022-12-14T14:27:04"
```    

!!! admonition "Version added: [2.14.0](../release-notes/2.14.0.md)"
    Before a restore operation is executed you have to confirm the action (to bypass it, add the `-y` or `--yes` flag).
      
The timestamp you specify for the restore must be within the time ranges in the PITR section of `pbm list` output. Percona Backup for MongoDB automatically selects the most recent backup among logical, physical and incremental in relation to the specified timestamp and uses that as the base for the restore.    

To illustrate this behavior, let’s use the following `pbm list` output as the example.     

```{.text .no-copy}
$ pbm list    

  2025-03-04T13:00:58Z [restore_to_time: 2025-03-04T13:01:23]
  2025-03-05T13:00:47Z [restore_to_time: 2025-03-05T13:01:11]
  2025-03-06T08:02:44Z [restore_to_time: 2025-03-06T08:03:09]
  2025-03-06T08:03:43Z [restore_to_time: 2025-03-06T08:04:08]
  2025-03-06T08:18:17Z [restore_to_time: 2025-03-06T08:18:41] 

PITR <off>:
  2025-03-04T13:01:24 - 2025-03-05T13:00:11
  2025-03-06T08:03:10 - 2025-03-06T08:18:29
  2025-03-06T08:18:42 - 2025-03-06T08:33:09
```    

For timestamp `2025-03-06T08:10:10`, the most recent eligible snapshot in this example is `2025-03-06T08:03:43Z [restore_to_time: 2025-03-06T08:04:08]`.

If you [select a backup snapshot with `--base-snapshot`](#select-a-backup-snapshot-for-the-restore), the target time must be later than that backup's `restore_to_time`. If the cluster has been restored before, check that the backup and the slices come from the [history you want to recover](../features/point-in-time-recovery.md#oplog-slices-after-a-restore).

!!! admonition "See also"    

    [Restore a backup](restore.md)    

### Post-restore steps    

After the restore is complete, do the following:

1. Make a fresh backup of the restored cluster and wait for it to complete:

    ```bash
    pbm backup --wait
    ```    

2. Re-enable point-in-time recovery to resume saving oplog slices:    

    ```bash
    pbm config --set pitr.enabled=true
    ```

## Select a backup snapshot for the restore

You can recover your database to the specific point in time using any backup snapshot, and not only the most recent one. Run the `pbm restore` command with the `--base-snapshot=<backup_name>` flag where you specify the desired backup snapshot.

PBM needs continuous oplog slices from the selected backup's `restore_to_time` up to the target time. A backup you make after a restore doesn't fill a gap in the slices before that backup.

## Useful links

* [Restore a backup](restore.md)
* [Replay oplog from arbitrary start time](oplog-replay.md)


