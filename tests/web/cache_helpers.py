"""Seed the same SQLite caches that the web handlers read."""

from downstream.web import state_db


def seed_cache_entry(store, target, key, entry):
    from downstream.web import web

    db, scoped_store, legacy_path = web._cache_target(store, target)
    web._ensure_cache_migrated(db, scoped_store, legacy_path)
    db.set_cache_entry(scoped_store, str(key), dict(entry), updated_at=web._checked_updated_at(entry))


def seed_availability(target, key, entry):
    seed_cache_entry(state_db.AVAILABILITY_STORE, target, key, entry)


def seed_service_list(tvdb, entry):
    seed_cache_entry(state_db.SERVICE_LISTS_STORE, None, tvdb, entry)
