Synthetic playbook fixture: invented content, not a real runbook.

# Rotate the signing key

### Find the current key

Read the key id from the status page.

## Rollback

Restore the previous key id.

## Rotate ##

### Rollback

Re-enable the old key before revoking the new one.

### Rollback

Wait one minute, then confirm the old key answers.

## Check `keyctl status` **twice**

Both reads must show the new key id.

## Notes
