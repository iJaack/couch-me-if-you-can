"""Optional daily Live TV refresh and shared TV/paired-phone projection."""
import datetime as dt
import http.client
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, wait

import live_catalog as catalog

GUIDE_DEADLINE = 85  # Seconds from refresh start, inside the Mini job’s 100-second timeout.
HORIZON = 36 * 3600
INVALID = (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError)


def timestamp(value):
    stamp = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        raise ValueError('missing timezone')
    return int(stamp.timestamp())


def pages(site, key, now):
    # iptv-org/epg site mappings. Never use a metadata field as a host or URL.
    first = dt.datetime.fromtimestamp(now, dt.timezone.utc).date()
    last = dt.datetime.fromtimestamp(now + HORIZON, dt.timezone.utc).date()
    for offset in range((last-first).days + 1):
        day = first + dt.timedelta(days=offset)
        if site == 'tv.blue.ch' and re.fullmatch(r'[0-9]{1,9}', key):
            end = day + dt.timedelta(days=1)
            yield (f'https://services.sg101.prd.sctv.ch/catalog/tv/channels/list/(ids={key};'
                   f'start={day:%Y%m%d}0000;end={end:%Y%m%d}0000;level=normal)')
        elif site == 'xumo.tv' and re.fullmatch(r'[0-9]{1,5}#[0-9]{1,12}', key):
            for part in range(4):
                yield (f'https://valencia-app-mds.xumo.com/v2/epg/10006/{day:%Y%m%d}/{part}.json'
                       f'?f=asset.title&limit=50&offset={key.split("#")[0]}')


def listings(data, site, key):
    if site == 'tv.blue.ch':
        for channel in data['Nodes']['Items']:
            if channel['Kind'] != 'Channel' or str(channel['Identifier']) != key:
                continue
            for event in channel['Content']['Nodes']['Items']:
                if event['Kind'] == 'Broadcast' and event['Availabilities']:
                    span = event['Availabilities'][0]
                    yield span['AvailabilityStart'], span['AvailabilityEnd'], event['Content']['Description']['Title']
    elif site == 'xumo.tv':
        for channel in data['channels']:
            if str(channel['channelId']) == key.split('#')[1]:
                for event in channel['schedule']:
                    title = data['assets'].get(event['assetId'], {}).get('title')
                    yield event['start'], event['end'], title


def schedule(channel, now, deadline=None):
    site, key = channel['guide_site'], channel['guide_key']
    if not site or not key or channel.get('number'):
        return []
    events = {}
    for url in pages(site, key, now):
        if deadline is not None and time.monotonic() >= deadline:
            break
        try:
            data = json.loads(catalog.read_https(url, limit=5000000))
            for start, end, title in listings(data, site, key):
                if not isinstance(title, str) or not title.strip() or title == 'Sendepause':
                    continue
                a, b = timestamp(start), timestamp(end)
                if a < b and b > now and a < now + HORIZON:
                    events[a] = [a, b, ' '.join(title.split())[:110]]
        except INVALID + (http.client.HTTPException,):
            continue
    return sorted(events.values())[:80]


def refresh(root):
    deadline = time.monotonic() + GUIDE_DEADLINE
    selection = root/'live-allowlist.json'
    feed = root/'live.json'
    if not (root/'live.enabled').is_file() or not selection.is_file():
        return
    now = time.time()
    if feed.exists() and selection.stat().st_mtime <= feed.stat().st_mtime:
        try:
            previous = json.loads(feed.read_bytes())
            interval = 3600 if previous.get('retry_failed_probes') else 86400
            if not previous.get('selection_pending') and 0 <= now - timestamp(previous['generated_at']) < interval:
                return
        except INVALID:
            pass

    def add_schedules(rows):
        if not rows or time.monotonic() >= deadline:
            return
        pool = ThreadPoolExecutor(max_workers=4)
        try:
            jobs = {pool.submit(schedule, row, now, deadline): row for row in rows}
            done, _ = wait(jobs, timeout=max(0, deadline - time.monotonic()))
            for job in done:
                jobs[job]['schedule'] = job.result()
        finally:
            # Publish before a stalled network read finishes. Workers never mutate rows.
            pool.shutdown(wait=False, cancel_futures=True)

    catalog.build(feed, root/'live-candidates.json', selection, enrich=add_schedules)


def channels(root, guide, now=None):
    if not (root/'live.enabled').is_file():
        return []
    now = time.time() if now is None else now
    try:
        feed = json.loads((root/'live.json').read_bytes())
        generated = timestamp(feed['generated_at'])
        if feed['schema'] != 1 or not 0 <= now - generated < HORIZON:
            return []
        approved = catalog.load_approvals(root/'live-allowlist.json')
        result = []
        for row in feed['channels']:
            entry = approved.get(row['id'])
            if not entry or row['stream'] != entry['stream']:
                continue
            item = {k: row[k] for k in ('id', 'name', 'stream', 'country', 'categories', 'quality')}
            item['expiresAt'] = generated + HORIZON
            item['number'] = entry.get('number')
            item['logo'] = row.get('logo') if row.get('logo') == entry.get('logo') else None
            rows = guide.get(item['number'], []) if item['number'] else row.get('schedule', [])
            events = []
            for event in rows:
                if not isinstance(event, list) or len(event) != 3:
                    continue
                start, end, title = event
                if (type(start) is not int or type(end) is not int or not isinstance(title, str)
                        or not title.strip() or start >= end or end <= now or start >= now + HORIZON):
                    continue
                events.append([start, end, title[:110]])
            merged = []
            for event in sorted(events):
                if merged and merged[-1][2] == event[2] and merged[-1][1] > event[0]:
                    merged[-1][1] = max(merged[-1][1], event[1])
                else:
                    merged.append(event)
            item['schedule'] = merged[:80]
            result.append(item)
        return result
    except INVALID:
        return []


if __name__ == '__main__':
    import paths
    refresh(paths.DATA)
