---
title: Choose a verified source for each episode
severity_min: high
scope: pull-request
---

Check changes to episode discovery, availability, ranking and automatic queueing against the policy in @file:docs/adr/0001-automatic-series-source-selection.md for managed series.
Report only a changed path that restricts a series to a saved listing, automatically queues an ambiguous or unverified episode, bypasses required audio or the configured quality ladder, or blocks a qualifying verified alternative when a preferred service fails.
A sampled season or a listing match cannot by itself establish episode access.
Keep failed checks and uncertain access distinct from a completed search with no eligible copy.
Allow owned purchases, subscriptions, free episodes and a one-off explicit choice that leaves future preferences intact.
Give the affected episode, relevant source states, changed decision and wrong outcome.
Skip unrelated changes and unsupported guesses.
