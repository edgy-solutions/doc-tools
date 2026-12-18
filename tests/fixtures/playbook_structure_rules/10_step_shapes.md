Synthetic playbook fixture: invented content, not a real runbook.

# Reseed the ledger mirror

## Reseed

1. Stop the mirror
   and wait for it to report stopped.
2. Clear the staging area:

   ```sh
   mirrorctl clear --stage
   1. this line is code
   ```

   - Old snapshots go too.
   - The live area is untouched.
3) Start the reseed.
   1. Pick the newest snapshot.
   2. Confirm its checksum.

The reseed takes about an hour.

10. Check the row count.
11. Reopen the mirror. <!-- reviewer: confirm wording -->

## Check twice

1. Read the count.

Compare it with the source.

1. Read it again.

## No list here

Only prose, so no procedure.
