# kon-cloud-backend

From: https://learn.microsoft.com/en-us/azure/azure-functions/functions-add-output-binding-azure-sql-vs-code?pivots=programming-language-python

## Setup

### Infrastructure

Create the resource group:

```shell
az group create --name rg-kon-prod --location italynorth
```

Create the resources:

```shell
az deployment group create \
	--resource-group rg-kon-prod \
	--template-file infra/main.bicep \
	--parameters projectName=kon
```

### Database

- Add your IP address to the firewall of the sqlserver.
- Execute the query `init.sql` on the Azure sqldb.