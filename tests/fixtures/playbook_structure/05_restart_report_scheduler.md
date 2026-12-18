# Restart the report scheduler

## Restart

1. Stop the scheduler with `schedctl stop`.
2. Clear the lock file.

Wait for the lock to clear, then continue:

1. Start the scheduler with `schedctl start`.
2. Confirm the next run time on the status page.

### Check

1. Open the last report and confirm it is dated today.
