// Azure Front Door WAF policy for the public Jeevora endpoint (plan item P1.5).
// Global edge limits that complement the per-identity budgets inside the API: a per-client request ceiling for /api/,
// a tighter one for the endpoints that call the AI model, Microsoft's managed rule set and bot protection.
// Associate the policy with the Front Door security policy of the profile that fronts the web app and the API.

@description('Name of the WAF policy.')
param policyName string = 'jeevoraWaf'

@description('Premium is required for the managed rule sets.')
@allowed(['Premium_AzureFrontDoor', 'Standard_AzureFrontDoor'])
param skuName string = 'Premium_AzureFrontDoor'

@description('Requests per client address per minute for any /api/ path.')
param apiRateLimitPerMinute int = 600

@description('Requests per client address per minute for the endpoints that call the AI model.')
param aiRateLimitPerMinute int = 60

@description('Detection logs only; switch to Prevention once the rules are tuned against real traffic.')
@allowed(['Detection', 'Prevention'])
param mode string = 'Prevention'

var premium = skuName == 'Premium_AzureFrontDoor'

resource waf 'Microsoft.Network/FrontDoorWebApplicationFirewallPolicies@2024-02-01' = {
  name: policyName
  location: 'Global'
  sku: {
    name: skuName
  }
  properties: {
    policySettings: {
      enabledState: 'Enabled'
      mode: mode
      requestBodyCheck: 'Enabled'
      customBlockResponseStatusCode: 429
      customBlockResponseBody: base64('{"code":"RATE_LIMITED","message":"Too many requests; slow down and retry later"}')
    }
    customRules: {
      rules: [
        {
          name: 'RateLimitAiEndpoints'
          priority: 90
          enabledState: 'Enabled'
          ruleType: 'RateLimitRule'
          rateLimitDurationInMinutes: 1
          rateLimitThreshold: aiRateLimitPerMinute
          action: 'Block'
          matchConditions: [
            {
              matchVariable: 'RequestUri'
              operator: 'Regex'
              matchValue: ['/api/v1/cases/[0-9a-fA-F-]{36}/(ai-summary|draft-communication)']
              transforms: ['Lowercase']
            }
          ]
        }
        {
          name: 'RateLimitApiPerClient'
          priority: 100
          enabledState: 'Enabled'
          ruleType: 'RateLimitRule'
          rateLimitDurationInMinutes: 1
          rateLimitThreshold: apiRateLimitPerMinute
          action: 'Block'
          matchConditions: [
            {
              matchVariable: 'RequestUri'
              operator: 'Contains'
              matchValue: ['/api/']
              transforms: ['Lowercase']
            }
          ]
        }
      ]
    }
    managedRules: {
      managedRuleSets: premium ? [
        {
          ruleSetType: 'Microsoft_DefaultRuleSet'
          ruleSetVersion: '2.1'
          ruleSetAction: 'Block'
        }
        {
          ruleSetType: 'Microsoft_BotManagerRuleSet'
          ruleSetVersion: '1.1'
        }
      ] : []
    }
  }
}

output policyId string = waf.id
