# Counterparty Risk Review

<!-- claim:CLM-000001 evidence:EV-000001 type:ui_observed -->
The **Meridian Risk Desk** review queue presents synthetic counterparty exposure, risk tier, and review status in one read-only workspace.

![Synthetic counterparty review queue](meridian-risk-desk-annotated.png)

## Field reference

| Field | Meaning |
| --- | --- |
| Counterparty | Synthetic entity used for demonstration only |
| Exposure | Illustrative aggregate exposure in USD |
| Risk tier | Synthetic review priority: Low, Medium, or High |
| Review status | Current state of the read-only analyst review |

## Review steps

1. Open **Risk Management** and select **Counterparty Review**.
2. Enter a synthetic counterparty name in the filter field.
3. Select **Query** to refresh the read-only result set.
4. Compare **Exposure** and **Risk tier**, then open the matching detail row.

> Demo boundary: all names, values, statuses, and screenshots in this sample are synthetic. No write action is performed.
