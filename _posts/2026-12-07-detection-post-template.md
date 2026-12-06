---
title: "Template: from attack technique to detection"
tags: [detection-engineering, sigma, template]
---
A reusable structure for write-ups. Copy it for new posts.

## 1. Technique
MITRE ATT&CK ID and a one-paragraph description.

## 2. How the attack looks
What the red team does and what telemetry it generates.

## 3. Detection
Example Sigma rule:

```yaml
title: Example - Suspicious Encoded PowerShell
status: experimental
logsource:
  category: process_creation
  product: windows
detection:
  selection:
    Image|endswith: '\powershell.exe'
    CommandLine|contains: '-enc'
  condition: selection
level: medium
```

## 4. False positives and tuning
## 5. Validation
How you tested the rule.
