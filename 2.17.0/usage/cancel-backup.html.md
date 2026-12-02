> For the complete documentation index, see [llms.txt](https://docs.percona.com/percona-backup-mongodb/2.17.0/llms.txt).

# Cancel a backup

You can cancel a running backup if, for example, you want to do another maintenance of a server and don’t want to wait for the large backup to finish first.

To cancel the backup, use the [`pbm cancel-backup`](https://docs.percona.com/percona-backup-mongodb/2.17.0/reference/pbm-commands.md#pbm-cancel-backup) command.

```bash
pbm cancel-backup
Backup cancellation has started
```

After the command execution, the backup is marked as canceled in the [pbm status](https://docs.percona.com/percona-backup-mongodb/2.17.0/troubleshoot/status.md) output:

```bash
pbm status
```

**Output**:

```text
2020-04-30T18:05:26Z  Canceled at 2020-04-30T18:05:37Z
```
