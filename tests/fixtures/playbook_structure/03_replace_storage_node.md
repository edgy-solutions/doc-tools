# Replace a storage node

**Note:** This page covers the lab cluster only.

## Drain the node

> [!NOTE]
> Draining takes longer when the node holds a leader shard.

1. Mark the node unschedulable with `nodectl cordon`.
2. Move its shards with `shardctl evacuate`.

   > [!CAUTION]
   > Evacuation saturates the rack switch for several minutes.

3. Wait until `shardctl status` reports zero shards.

## Swap the hardware

> [!WARNING]
> The chassis holds a charge after power-off.
> Wait five minutes before you open it.

1. Power off the node.
2. Replace the failed disk.

**Warning:** Never hot-swap the boot disk.

> [!TIP]
> A torque driver makes the tray screws easier to reach.

## Return the node

**Danger:** the replacement node draws power as soon as it is seated.

Removing the node from the pool deletes its cached volumes.

Do not skip the burn-in; **Caution:** applies here too.

```text
> [!WARNING]
> This alert is inside a code block.
```

**Owner:** the storage team keeps this runbook.

**DANGER:** the old node's tray stays live until its breaker is off.
