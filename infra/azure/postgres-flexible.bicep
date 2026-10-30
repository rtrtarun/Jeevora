// Azure Database for PostgreSQL flexible server for Jeevora (plan item P1.11).
// Automated backups with point-in-time restore, geo-redundant copies, private access only, TLS enforced.
// Roles and grants are applied afterwards: infra/postgres/roles.sql, then `jeevora-migrate`.

@description('Server name (globally unique).')
param serverName string

param location string = resourceGroup().location

@description('Administrator login. It is used for setup only; the application uses jeevora_app / jeevora_worker.')
param administratorLogin string = 'jeevora_admin'

@secure()
@description('Administrator password. Pass it from the secret store at deployment time; it is never stored in this repository.')
param administratorPassword string

@description('Subnet delegated to Microsoft.DBforPostgreSQL/flexibleServers. The server has no public endpoint.')
param delegatedSubnetId string

@description('Private DNS zone for the server (privatelink.postgres.database.azure.com or a custom zone).')
param privateDnsZoneId string

@minValue(7)
@maxValue(35)
@description('Point-in-time restore window in days.')
param backupRetentionDays int = 35

@allowed(['Enabled', 'Disabled'])
param geoRedundantBackup string = 'Enabled'

@allowed(['ZoneRedundant', 'SameZone', 'Disabled'])
param highAvailabilityMode string = 'ZoneRedundant'

param skuName string = 'Standard_D2ds_v5'

resource server 'Microsoft.DBforPostgreSQL/flexibleServers@2024-08-01' = {
  name: serverName
  location: location
  sku: {
    name: skuName
    tier: 'GeneralPurpose'
  }
  properties: {
    version: '16'
    administratorLogin: administratorLogin
    administratorLoginPassword: administratorPassword
    storage: {
      storageSizeGB: 64
      autoGrow: 'Enabled'
    }
    backup: {
      backupRetentionDays: backupRetentionDays
      geoRedundantBackup: geoRedundantBackup
    }
    highAvailability: {
      mode: highAvailabilityMode
    }
    network: {
      delegatedSubnetResourceId: delegatedSubnetId
      privateDnsZoneArmResourceId: privateDnsZoneId
      publicNetworkAccess: 'Disabled'
    }
  }
}

resource requireTls 'Microsoft.DBforPostgreSQL/flexibleServers/configurations@2024-08-01' = {
  parent: server
  name: 'require_secure_transport'
  properties: {
    value: 'on'
    source: 'user-override'
  }
}

resource minTls 'Microsoft.DBforPostgreSQL/flexibleServers/configurations@2024-08-01' = {
  parent: server
  name: 'ssl_min_protocol_version'
  properties: {
    value: 'TLSv1.2'
    source: 'user-override'
  }
}

resource database 'Microsoft.DBforPostgreSQL/flexibleServers/databases@2024-08-01' = {
  parent: server
  name: 'jeevora'
  properties: {
    charset: 'UTF8'
    collation: 'en_US.utf8'
  }
}

output serverFqdn string = server.properties.fullyQualifiedDomainName
