"""Provider quota provenance, freshness, and the shared Studio/CLI view."""
from datetime import datetime, timedelta, timezone
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from relay_ai_studio.providers import percent


try:
    BAKU = ZoneInfo("Asia/Baku")
except ZoneInfoNotFoundError:
    BAKU = timezone(timedelta(hours=4), "Asia/Baku")
GROUPS = {"codex": ("codex",), "agy": ("agy-gemini", "agy-claude")}
WINDOWS = ("5h", "weekly")
MIN_REFRESH = 15
FAILURE_BACKOFF = 60
RATE_BACKOFF = 120


def epoch(value):
    try:
        if isinstance(value, str) and value:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed.timestamp() if parsed.tzinfo else None
        if type(value) in (int, float):
            return datetime.fromtimestamp(value, timezone.utc).timestamp()
    except (ValueError, OverflowError, OSError):
        pass
    return None


def display_time(value):
    stamp = epoch(value)
    return datetime.fromtimestamp(stamp, BAKU).isoformat(timespec="seconds") if stamp is not None else None


def refresh_due(cache, provider, ttl, forced, now):
    entries = cache.get("usage", {})
    attempts = [entries.get(g, {}) for g in GROUPS[provider]]
    latest = max((a.get("attempted_at") or 0 for a in attempts), default=0)
    age = now - latest
    wait = max((RATE_BACKOFF if a.get("error") == "rate_limited" else
                FAILURE_BACKOFF if a.get("error") else MIN_REFRESH for a in attempts), default=MIN_REFRESH)
    if latest and 0 <= age < wait:
        return False
    if forced:
        return True
    for group, attempt in zip(GROUPS[provider], attempts):
        if not attempt or attempt.get("error") or age >= ttl:
            return True
        for bucket in cache.get("quotas", {}).get(group, {}).values():
            reset = epoch(bucket.get("reset"))
            if reset is not None and reset <= now:
                return True
    return False


def merge_probe(cache, provider, quotas, error=None, now=None, passive=False):
    now = time.time() if now is None else now
    records = cache.setdefault("usage", {})
    buckets = cache.setdefault("quotas", {})
    for group in GROUPS[provider]:
        current = records.setdefault(group, {})
        incoming = quotas.get(group) or {}
        valid = {key: bucket for key, bucket in incoming.items()
                 if isinstance(bucket, dict) and percent(bucket.get("remaining")) is not None}
        if passive and not valid:
            continue
        if not passive:
            current["attempted_at"] = now
        if valid:
            # An explicit response is a complete view. A live notification can contain only a subset.
            old = buckets.get(group, {}) if passive else {}
            buckets[group] = {**old, **{key: {**value, "observed_at": now}
                                       for key, value in valid.items()}}
            current.update(observed_at=now, error=None)
        else:
            current["error"] = error or "usage_unavailable"


def quota_view(cache, config, now=None):
    now = time.time() if now is None else now
    ttl = config.get("quota_cache_seconds", 300)
    records = cache.get("usage", {})
    view, summary = {}, {}
    for group in (g for groups in GROUPS.values() for g in groups):
        record = records.get(group, {})
        raw = cache.get("quotas", {}).get(group, {})
        manual = config.get("manual_quotas", {}).get(group, {})
        windows = view[group] = {}
        for key in dict.fromkeys((*WINDOWS, *raw)):
            bucket = raw.get(key, {})
            remaining = percent(bucket.get("remaining"))
            observed = bucket.get("observed_at")
            reset = epoch(bucket.get("reset"))
            if remaining is None:
                status = "UNAVAILABLE"
            elif (not observed or not 0 <= now - observed < ttl or record.get("error") or
                  (reset is not None and reset <= now)):
                status = "STALE"
            else:
                status = "CURRENT"
            windows[key] = {
                "status": status, "remaining": remaining,
                "used": round(100 - remaining, 8) if remaining is not None else None,
                "last_updated": display_time(observed), "observed_epoch": observed,
                "reset": display_time(reset), "reset_epoch": reset,
                "expires_epoch": observed + ttl if observed else None,
                "label": bucket.get("label"), "manual_remaining": manual.get(key),
                "manual": False,
            }
        statuses = {window["status"] for window in windows.values()}
        summary[group] = {"status": "STALE" if "STALE" in statuses else "CURRENT" if "CURRENT" in statuses else "UNAVAILABLE",
                          "last_updated": display_time(record.get("observed_at")),
                          "last_attempt": display_time(record.get("attempted_at")), "error": record.get("error"),
                          "revision": max(record.get("observed_at") or 0, record.get("attempted_at") or 0)}
    return view, summary


def routing_quotas(cache, config):
    result = {}
    for group, windows in quota_view(cache, config)[0].items():
        result[group] = {}
        for key, bucket in windows.items():
            if bucket["status"] == "CURRENT":
                result[group][key] = bucket
            elif bucket["manual_remaining"] is not None:
                result[group][key] = {"remaining": bucket["manual_remaining"], "manual": True}
    return result


def has_fresh_capacity(cache, config, group, after):
    windows = quota_view(cache, config)[0].get(group, {})
    return all((bucket := windows.get(key, {})).get("status") == "CURRENT"
               and (bucket.get("observed_epoch") or 0) > after
               and bucket["remaining"] > 0 for key in WINDOWS)
