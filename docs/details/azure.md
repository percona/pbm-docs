# Azure Blob storage

!!! admonition "Version added: [1.5.0](../release-notes/1.5.0.md)"

Companies with Microsoft-based infrastructure can set up Percona Backup for MongoDB with less administrative efforts by using [Microsoft Azure Blob Storage :octicons-link-external-16:](https://docs.microsoft.com/en-us/azure/storage/blobs/storage-blobs-introduction) as the remote backup storage.
 
## Create a blob storage

You can create a blob storage either via the Azure Portal web interface or using the Azure CLI.

For either method you need a storage account.

=== "Azure Portal"

    1. Sign in to Azure Portal
    2. On the Home page, select **Storage accounts**.
    3. Click **Create** from the toolbar and use the wizard to create a storage account.
    4. After the storage account is created, select it from the list.
    5. In the left menu, select **Data storage** -> **Containers**.
    6. Click **+ Container** to create a new container.
    7. Enter a name for the container and select **Private** as the access level.
    8. Click **Create** to create the container.

=== "Azure CLI"

    1. Install the [Azure CLI :octicons-link-external-16:](https://docs.microsoft.com/en-us/cli/azure/install-azure-cli). After the installation, the `az` is available for you.
    2. Sign in to Azure CLI:

        ```bash
        az login
        ```

    3. Create a Resource group if it's not created for you:

        ```bash
        az group create --name <your-resource-group> --location <your-location>
        ```

        For the list of available locations, run:

        ```bash
        az account list-locations
        ```

    4. Create a storage account:

        ```bash
        az storage account create --name <storage-account-name> --resource-group <your-resource-group> --location <your-location> --sku Standard_LRS
        ```

    4. Create a blob container:

        ```bash
        az storage container create --account-name <storage-account-name> --name <your-container>  --public-access off
        ```

        ??? example "Expected output"

            ```{.json .no-copy}
            {
              "created": true
            }
            ```

After the bucket is created, apply the proper [permissions for PBM to use the bucket](storage-configuration.md#permissions-setup).

## Configuration example

This example uses a storage account key. For identity-based authentication, see [Authenticate with an Azure identity](#authenticate-with-an-azure-identity).

You can find [the configuration file template :octicons-link-external-16:](https://github.com/percona/percona-backup-mongodb/blob/v{{release}}/packaging/conf/pbm-conf-reference.yml) and uncomment the required fields.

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

For the description of configuration options, see [Configuration file options](../reference/configuration-options.md).

## Authenticate with an Azure identity

Starting with PBM 2.18.0, `pbm-agent` can access Azure Blob Storage through Microsoft Entra ID without a storage account key. On an Azure VM, use the VM's system-assigned managed identity. On Azure Kubernetes Service (AKS), use Microsoft Entra Workload ID to authenticate a Kubernetes service account.

Before you start, [create a private blob container](#create-a-blob-storage). Make sure you can configure the Azure identity and assign a role on the container. Set up identity access for every `pbm-agent` that uses the backup storage.

### Set up an Azure VM

1. [Enable the system-assigned managed identity :octicons-link-external-16:](https://learn.microsoft.com/en-us/entra/identity/managed-identities-azure-resources/how-to-configure-managed-identities?pivots=qs-configure-portal-linux-vm#enable-system-assigned-managed-identity-on-an-existing-azure-vm) on each VM that runs `pbm-agent`.
2. On the backup container, [assign the **Storage Blob Data Contributor** role :octicons-link-external-16:](https://learn.microsoft.com/en-us/azure/storage/blobs/assign-azure-role-data-access) to each VM's system-assigned identity.
3. Set `AZURE_TOKEN_CREDENTIALS=ManagedIdentityCredential` in the `pbm-agent` process environment. If you run the agent as a systemd service, use `sudo systemctl edit pbm-agent` and add this drop-in:

    ```ini
    [Service]
    Environment="AZURE_TOKEN_CREDENTIALS=ManagedIdentityCredential"
    ```

4. Restart the agent so it picks up the environment change. For a systemd service, run `sudo systemctl restart pbm-agent`.
5. [Apply the PBM storage configuration](#configure-pbm-and-verify-access).

### Set up Azure Kubernetes Service (AKS)

These steps apply to deployments where you manage the pod template and PBM configuration directly.

1. Follow the [Microsoft Entra Workload ID setup guide :octicons-link-external-16:](https://learn.microsoft.com/en-us/azure/aks/workload-identity-deploy-cluster) to enable the AKS cluster's OIDC issuer and workload identity, create a user-assigned managed identity, and create a Kubernetes service account in the namespace where `pbm-agent` runs. Annotate the service account with `azure.workload.identity/client-id` set to the managed identity's **client ID**.
2. Create a federated identity credential on the managed identity. Use the cluster's OIDC issuer URL, `system:serviceaccount:<namespace>:<service-account>` as the subject, and `api://AzureADTokenExchange` as the audience. The namespace and service account name must match the ones used by the agent pods.
3. On the backup container, [assign the **Storage Blob Data Contributor** role :octicons-link-external-16:](https://learn.microsoft.com/en-us/azure/storage/blobs/assign-azure-role-data-access) to the user-assigned managed identity.
4. Update the pod template so the pods use the federated service account, opt in to workload identity, and select the workload identity credential in the `pbm-agent` container. Merge this fragment into the existing pod template and keep the other container settings:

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

    If your agent container has a different name, use that name in the template.

5. Roll out the updated pods. The workload identity webhook injects `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, and `AZURE_FEDERATED_TOKEN_FILE` into the new pods and mounts the projected service account token.
6. [Apply the PBM storage configuration](#configure-pbm-and-verify-access).

### Configure PBM and verify access

1. Add the Azure storage settings to your PBM configuration file. Replace the placeholders with your storage account and container names. Set `workloadIdentity: true` and omit `credentials.key` for both Azure VMs and AKS.

    ```yaml
    storage:
      type: azure
      azure:
        account: <your-storage-account>
        container: <your-container>
        credentials:
          workloadIdentity: true
    ```

    PBM derives the default Blob service URL from `account`. To supply the service URL explicitly, set `endpointUrl`. You can omit `account` when `endpointUrl` is set. Specify the container name separately in `container`.

2. [Apply the configuration file](../reference/config.md) using the `pbm` CLI:

    ```bash
    pbm config --file pbm_config.yaml
    ```

3. When `pbm status` shows that the storage is ready, run a logical backup to confirm that PBM can write to the container:

    ```bash
    pbm backup --type=logical --wait
    ```

    Check that the backup completes and that PBM reports the expected Azure storage location. If access fails, check the agent logs, confirm that the correct identity has **Storage Blob Data Contributor** on the container, and allow time for the Azure role assignment to take effect. On AKS, confirm that the newly created pods use the federated service account and received the workload identity environment variables.


## Upload retries 

You can set up the number of attempts for Percona Backup for MongoDB to upload data to Microsoft Azure storage as well as the min and max time to wait for the next retry. Set the options `storage.azure.retryer.numMaxRetries`, `storage.azure.retryer.minRetryDelay` and `storage.azure.retryer.maxRetryDelay` in Percona Backup for MongoDB configuration.

```yaml
retryer:
  numMaxRetries: 3
  minRetryDelay: 800ms
  maxRetryDelay: 60s
```

This upload retry increases the chances of data upload completion in cases of unstable connection.
