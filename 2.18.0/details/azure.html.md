> For the complete documentation index, see [llms.txt](https://docs.percona.com/percona-backup-mongodb/2.18.0/llms.txt).

# Azure Blob storage

Version added: [1.5.0](https://docs.percona.com/percona-backup-mongodb/2.18.0/release-notes/1.5.0.md)

Companies with Microsoft-based infrastructure can set up Percona Backup for MongoDB with less administrative efforts by using [Microsoft Azure Blob Storage](https://docs.microsoft.com/en-us/azure/storage/blobs/storage-blobs-introduction) as the remote backup storage.

## Create a blob storage

You can create a blob storage either via the Azure Portal web interface or using the Azure CLI.

For either method you need a storage account.

**Azure Portal**

1. Sign in to Azure Portal
1. On the Home page, select **Storage accounts**.
1. Click **Create** from the toolbar and use the wizard to create a storage account.
1. After the storage account is created, select it from the list.
1. In the left menu, select **Data storage** -> **Containers**.
1. Click **+ Container** to create a new container.
1. Enter a name for the container and select **Private** as the access level.
1. Click **Create** to create the container.

**Azure CLI**

1. Install the [Azure CLI](https://docs.microsoft.com/en-us/cli/azure/install-azure-cli) . After the installation, the `az` is available for you.

1. Sign in to Azure CLI:

   ```bash
   az login
   ```

1. Create a Resource group if it’s not created for you:

   ```bash
   az group create --name <your-resource-group> --location <your-location>
   ```

   For the list of available locations, run:

   ```bash
   az account list-locations
   ```

1. Create a storage account:

   ```bash
   az storage account create --name <storage-account-name> --resource-group <your-resource-group> --location <your-location> --sku Standard_LRS
   ```

1. Create a blob container:

   ```bash
   az storage container create --account-name <storage-account-name> --name <your-container>  --public-access off
   ```

   Expected output

   ```json
   {
     "created": true
   }
   ```

After the bucket is created, apply the proper [permissions for PBM to use the bucket](https://docs.percona.com/percona-backup-mongodb/2.18.0/details/storage-configuration.md#permissions-setup).

## Configuration example

This example uses a storage account key. To authenticate without a key, see [Authenticate with an Azure identity](#authenticate-with-an-azure-identity).

You can find [the configuration file template](https://github.com/percona/percona-backup-mongodb/blob/v2.18.0/packaging/conf/pbm-conf-reference.yml) and uncomment the required fields.

```yaml
storage:
  type: azure
  azure:
    account: <your-storage-account>
    container: <your-container>
    prefix: pbm
    credentials:
      key: <your-access-key>
```

For the description of configuration options, see [Configuration file options](https://docs.percona.com/percona-backup-mongodb/2.18.0/reference/configuration-options.md).

## Authenticate with an Azure identity

You don’t have to keep a storage account key in the PBM configuration. `pbm-agent` can sign in to Azure Blob Storage through Microsoft Entra ID, using an identity that Azure manages. Which identity you use depends on where the agent runs:

- On an Azure VM, use the VM’s system-assigned managed identity.
- On Azure Kubernetes Service (AKS), use Microsoft Entra Workload ID to authenticate a Kubernetes service account.

Both cases use the same PBM option, `storage.azure.credentials.workloadIdentity`.

Before you start, [create a private blob container](#create-a-blob-storage).

Important

Set up the identity for every `pbm-agent` that uses the backup storage, not only for one node.

### Set up an Azure VM

Do these steps on each VM that runs `pbm-agent`.

1. [Enable the system-assigned managed identity](https://learn.microsoft.com/en-us/entra/identity/managed-identities-azure-resources/how-to-configure-managed-identities?pivots=qs-configure-portal-linux-vm#enable-system-assigned-managed-identity-on-an-existing-azure-vm) on the VM.

1. On the backup container, [assign the **Storage Blob Data Contributor** role](https://learn.microsoft.com/en-us/azure/storage/blobs/assign-azure-role-data-access) to that identity.

1. Tell `pbm-agent` to use the managed identity. Add the following line to the agent’s [environment file](https://docs.percona.com/percona-backup-mongodb/2.18.0/install/configure-authentication.md#set-the-mongodb-connection-uri-for-pbm-agent):

   ```text
   AZURE_TOKEN_CREDENTIALS=ManagedIdentityCredential
   ```

   The file is `/etc/default/pbm-agent` on Debian and Ubuntu, and `/etc/sysconfig/pbm-agent` on Red Hat Enterprise Linux and derivatives. If you start the agent another way, set the variable in the environment of the `pbm-agent` process.

1. Restart the agent so that it picks up the change:

   ```bash
   sudo systemctl restart pbm-agent
   ```

1. [Configure PBM and verify access](#configure-pbm-and-verify-access).

### Set up Azure Kubernetes Service (AKS)

These steps apply when you manage the pod template and the PBM configuration yourself.

1. Follow the Microsoft guide to [deploy and configure workload identity on an AKS cluster](https://learn.microsoft.com/en-us/azure/aks/workload-identity-deploy-cluster) . When you finish, you have a user-assigned managed identity and a Kubernetes service account that is federated with it.

   Create the service account in the namespace where `pbm-agent` runs. The federated credential must use the same namespace and service account name as the agent pods.

1. On the backup container, [assign the **Storage Blob Data Contributor** role](https://learn.microsoft.com/en-us/azure/storage/blobs/assign-azure-role-data-access) to the user-assigned managed identity.

1. Update the pod template of the agent pods. Merge the following fragment into your existing template and keep the other settings as they are:

   ```yaml
   metadata:
     labels:
       azure.workload.identity/use: "true"
   spec:
     serviceAccountName: <service-account>
     containers:
       - name: pbm-agent
         env:
           - name: AZURE_TOKEN_CREDENTIALS
             value: WorkloadIdentityCredential
   ```

   The label opts the pods in to workload identity, `serviceAccountName` points to the federated service account, and the environment variable tells `pbm-agent` to use the workload identity. If your agent container has a different name, use that name.

1. Roll out the updated pods. The workload identity webhook adds `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, and `AZURE_FEDERATED_TOKEN_FILE` to the new pods, so you don’t set them yourself.

1. [Configure PBM and verify access](#configure-pbm-and-verify-access).

### Configure PBM and verify access

The PBM configuration is the same for Azure VMs and AKS.

1. In your PBM configuration file, set `workloadIdentity` to `true` and leave out `credentials.key`. Replace the placeholders with your storage account and container names:

   ```yaml
   storage:
     type: azure
     azure:
       account: <your-storage-account>
       container: <your-container>
       credentials:
         workloadIdentity: true
   ```

   PBM builds the Blob service URL from `account`. If you connect through a different URL, for example a private endpoint, set [`endpointUrl`](https://docs.percona.com/percona-backup-mongodb/2.18.0/reference/configuration-options.md#storageazureendpointurl). With `endpointUrl` set, you can omit `account`. The container name always goes in `container`.

1. [Apply the configuration file](https://docs.percona.com/percona-backup-mongodb/2.18.0/reference/config.md):

   ```bash
   pbm config --file pbm_config.yaml --wait
   ```

1. Run a logical backup to confirm that PBM can write to the container:

   ```bash
   pbm backup --type=logical --wait
   ```

   Sample output

   ```text
   Starting backup "2026-12-14T12:15:08Z"....
   Waiting for '2026-12-14T12:15:08Z' backup.... done
   Backup "2026-12-14T12:15:08Z" saved to remote store (path: "https://<your-storage-account>.blob.core.windows.net/<your-container>")
   ```

If the backup fails

- Check the [`pbm-agent` logs](https://docs.percona.com/percona-backup-mongodb/2.18.0/usage/logs.md).
- Confirm that the correct identity has the **Storage Blob Data Contributor** role on the container. A new role assignment can take some time to take effect.
- On AKS, confirm that the new pods use the federated service account and have the workload identity environment variables.

## Upload retries

You can set up the number of attempts for Percona Backup for MongoDB to upload data to Microsoft Azure storage as well as the min and max time to wait for the next retry. Set the options `storage.azure.retryer.numMaxRetries`, `storage.azure.retryer.minRetryDelay` and `storage.azure.retryer.maxRetryDelay` in Percona Backup for MongoDB configuration.

```yaml
retryer:
  numMaxRetries: 3
  minRetryDelay: 800ms
  maxRetryDelay: 60s
```

This upload retry increases the chances of data upload completion in cases of unstable connection.
