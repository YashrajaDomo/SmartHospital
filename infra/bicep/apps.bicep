// Smart Hospital - workloads on Azure Container Apps (Consumption).
// 10 business services + API gateway (external ingress, serves the web UI) + 8 agent apps (one image,
// AGENT_NAME selects the agent). Every app runs as its own user-assigned managed identity; all secrets are
// Key Vault references resolved by that identity - nothing secret is in this file or in app settings.
targetScope = 'resourceGroup'

@description('Region of the Container Apps environment (eastus2)')
param location string = 'eastus2'
param prefix string = 'smarthosp'
@description('Suffix produced by foundation.bicep')
param suffix string
param imageTag string = 'v1'
@description('Foundry Agent Service agent id for the billing agent (empty = self-hosted path)')
param foundryAgentId string = ''
@description('Daily LLM token budget per agent replica')
param dailyTokenBudget int = 400000

param egEndpoint string
param aiEndpoint string
param aiProjectEndpoint string
param searchEndpoint string
param storageName string

var tags = { project: 'smart-hospital', environment: 'dev', data: 'synthetic-only' }
resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = { name: 'acr${prefix}${suffix}' }
resource cae 'Microsoft.App/managedEnvironments@2024-03-01' existing = { name: 'cae-${prefix}-${suffix}' }
resource law 'Microsoft.OperationalInsights/workspaces@2023-09-01' existing = { name: 'law-${prefix}-${suffix}' }
var kvUri = 'https://kv-${prefix}-${suffix}${environment().suffixes.keyvaultDns}/secrets/'

