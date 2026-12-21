"""Build the private Mini Live TV feed and owner review report."""

import argparse
from datetime import datetime, timezone
import fcntl
import http.client
import ipaddress
import json
from pathlib import Path
import re
import socket
import ssl
import sys
import tempfile
from urllib.parse import urljoin, urlsplit

API = "https://iptv-org.github.io/api/"
API_LIMIT = 96 * 1024 * 1024
PLAYLIST_LIMIT = 512 * 1024
FREE_ACCESS = {"free-to-air", "broadcaster-run", "free-ad-supported"}
HOSTNAME = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,62}")
HD_HEIGHT = re.compile(r"(\d{2,4})[pi]\Z", re.I)
SPORTITALIA_HOST = "distribution.sportitalialive.it"
SPORTITALIA_REDIRECT_HOSTS = ("origin-001.streamup.eu", "origin-003.b-cdn.net")
SPORTITALIA_REDIRECTS = {
    f"https://{SPORTITALIA_HOST}{path}": tuple(
        f"https://{host}{path}" for host in SPORTITALIA_REDIRECT_HOSTS
    )
    for path in ("/sportitalia/sihd_abr2/playlist.m3u8", "/sportitalia/sisolocalcio_abr/playlist.m3u8")
}


def public_url(url):
    if not isinstance(url, str) or not url.isascii() or any(
        char.isspace() or ord(char) < 33 or ord(char) == 127 for char in url
    ) or "\\" in url or "#" in url:
        raise ValueError("invalid HTTPS URL")
    parts = urlsplit(url)
    host = parts.hostname or ""
    if (
        parts.scheme != "https"
        or not HOSTNAME.fullmatch(host)
        or parts.netloc.lower() not in (host, host + ":443")
        or host.endswith((".local", ".localhost", ".internal", ".home.arpa"))
        or not parts.path.startswith("/")
    ):
        raise ValueError("URL must use a public DNS name over HTTPS")
    return parts


def public_addresses(host):
    addresses = {
        record[4][0] for record in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    }
    if not addresses or any(
        not ipaddress.ip_address(address).is_global
        or ipaddress.ip_address(address).is_multicast
        for address in addresses
    ):
        raise ValueError("DNS must resolve only to public unicast addresses")
    return sorted(addresses, key=lambda address: (":" in address, address))


class PublicHTTPSConnection(http.client.HTTPSConnection):
    def connect(self):
        # Connect to the checked address, with TLS SNI and certificate checks
        # for the original hostname. A second DNS lookup could change the target.
        addresses = public_addresses(self.host)
        for address in addresses:
            try:
                raw_socket = socket.create_connection((address, 443), self.timeout)
                break
            except OSError as error:
                connection_error = error
        else:
            raise connection_error
        try:
            self.sock = self._context.wrap_socket(raw_socket, server_hostname=self.host)
        except BaseException:
            raw_socket.close()
            raise


class HTTPRedirect(ValueError):
    def __init__(self, location):
        super().__init__("HTTP 302")
        self.location = location


def read_https(url, *, limit, segment=False):
    """Read one bounded response, without following a redirect."""
    parts = public_url(url)
    connection = PublicHTTPSConnection(parts.hostname, timeout=5, context=ssl.create_default_context())
    path = parts.path + ("?" + parts.query if parts.query else "")
    try:
        headers = {"Range": "bytes=0-4095"} if segment else {}
        connection.request("GET", path, headers=headers)
        with connection.getresponse() as response:
            if response.status == 302:
                locations = response.headers.get_all("Location", [])
                if len(locations) == 1:
                    raise HTTPRedirect(locations[0])
            if response.status not in ((200, 206) if segment else (200,)):
                raise ValueError(f"HTTP {response.status}")
            content = response.read(limit if segment else limit + 1)
    finally:
        connection.close()
    if not content or len(content) > limit:
        raise ValueError("unexpected response size")
    return content


def fetch(dataset):
    return json.loads(read_https(API + dataset + ".json", limit=API_LIMIT))


def playlist_lines(content):
    lines = [line.strip() for line in content.decode("utf-8-sig").splitlines() if line.strip()]
    if not lines or lines[0] != "#EXTM3U":
        raise ValueError("response is not an HLS playlist")
    return lines[1:]


def hls_child(url, child):
    resolved = urljoin(url, child)
    if public_url(resolved).hostname != public_url(url).hostname:
        raise ValueError("HLS reference leaves the approved hostname")
    return resolved


