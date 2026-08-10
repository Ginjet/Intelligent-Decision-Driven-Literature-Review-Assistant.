# RAVEN-731 Emergency Rollback Approval

## Required Approvals

Before an emergency production rollback for RAVEN-731, the release manager must obtain
written approval from the compliance lead. No other sign-off can replace that approval.

## Standard Maintenance Window

For a scheduled maintenance window, the release manager may proceed with verbal approval
from the on-call engineer. The compliance lead is not involved in that process.

## Data-Only Restore

For a data-only restore, the database administrator must obtain written approval from
the security lead before touching production backups. The release manager has no approval duty.

## Escalation Contact

If the compliance lead is unavailable, the release manager escalates through the incident
channel and waits for the delegated compliance reviewer before any rollback starts.
