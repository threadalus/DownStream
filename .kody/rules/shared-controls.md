---
title: Keep shared controls consistent on redesigned screens
severity_min: medium
scope: file
path:
  - frontend/src/features/**/*.tsx
  - frontend/src/ui/**/*.tsx
---

Check new or replaced controls on redesigned screens.
For edits to the shared controls themselves, flag a demonstrated loss of existing keyboard, focus, disabled or error behaviour.
Report a local copy of an existing shared BoardUI control or dialog only when you can name the matching component and show how the new path loses a behaviour such as keyboard dismissal, focus return, disabled state or error announcement.
Flag a settings screen that makes the user edit raw YAML instead of fields.
Check Button and SegmentedControl in frontend/src/ui/journeys/Board.tsx and ConfirmDialog in frontend/src/ui/ConfirmDialog.tsx where relevant.
Allow wrappers around shared controls, specialised interactions the shared controls cannot express and on-disk YAML handling.
Ignore tests, legacy code, visual preferences and claims about mockups you cannot see.
Cite the changed control and the concrete user impact.
