---
title: Keep library browsing independent of Sonarr and Radarr
severity_min: high
scope: file
path:
  - downstream/web/**/*.py
---

Report a changed library read that now waits for a live Sonarr or Radarr request to render cached series, movies, episode details or artwork.
Include a synchronous fallback that blocks browsing during an outage.
Identify the read handler, blocking call and what a user with a warm local catalogue would lose.
Background sync, deliberate refresh, explicit searches and mutations may contact upstream services.
If an upstream call is only scheduled in the background or the read path is unclear, stay silent.
