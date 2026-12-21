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
Examples include checking only for a nonempty queue instead of the selected episode, or allowing a network call in a test of offline catalogue browsing.
State one wrong result the old check would catch and the new check accepts.
Allow equivalent assertions moved to shared helpers or sibling tests and deliberate product changes.
Ignore missing-test requests, stylistic differences and unrelated coverage.
