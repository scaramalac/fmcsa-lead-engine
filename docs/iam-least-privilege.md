# AWS IAM least-privilege policy for FMCSA Lead Engine monitoring (spec phase 9)

The production `ses:GetAccount` AccessDeniedException means the app's IAM user/role
lacks read-only monitoring permissions. DO NOT grant admin. Attach this policy:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "SESReadOnlyMonitoring",
      "Effect": "Allow",
      "Action": [
        "ses:GetAccount",
        "ses:GetSendQuota",
        "ses:GetSendStatistics",
        "ses:GetIdentityVerificationAttributes",
        "ses:GetIdentityDkimAttributes",
        "ses:GetIdentityMailFromDomainAttributes",
        "ses:ListIdentities",
        "ses:ListConfigurationSets",
        "ses:DescribeConfigurationSet",
        "ses:GetAccountSendingEnabled",
        "sesv2:GetAccount",
        "sesv2:GetEmailIdentity",
        "sesv2:ListEmailIdentities",
        "sesv2:GetConfigurationSet",
        "sesv2:ListConfigurationSets",
        "sesv2:GetSuppressedDestination",
        "sesv2:ListSuppressedDestinations"
      ],
      "Resource": "*"
    },
    {
      "Sid": "EventInfrastructureRead",
      "Effect": "Allow",
      "Action": [
        "sqs:GetQueueAttributes",
        "sqs:ReceiveMessage",
        "sqs:DeleteMessage",
        "sns:ListSubscriptions",
        "sns:GetSubscriptionAttributes"
      ],
      "Resource": "*"
    }
  ]
}
```

Notes:
- `Resource: "*"` is required for SES read actions (they don't support resource-level scoping).
- Send actions (`ses:SendEmail`, `ses:SendRawEmail`) are NOT in this policy — they should
  already exist on the sending identity; this policy is additive read-only monitoring.
- SQS receive/delete is included because the bounce/complaint consumer needs it; scope
  the Resource to the specific queue ARN when convenient.
- CloudWatch metrics read (`cloudwatch:GetMetricStatistics`) can be added if reputation
  metrics are surfaced via CloudWatch rather than the SES v2 account API.
