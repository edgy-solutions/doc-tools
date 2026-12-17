Synthetic playbook fixture: invented content, not a real runbook.
Use it when the widget cache answers slowly for more than five minutes.

# Flush the widget cache

Flushing drops every cached widget; the next reads are slow until it refills.

## Before you start

1. Confirm you hold the on-call role.
2. Announce the flush in the team channel.

## Flush

| Step | Command | Expect |
| --- | --- | --- |
| 1 | `cachectl flush --all` | `flushed` |
| 2 | `cachectl stats` | `entries: 0` |

## Verify

- Read latency falls below 50 ms within ten minutes.
- The error rate stays flat.

# Escalate

If latency has not fallen after thirty minutes, page the platform owner.
