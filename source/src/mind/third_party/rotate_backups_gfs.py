# Vendored-From: https://github.com/xolox/python-rotate-backups
# Commit: 32e966c000eb657da02122ff8e478a98aa8b8d30
# Path: rotate_backups/__init__.py L691-L777
# SPDX-License-Identifier: MIT
# Copyright (c) 2020 Peter Odding
# Modified-By-Koan: Tuple references, UTC calendar buckets and month arithmetic;
# explicit observation clock, newest representative, recent window, coverage gaps.
"""Bounded GFS selection only; callers apply obligations before deleting details."""
from calendar import monthrange
from datetime import datetime, timedelta, timezone
import math

FIELDS = frozenset(('recent_s', 'hourly', 'daily', 'weekly', 'monthly'))


def validate_scheme(scheme):
    if (type(scheme) is not dict or set(scheme) != FIELDS
            or any(type(v) is not int or not 0 <= v <= 31536000 for v in scheme.values())
            or not any(scheme.values())):
        raise ValueError('invalid_or_empty_rotation_scheme')
    return scheme


def _months_before(value, months):
    index = value.year * 12 + value.month - 1 - months
    year, month = divmod(index, 12)
    if year < 1:
        return datetime.min.replace(tzinfo=timezone.utc)
    month += 1
    return value.replace(year=year, month=month, day=min(value.day, monthrange(year, month)[1]))


def select(items, scheme, *, now, policy_version):
    """Return retained item refs and exact removed observation intervals.

    Select newest in each calendar slot within strict clock-based horizons, then
    keep at most the configured number of slots. Weeks use ISO week-year.
    No interpolation across missing observations is asserted by the manifest.
    """
    validate_scheme(scheme)
    if type(now) not in (int, float) or not math.isfinite(now) or now <= 0:
        raise ValueError('invalid_rotation_clock')
    rows = []
    for stamp, ref in items:
        if type(stamp) not in (int, float) or not math.isfinite(stamp) or not 0 < stamp <= now:
            continue
        date = datetime.fromtimestamp(stamp, timezone.utc)
        rows.append((stamp, ref, date))
    clock = datetime.fromtimestamp(now, timezone.utc)
    retained = {ref for stamp, ref, _ in rows if now - stamp <= scheme['recent_s']}
    for frequency in ('hourly', 'daily', 'weekly', 'monthly'):
        count = scheme[frequency]
        if not count:
            continue
        if frequency == 'monthly':
            minimum = _months_before(clock, count)
        else:
            unit = dict(hourly=3600, daily=86400, weekly=604800)[frequency]
            minimum = clock - timedelta(seconds=min(count * unit, (clock.year - 1) * 31536000))
        groups = {}
        for stamp, ref, date in rows:
            if date < minimum:
                continue
            slot = ((date.year, date.month, date.day, date.hour) if frequency == 'hourly' else
                    (date.year, date.month, date.day) if frequency == 'daily' else
                    tuple(date.isocalendar()[:2]) if frequency == 'weekly' else (date.year, date.month))
            previous = groups.get(slot)
            if previous is None or (stamp, str(ref)) > (previous[0], str(previous[1])):
                groups[slot] = (stamp, ref)
        retained.update(groups[slot][1] for slot in sorted(groups)[-count:])
    removed = sorted({stamp for stamp, ref, _ in rows if ref not in retained})
    gaps = [dict(start=stamp, end=stamp, policy_version=policy_version,
                 detail='observation_removed') for stamp in removed]
    return retained, gaps
