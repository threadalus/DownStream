---
title: Choose a verified source for each episode
severity_min: high
scope: pull-request
---

Check changes to episode discovery, availability, ranking and automatic queueing against the policy in @file:docs/adr/0001-automatic-series-source-selection.md for managed series.
Report a change only when it breaks one of these decisions:

- A saved listing must not restrict the series to one source. Exclude ambiguous matches, unverified episodes and offers requiring a new payment from automatic downloads.
- Enforce required audio and the configured quality ladder. Choose the best verified copy using the applicable profile or ladder ranking order, including its tie-breakers.
- If an automatic choice fails, try the next eligible source in order. If the user chose the source for this download, stop and offer alternatives instead.
- Discover upgrades automatically, but never replace an existing file without approval.
- Keep failed checks and uncertain access distinct from a completed search with no eligible copy.

A sampled season or a listing match cannot by itself establish episode access.
Allow owned purchases, subscriptions, free episodes and a one-off explicit choice that leaves future preferences intact.
Give the affected episode, relevant source states, changed decision and wrong outcome.
Skip unrelated changes and unsupported guesses.
