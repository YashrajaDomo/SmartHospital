// Observability: 6 workbooks (from monitoring/queries via monitoring/build_workbooks.py), SLO-based log alerts,
// action group (on-call email + webhook into the notification service), availability test, monthly budget.
targetScope = 'resourceGroup'

param location string = 'eastus2'
param prefix string = 'smarthosp'
param suffix string
param gatewayUrl string
@description('On-call email for alerts and budget')
param oncallEmail string
@secure()
@description('Webhook token (from Key Vault secret alert-webhook-token)')
param webhookToken string
param monthlyBudgetUsd int = 60
param budgetStartDate string = '2026-12-01'

var tags = { project: 'smart-hospital', environment: 'dev', data: 'synthetic-only' }
resource law 'Microsoft.OperationalInsights/workspaces@2023-09-01' existing = { name: 'law-${prefix}-${suffix}' }
resource appi 'Microsoft.Insights/components@2020-02-02' existing = { name: 'appi-${prefix}-${suffix}' }

var workbooks = [
  { key: 'd1-platform', title: 'Smart Hospital 1 - Platform health', body: loadTextContent('../../monitoring/workbooks/d1-platform.json') }
  { key: 'd2-api', title: 'Smart Hospital 2 - API performance', body: loadTextContent('../../monitoring/workbooks/d2-api.json') }
  { key: 'd3-clinical', title: 'Smart Hospital 3 - Clinical workflow', body: loadTextContent('../../monitoring/workbooks/d3-clinical.json') }
  { key: 'd4-messaging', title: 'Smart Hospital 4 - Messaging and integration', body: loadTextContent('../../monitoring/workbooks/d4-messaging.json') }
  { key: 'd5-agents', title: 'Smart Hospital 5 - Agent health', body: loadTextContent('../../monitoring/workbooks/d5-agents.json') }
  { key: 'd6-security', title: 'Smart Hospital 6 - Security and privacy', body: loadTextContent('../../monitoring/workbooks/d6-security.json') }
]
resource wb 'Microsoft.Insights/workbooks@2023-06-01' = [for w in workbooks: {
  name: guid(resourceGroup().id, 'sh-workbook', w.key)
  location: location
  tags: tags
  kind: 'shared'
  properties: { displayName: w.title, category: 'workbook', sourceId: law.id, serializedData: w.body }
}]

resource ag 'Microsoft.Insights/actionGroups@2023-01-01' = {
  name: 'ag-${prefix}-oncall'
  location: 'global'
  tags: tags
  properties: {
    groupShortName: 'sh-oncall'
    enabled: true
    emailReceivers: [ { name: 'oncall-email', emailAddress: oncallEmail, useCommonAlertSchema: true } ]
    webhookReceivers: [ { name: 'notification-service', serviceUri: '${gatewayUrl}/api/v1/alerts/webhook?token=${webhookToken}', useCommonAlertSchema: true } ]
  }
}

// SLO-backed alerts. Each description names its runbook section in monitoring/runbook.md.
var alerts = loadJsonContent('../../monitoring/alerts/alert-rules.json')  // single source: monitoring/alerts/
resource rules 'Microsoft.Insights/scheduledQueryRules@2023-03-15-preview' = [for a in alerts: {
  name: 'sh-${a.name}'
  location: location
  tags: tags
  properties: {
    displayName: 'Smart Hospital - ${a.name}'
    description: a.desc
    severity: a.sev
    enabled: true
    scopes: [ law.id ]
    evaluationFrequency: a.window == 'PT5M' ? 'PT5M' : 'PT5M'
    windowSize: a.window
    criteria: { allOf: [ { query: a.q, timeAggregation: 'Count', operator: 'GreaterThan', threshold: a.threshold, failingPeriods: { numberOfEvaluationPeriods: 1, minFailingPeriodsToAlert: 1 } } ] }
    autoMitigate: true
    actions: { actionGroups: [ ag.id ] }
  }
}]

resource ping 'Microsoft.Insights/webtests@2022-06-15' = {
  name: 'wt-${prefix}-gateway'
  location: location
  tags: union(tags, { 'hidden-link:${appi.id}': 'Resource' })
  kind: 'standard'
  properties: {
    SyntheticMonitorId: 'wt-${prefix}-gateway'
    Name: 'Gateway health'
    Enabled: true
    Frequency: 300
    Timeout: 30
    Kind: 'standard'
    RetryEnabled: true
    Locations: [ { Id: 'us-va-ash-azr' }, { Id: 'us-tx-sn1-azr' }, { Id: 'apac-sg-sin-azr' } ]
    Request: { RequestUrl: '${gatewayUrl}/health', HttpVerb: 'GET' }
    ValidationRules: { ExpectedHttpStatusCode: 200, SSLCheck: true, SSLCertRemainingLifetimeCheck: 7 }
  }
}

resource availAlert 'Microsoft.Insights/metricAlerts@2018-03-01' = {
  name: 'sh-gateway-availability'
  location: 'global'
  tags: tags
  properties: {
    description: 'Gateway unreachable from 2+ locations (runbook: RB-1)'
    severity: 1
    enabled: true
    scopes: [ ping.id, appi.id ]
    evaluationFrequency: 'PT5M'
    windowSize: 'PT15M'
    criteria: { 'odata.type': 'Microsoft.Azure.Monitor.WebtestLocationAvailabilityCriteria', webTestId: ping.id, componentId: appi.id, failedLocationCount: 2 }
    actions: [ { actionGroupId: ag.id } ]
  }
}

resource budget 'Microsoft.Consumption/budgets@2023-11-01' = {
  name: 'budget-${prefix}'
  properties: {
    category: 'Cost'
    amount: monthlyBudgetUsd
    timeGrain: 'Monthly'
    timePeriod: { startDate: budgetStartDate }
    filter: { tags: { name: 'project', operator: 'In', values: [ 'smart-hospital' ] } }
    notifications: {
      actual80: { enabled: true, operator: 'GreaterThan', threshold: 80, contactEmails: [ oncallEmail ], thresholdType: 'Actual' }
      forecast100: { enabled: true, operator: 'GreaterThan', threshold: 100, contactEmails: [ oncallEmail ], thresholdType: 'Forecasted' }
    }
  }
}

output workbookIds array = [for (w, i) in workbooks: wb[i].id]
