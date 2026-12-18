# Restore the build cache

Use this when the cache volume fails its nightly check.

## Terms

**Warm copy**: the replica that is refreshed every hour.

## Procedure

> [!WARNING]
> Step 2 erases the volume. Confirm the warm copy is less than one hour old first.

1. Pause the build queue with `queuectl pause`.
2. Format the cache volume.
3. Copy the warm copy back with `cachesync restore`.

**Caution:** Do not resume the queue until the copy reports complete.