def probe(url, request=read_https):
    """Check a media playlist and a prefix of its first full segment."""
    for depth in range(3):
        try:
            content = request(url, limit=PLAYLIST_LIMIT)
        except HTTPRedirect as redirect:
            if depth or redirect.location not in SPORTITALIA_REDIRECTS.get(url, ()):
                raise
            url = redirect.location
            content = request(url, limit=PLAYLIST_LIMIT)
        lines = playlist_lines(content)
        for tag, child in zip(lines, lines[1:]):
            if child.startswith("#"):
                continue
            if tag.startswith("#EXT-X-STREAM-INF:"):
                url = hls_child(url, child)
                break
        else:
            if not any(line.startswith("#EXT-X-TARGETDURATION:") for line in lines):
                raise ValueError("missing HLS target duration")
            if "#EXT-X-ENDLIST" in lines:
                raise ValueError("HLS playlist has ended")
            if any(line.startswith("#EXT-X-KEY:") and line != "#EXT-X-KEY:METHOD=NONE" for line in lines):
                raise ValueError("encrypted stream")
            first_segment = next((line for line in lines if not line.startswith("#")), "")
            if not first_segment or not any(line.startswith("#EXTINF:") for line in lines):
                raise ValueError("HLS playlist has no full segment")
            content = request(hls_child(url, first_segment), limit=4096, segment=True)
            if not media_prefix(content):
                raise ValueError("first HLS segment is not recognized media")
            return
    raise ValueError("HLS playlist nesting limit exceeded")


def media_prefix(content):
    # MPEG-TS, fragmented MP4, and packed audio are common HLS segment formats.
    return (
        len(content) > 188 and content[0] == content[188] == 0x47
        or len(content) >= 8 and content[4:8] in (b"styp", b"ftyp", b"moof", b"sidx")
        or content.startswith((b"ID3", b"\x0b\x77"))
        or len(content) >= 2 and content[0] == 0xff and content[1] & 0xe0 == 0xe0
    )


DATASETS = {
    "channels": {
        "id": str, "name": str, "country": str, "categories": list,
        "is_nsfw": bool, "closed": (str, type(None)),
    },
    "streams": {
        "channel": (str, type(None)), "feed": (str, type(None)), "url": str,
        "referrer": (str, type(None)), "user_agent": (str, type(None)),
        "quality": (str, type(None)), "labels": list,
    },
    "logos": {"channel": str, "feed": (str, type(None)), "url": str, "in_use": bool},
    "guides": {
        "channel": (str, type(None)), "feed": (str, type(None)), "site": str, "site_id": str,
    },
    "blocklist": {"channel": str},
}


def load_dataset(name, rows):
    if not isinstance(rows, list) or not rows and name in ("channels", "streams", "blocklist"):
        raise ValueError(f"unexpected {name} dataset")
    for row in rows:
        if not isinstance(row, dict) or any(
            key not in row or not isinstance(row[key], expected)
            for key, expected in DATASETS[name].items()
        ):
            raise ValueError(f"unexpected row in {name}")
        for key in ("categories", "labels"):
            if key in DATASETS[name] and not all(isinstance(value, str) for value in row[key]):
                raise ValueError(f"unexpected {key} in {name}")
    return rows


def match_assets(rows, channels, *, logos):
    def rank(pair):
        return (not logos and pair[0] not in ('tv.blue.ch', 'xumo.tv'), pair)

    result = {}
    for row in rows:
        if row["channel"] not in channels:
            continue
        if logos:
            try:
                public_url(row["url"])
            except ValueError:
                continue
        elif not row["site"] or not row["site_id"]:
            continue
        key = (row["channel"], row["feed"])
        choice = (
            (not row["in_use"], row["url"])
            if logos else (row["site"], row["site_id"])
        )
        if key not in result or rank(choice) < rank(result[key]):
            result[key] = choice
    return result


def candidates(get_dataset):
    data = {name: load_dataset(name, get_dataset(name)) for name in DATASETS}
    blocked = {row["channel"] for row in data["blocklist"]}
    channels = {
        row["id"]: row for row in data["channels"]
        if row["id"] not in blocked and not row["is_nsfw"] and row["closed"] is None
        and (row["country"] == "IT" or "sports" in row["categories"])
    }
    logos = match_assets(data["logos"], channels, logos=True)
    guides = match_assets(data["guides"], channels, logos=False)
    found = {}
    for row in data["streams"]:
        channel = channels.get(row["channel"])
        if not channel or row["labels"] or row["referrer"] or row["user_agent"]:
            continue
        try:
            host = public_url(row["url"]).hostname
        except ValueError:
            continue
        key = (row["channel"], row["feed"])
        generic = (row["channel"], None)
        logo = logos.get(key) or logos.get(generic) or (None, None)
        guide = guides.get(key) or guides.get(generic) or (None, None)
        candidate = {
            "id": channel["id"], "name": channel["name"], "country": channel["country"],
            "categories": channel["categories"], "logo": logo[1], "quality": row["quality"],
            "stream": row["url"], "source_host": host, "guide_site": guide[0], "guide_key": guide[1],
        }
        stream_key = (channel["id"], row["url"])
        if stream_key not in found or quality_height(candidate) > quality_height(found[stream_key]):
            found[stream_key] = candidate
    return sorted(found.values(), key=lambda row: (
        row["name"].casefold(), row["id"], -quality_height(row), row["stream"],
    ))


