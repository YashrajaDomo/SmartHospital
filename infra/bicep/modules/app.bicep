// One Container App: user-assigned identity, ACR pull by identity, Key Vault secret references,
// health probes, HTTP scale rule. Secrets come only from Key Vault.
param name string
param location string
param tags object
param caeId string
param acrServer string
param image string
param identityId string
@description('Client id of the identity (informational output)')
param identityClientId string
param kvUri string
param secretNames array
param env array
param external bool = false
param minReplicas int = 1
param maxReplicas int = 2
param cpu string = '0.25'
param memory string = '0.5Gi'

resource app 'Microsoft.App/containerApps@2024-03-01' = {
  name: name
  location: location
  tags: tags
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${identityId}': {} } }
  properties: {
    managedEnvironmentId: caeId
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: { external: external, targetPort: 8000, transport: 'auto', allowInsecure: !external }
      registries: [ { server: acrServer, identity: identityId } ]
      secrets: [for s in secretNames: { name: s, keyVaultUrl: '${kvUri}${s}', identity: identityId }]
    }
    template: {
      containers: [
        {
          name: 'app'
          image: image
          env: env
          resources: { cpu: json(cpu), memory: memory }
          probes: [
            { type: 'Liveness', httpGet: { path: '/health', port: 8000 }, periodSeconds: 30, failureThreshold: 3 }
            { type: 'Readiness', httpGet: { path: '/ready', port: 8000 }, periodSeconds: 15, failureThreshold: 3, initialDelaySeconds: 5 }
            { type: 'Startup', httpGet: { path: '/health', port: 8000 }, periodSeconds: 5, failureThreshold: 30 }
          ]
        }
      ]
      scale: {
        minReplicas: minReplicas
        maxReplicas: maxReplicas
        rules: [ { name: 'http', http: { metadata: { concurrentRequests: '30' } } } ]
      }
    }
  }
}

output fqdn string = app.properties.configuration.ingress.fqdn
output clientId string = identityClientId
