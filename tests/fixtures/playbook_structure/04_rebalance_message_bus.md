# Rebalance the message bus

## Glossary

- **Partition**: one ordered slice of a topic.
- **Lag**: how many messages a consumer has not yet read.
- **Note**: a short record a broker writes when a partition moves.

## Definitions

Hot partition
: a partition that receives more than half of a topic's writes.

Cold standby
: a broker that holds replicas but serves no reads.
  It is promoted only by hand.

## Rebalance

**Owner:** the platform team.

1. Check **Lag** on every consumer group.
2. Move each hot partition with `busctl move`.

**Spare broker**: a broker kept empty for rebalancing.
