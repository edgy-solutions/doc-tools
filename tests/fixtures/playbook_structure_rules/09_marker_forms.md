Synthetic playbook fixture: invented content, not a real runbook.

# Drain the relay pool

NOTE: The pool refills on its own after ten minutes.

## Drain

1. Mark the pool as draining.

   **Warning:** Marking twice drops live sessions.
   This line continues the warning.
2. Wait for the session count to reach zero.
   > [!CAUTION]
   > Do not restart a relay while it holds sessions.
3. Stop the relays.

__Note__: The dashboard lags by one minute.

> [!TIP]
> A dry run prints the same plan.

**Danger:** Never drain two pools at once.

> **Caution:** Quoted with a label.
> Still the same caution.

## Not markers

A sentence that mentions a Warning: in the middle is not a marker.

**Owner:** the relay team. A bold label that is not on the list.

```text
WARNING: inside a fence, so quoted and not a marker
1. not a step either
```

<!-- **Warning:** commented out, so not a marker -->
