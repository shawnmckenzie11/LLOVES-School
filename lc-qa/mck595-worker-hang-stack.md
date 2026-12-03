# MCK-595 worker hang after recovery (db806892)

## Suspected root cause

After a half-open recovery dial, `_breaker_record_connect_success()` closed the circuit while `_probe_in_flight` could remain set until the dialing thread exited `_connect()`. `connect_breaker_is_open()` treated a stale probe as "open" indefinitely (it did not expire the lease when the breaker was already closed). `_PresenceConnection.execute()` then skipped fresh dials and raised `LivePresenceCircuitOpen` on every dead-socket retry, which starved the worker pool under recovery load.

## Representative stack (stuck request)

```
File "lms/live_presence.py", in _PresenceConnection.execute
    if self._store.connect_breaker_is_open():
        raise LivePresenceCircuitOpen("circuit open")
File "lms/school_db.py", in assemble_student_live_payload / board paths
    ... presence checkout ...
File "gunicorn/workers/gthread.py", in handle
    ... request handler ...
```

## Fix (this commit)

- Expire stale probe leases under `_breaker_lock` in `connect_breaker_is_open()` and `_breaker_acquire_probe()`.
- Clear probe state in `_breaker_record_connect_success()`.
- Clear `_last_connect_fail_at` on successful checkout (`_note_checkout(ok=True)`).
- Regression: `test_stale_probe_lease_does_not_wedge_circuit`, `test_recovery_bursts_after_outage_complete_under_timeout`.