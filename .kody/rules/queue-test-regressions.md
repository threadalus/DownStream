---
title: Keep source selection and queue tests meaningful
severity_min: medium
scope: file
path:
  - tests/web/**/test_*.py
  - frontend/src/**/*.test.ts
  - frontend/src/**/*.test.tsx
---

Report a changed test only when it drops a specific safeguard about the selected episode, service, verified quality, number of enqueues or behaviour when an upstream service fails.
Also report a changed test that silently weakens an assertion about authentication, secret redaction or failure-mode handling.
Examples include checking only for a nonempty queue instead of the selected episode, allowing a network call in a test of offline catalogue browsing, accepting a credential or token in output a test used to require redacted, or letting a failure-mode test pass on any error instead of the named result.
State one concrete wrong result the old check would catch and the new check accepts.
Allow equivalent assertions moved to shared helpers or sibling tests and deliberate product changes.
Ignore stylistic refactors, missing-test requests and unrelated coverage asks.