// name, image, database (''=none), event consumer (needs min 1 replica), extra env, extra secrets
var services = [
  { name: 'identity', db: 'identity', consumer: false, secrets: [ 'jwt-private-key', 'demo-user-password' ] }
  { name: 'patient', db: 'patient', consumer: false, secrets: [] }
  { name: 'doctor-staff', db: 'doctor-staff', consumer: true, secrets: [] }
  { name: 'appointment', db: 'appointment', consumer: false, secrets: [] }
  { name: 'emr', db: 'emr', consumer: true, secrets: [] }
  { name: 'lab', db: 'lab', consumer: true, secrets: [] }
  { name: 'pharmacy', db: 'pharmacy', consumer: true, secrets: [] }
  { name: 'billing', db: 'billing', consumer: true, secrets: [] }
  { name: 'bed-ward', db: 'bed-ward', consumer: false, secrets: [] }
  { name: 'notification', db: 'notification', consumer: true, secrets: [ 'alert-webhook-token' ] }
]
var agents = [
  { name: 'orchestrator', db: 'agents', consumer: true }
  { name: 'concierge', db: '', consumer: false }
  { name: 'triage', db: '', consumer: false }
  { name: 'clinical-docs', db: '', consumer: false }
  { name: 'lab-results', db: 'agent-lab-results', consumer: true }
  { name: 'pharmacy-safety', db: 'agent-pharmacy-safety', consumer: true }
  { name: 'billing-insurance', db: '', consumer: false }
  { name: 'operations', db: 'agent-operations', consumer: true }
]
var allNames = concat(map(services, s => s.name), map(agents, a => a.name))
var urls = [for n in allNames: { name: '${toUpper(replace(n, '-', '_'))}_URL', value: 'http://sh-${n}' }]
var common = concat(urls, [
  { name: 'ENVIRONMENT', value: 'azure' }
  { name: 'BUS_BACKEND', value: 'eventgrid' }
  { name: 'EVENTGRID_ENDPOINT', value: egEndpoint }
  { name: 'JWT_PUBLIC_KEY_URL', value: 'http://sh-identity/.well-known/jwks.json' }
  { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', secretRef: 'appinsights-cs' }
  { name: 'PATIENT_REF_HMAC_KEY', secretRef: 'patient-ref-hmac-key' }
  { name: 'SERVICE_ACCOUNT_PASSWORD', secretRef: 'service-account-password' }
  { name: 'DB_POOL_SIZE', value: '3' }
])
var aiEnv = [
  { name: 'AOAI_ENDPOINT', value: aiEndpoint }
  { name: 'CHAT_DEPLOYMENT', value: 'chat' }
  { name: 'EMBED_DEPLOYMENT', value: 'embed' }
  { name: 'SEARCH_ENDPOINT', value: searchEndpoint }
  { name: 'SEARCH_INDEX', value: 'kb' }
  { name: 'FOUNDRY_PROJECT_ENDPOINT', value: aiProjectEndpoint }
  { name: 'FOUNDRY_AGENT_ID', value: foundryAgentId }
  { name: 'LOG_ANALYTICS_WORKSPACE_ID', value: law.properties.customerId }
  { name: 'MAX_TOKENS_PER_REQUEST', value: '1500' }
  { name: 'DAILY_TOKEN_BUDGET', value: string(dailyTokenBudget) }
  { name: 'APPROVAL_TIMEOUT_MIN', value: '120' }
]
var baseSecrets = [ 'appinsights-cs', 'patient-ref-hmac-key', 'service-account-password' ]

resource ids 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = [for n in allNames: { name: 'id-${prefix}-${n}' }]
resource gwId 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = { name: 'id-${prefix}-gateway' }

module svcApps 'modules/app.bicep' = [for (s, i) in services: {
  name: 'app-${s.name}'
  params: {
    name: 'sh-${s.name}', location: location, tags: tags, caeId: cae.id, acrServer: acr.properties.loginServer
    image: '${acr.properties.loginServer}/${s.name}:${imageTag}', identityId: ids[i].id, identityClientId: ids[i].properties.clientId
    kvUri: kvUri, external: false, minReplicas: 1
    secretNames: concat(baseSecrets, s.secrets, [ 'db-url-${s.db}' ])
    env: concat(common, [
      { name: 'SERVICE_NAME', value: '${s.name}-service' }
      { name: 'SUBSCRIPTION_NAME', value: s.name }
      { name: 'DATABASE_URL', secretRef: 'db-url-${s.db}' }
      { name: 'AZURE_CLIENT_ID', value: ids[i].properties.clientId }
    ], s.name == 'identity' ? [ { name: 'JWT_PRIVATE_KEY', secretRef: 'jwt-private-key' }, { name: 'DEMO_USER_PASSWORD', secretRef: 'demo-user-password' } ] : [],
       s.name == 'notification' ? [ { name: 'ALERT_WEBHOOK_TOKEN', secretRef: 'alert-webhook-token' } ] : [],
       s.name == 'billing' ? [ { name: 'STORAGE_ACCOUNT', value: storageName } ] : [])
  }
}]

module agentApps 'modules/app.bicep' = [for (a, i) in agents: {
  name: 'app-${a.name}'
  params: {
    name: 'sh-${a.name}', location: location, tags: tags, caeId: cae.id, acrServer: acr.properties.loginServer
    image: '${acr.properties.loginServer}/agents:${imageTag}', identityId: ids[length(services) + i].id
    identityClientId: ids[length(services) + i].properties.clientId, kvUri: kvUri, external: false
    minReplicas: 1  // agents stay warm: a cold start made A2A calls fail with 503 (found by the Azure e2e)
    secretNames: concat(baseSecrets, empty(a.db) ? [] : [ 'db-url-${a.db}' ])
    env: concat(common, aiEnv, [
      { name: 'AGENT_NAME', value: a.name }
      { name: 'SERVICE_NAME', value: '${a.name}-agent' }
      { name: 'SUBSCRIPTION_NAME', value: a.name }
      { name: 'AZURE_CLIENT_ID', value: ids[length(services) + i].properties.clientId }
    ], empty(a.db) ? [] : [ { name: 'DATABASE_URL', secretRef: 'db-url-${a.db}' } ])
  }
}]

module gateway 'modules/app.bicep' = {
  name: 'app-gateway'
  params: {
    name: 'sh-gateway', location: location, tags: tags, caeId: cae.id, acrServer: acr.properties.loginServer
    image: '${acr.properties.loginServer}/gateway:${imageTag}', identityId: gwId.id, identityClientId: gwId.properties.clientId
    kvUri: kvUri, external: true, minReplicas: 1, maxReplicas: 3
    secretNames: baseSecrets
    env: concat(common, [
      { name: 'SERVICE_NAME', value: 'api-gateway' }
      { name: 'AZURE_CLIENT_ID', value: gwId.properties.clientId }
      { name: 'RATE_LIMIT_PER_MIN', value: '300' }
    ])
  }
}

output gatewayUrl string = 'https://${gateway.outputs.fqdn}'
