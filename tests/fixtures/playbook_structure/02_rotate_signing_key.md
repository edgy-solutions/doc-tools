# Rotate the signing key

Rotate the key every ninety days, or at once if it may have leaked.

## Before you start

- You hold the vault operator role.
- The standby signer is healthy.

## Rotate

1. Generate the new key pair with `keyforge new --bits 4096`.
1. Upload the public half to the trust store.
   The upload takes about two minutes and prints a receipt number.
1. Switch the signer to the new key:
   1. Drain the signer with `signctl drain`.
   2. Load the new key with `signctl load`.
1. Record the receipt number in the change log.

## Roll back

If verification fails, run these steps:

1) Load the previous key with `signctl load --previous`.
2) Revoke the new public half in the trust store.

Then open a ticket for the security team.

## Example change-log entry

```text
1. Rotated the signing key, receipt 0000.
```