def quality_height(row):
    match = HD_HEIGHT.fullmatch(row["quality"] or "")
    return int(match[1]) if match else 0


def load_approvals(path):
    if path is None:
        return {}
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows, list):
        raise ValueError("allowlist must be an array")
    approvals = {}
    for row in rows:
        if (
            not isinstance(row, dict)
            or set(row) - {"id", "stream", "access", "number", "logo"}
            or not isinstance(row.get("id"), str)
            or not row["id"]
            or row["id"] in approvals
            or not isinstance(row.get("access"), str)
            or row["access"] not in FREE_ACCESS
            or row.get("number") is not None and not isinstance(row["number"], str)
        ):
            raise ValueError("allowlist requires one exact, free source per channel")
        public_url(row.get("stream"))
        if row.get("logo") is not None:
            public_url(row["logo"])
        approvals[row["id"]] = row
    return approvals


def evaluate(rows, approvals, probe_stream, check_logo):
    reported, selected, matched = [], [], set()
    for row in rows:
        approval = approvals.get(row["id"])
        result = "awaiting_review"
        if approval and approval["stream"] == row["stream"]:
            matched.add(row["id"])
            try:
                probe_stream(row["stream"])
            except (OSError, ValueError, http.client.HTTPException):
                result = "failed"
            else:
                result = "passed"
                logo = approval.get("logo")
                if logo and logo == row["logo"]:
                    try:
                        check_logo(public_url(logo).hostname)
                    except (OSError, ValueError):
                        logo = None
                else:
                    logo = None
                selected.append({
                    key: row[key] for key in (
                        "id", "name", "country", "categories", "quality", "stream", "guide_key", "guide_site",
                    )
                } | {"logo": logo, "number": approval.get("number")})
        elif approval:
            result = "different_url"
        reported.append(row | {"probe": result})
    removed = sorted(approvals.keys() - matched)
    return reported, selected, removed


def atomic_json(path, value):
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False,
    ) as handle:
        temp = Path(handle.name)
        try:
            json.dump(value, handle, ensure_ascii=False, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def prune_revoked(feed, approvals):
    if not feed.exists():
        return
    previous = json.loads(feed.read_text(encoding="utf-8"))
    kept = []
    for row in previous["channels"]:
        approval = approvals.get(row["id"])
        if approval and approval["stream"] == row["stream"]:
            kept.append(row | {
                "number": approval.get("number"),
                "logo": row["logo"] if approval.get("logo") == row["logo"] else None,
            })
    if kept != previous["channels"]:
        atomic_json(feed, previous | {"channels": kept, "selection_pending": True})


def build(feed, report, allowlist=None, *, get_dataset=fetch, probe_stream=probe,
          check_logo=public_addresses, enrich=None):
    # The lock covers both outputs and the allowlist snapshot used by this run.
    with feed.with_name(feed.name + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        approvals = load_approvals(allowlist)
        prune_revoked(feed, approvals)
        rows = candidates(get_dataset)
        reported, selected, removed = evaluate(rows, approvals, probe_stream, check_logo)
        if enrich is not None:
            enrich(selected)
        generated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        atomic_json(report, {
            "schema": 1, "generated_at": generated_at, "candidates": reported,
            "missing_approvals": removed,
        })
        snapshot = {"schema": 1, "generated_at": generated_at, "channels": selected}
        if any(row["probe"] == "failed" for row in reported):
            snapshot["retry_failed_probes"] = True
        atomic_json(feed, snapshot)
        return len(reported), len(selected), len(removed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--feed", type=Path, required=True, help="path to publish live.json")
    parser.add_argument("--report", type=Path, required=True, help="private path for candidate report")
    parser.add_argument("--allowlist", type=Path, help="private, owner-reviewed JSON array (default empty)")
    args = parser.parse_args()
    paths = [path.resolve() for path in (args.feed, args.report, args.allowlist) if path is not None]
    if len(set(paths)) != len(paths):
        parser.error("feed, report and allowlist must be distinct files")
    try:
        candidates_count, selected, removed = build(args.feed, args.report, args.allowlist)
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as error:
        print(f"Live TV catalog failed ({type(error).__name__}): {error}", file=sys.stderr)
        return 1
    print(f"Live TV: {candidates_count} candidates, {selected} published, {removed} approvals missing upstream")
    return 0


if __name__ == "__main__":
    sys.exit(main())
