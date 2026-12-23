---
title: Keep shared locks short and caches in step with state
severity_min: high
scope: file
path:
  - downstream/web/**/*.py
  - downstream/services/**/*.py
---

Report blocking I/O, an HTTP call or a subprocess run while holding a shared lock.
Name the lock and the blocking call.
Shared locks include `threading.Lock` and `threading.RLock` instances, `asyncio.Lock` instances and module-level locks shared across handlers in `downstream/web/sync.py` and `downstream/web/web.py`.
Report a state or config write that leaves an in-memory cache or SSE snapshot stale on a read path a user can observe.
Name the write and the stale read.
Report text from an external exception, a subprocess or an upstream response returned to a client without `no_credentials()`.
Skip speculative issues with no concrete call path, stylistic preferences and limits named in `shortcut:` comments.
