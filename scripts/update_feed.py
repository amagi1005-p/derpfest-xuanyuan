#!/usr/bin/env python3
"""Rebuild the Updater feed (<device>.json) from the zips in a SourceForge folder.

The folder's RSS lists the zips. For a zip not yet in the feed, its build
timestamp is read from META-INF/com/android/metadata. The read uses HTTP Range
requests, so only a few KB of the zip are downloaded. Standard library only.

usage: update_feed.py --project xuanyuan-ota --folder /xuanyuan --device xuanyuan \
                      --out xuanyuan.json [--version 17] [--pattern REGEX]
"""
import argparse, io, json, re, sys, urllib.request, zipfile
import xml.etree.ElementTree as ET

UA = "xuanyuan-ota-feed/1.0"
NS = {"media": "http://video.search.yahoo.com/mrss/"}



def _md5(text):
    """SourceForge's RSS sometimes reports the hash as the literal string "None"."""
    text = (text or "").strip()
    return text if re.fullmatch(r"[0-9a-fA-F]{32}", text) else None

def http(url, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    return urllib.request.urlopen(req, timeout=60)


class RangeFile(io.RawIOBase):
    """Read-only, seekable view of a remote file, fetched with HTTP Range."""

    def __init__(self, url, size):
        # Resolve the SourceForge redirect once, so every range goes to the same mirror.
        with http(url, {"Range": "bytes=0-0"}) as r:
            self.url = r.geturl()
            if r.status != 206:
                raise IOError(f"server ignored Range (HTTP {r.status}) for {self.url}")
        self.size, self.pos, self.requests = size, 0, 0

    def readable(self): return True
    def seekable(self): return True
    def tell(self): return self.pos

    def seek(self, off, whence=0):
        self.pos = {0: off, 1: self.pos + off, 2: self.size + off}[whence]
        return self.pos

    def read(self, n=-1):
        if n is None or n < 0:
            n = self.size - self.pos
        n = min(n, self.size - self.pos)
        if n <= 0:
            return b""
        with http(self.url, {"Range": f"bytes={self.pos}-{self.pos + n - 1}"}) as r:
            data = r.read()
        self.requests += 1
        self.pos += len(data)
        return data

    def readinto(self, b):
        d = self.read(len(b)); b[:len(d)] = d; return len(d)


def zip_metadata(url, size, tries=3):
    err = None
    for _ in range(tries):  # a fresh redirect each try may land on a healthier mirror
        try:
            f = io.BufferedReader(RangeFile(url, size), buffer_size=256 * 1024)
            with zipfile.ZipFile(f) as z:
                text = z.read("META-INF/com/android/metadata").decode()
            return dict(l.split("=", 1) for l in text.splitlines() if "=" in l)
        except Exception as e:  # network errors surface as BadZipFile too
            err = e
    raise IOError(f"metadata read failed after {tries} tries: {err}")


def list_folder(project, folder):
    url = f"https://sourceforge.net/projects/{project}/rss?path={folder}&limit=100"
    with http(url) as r:
        root = ET.fromstring(r.read())
    out = []
    for it in root.iter("item"):
        path = it.findtext("title").strip()
        mc = it.find("media:content", NS)
        if mc is None:
            continue
        out.append({
            "path": path,
            "name": path.rsplit("/", 1)[-1],
            "parent": path.rsplit("/", 1)[0] or "/",
            "url": it.findtext("link").strip(),
            "size": int(mc.get("filesize")),
            "md5": _md5(mc.findtext("media:hash", namespaces=NS)),
        })
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--folder", required=True)
    ap.add_argument("--device", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--version", default="17")
    ap.add_argument("--pattern", default=None, help="regex the zip name must match")
    ap.add_argument("--keep", type=int, default=5, help="newest N builds to list")
    a = ap.parse_args()

    folder = "/" + a.folder.strip("/")
    pat = re.compile(a.pattern or rf"^DerpFest-.*-{re.escape(a.device)}-.*\.zip$")
    try:
        with open(a.out) as fh:
            old = {e["filename"]: e for e in json.load(fh).get("response", [])}
    except FileNotFoundError:
        old = {}

    entries = []
    # The RSS lists the newest uploads first, so stop once there are enough builds.
    for f in list_folder(a.project, folder):
        if len(entries) >= a.keep:
            break
        if f["parent"] != folder or not pat.match(f["name"]):
            continue
        prev = old.get(f["name"])
        if prev and prev.get("size") == f["size"] and prev.get("url") == f["url"] and prev.get("id") not in (None, "", "None"):
            entries.append(prev)
            continue
        try:
            md = zip_metadata(f["url"], f["size"])
        except IOError as e:
            # Leave it for the next run instead of publishing a half-known entry.
            print(f"warn {f['name']}: {e}", file=sys.stderr)
            continue
        dev = md.get("pre-device", "")
        if a.device not in dev.split(","):
            print(f"skip {f['name']}: pre-device={dev!r}", file=sys.stderr)
            continue
        ts = int(md["post-timestamp"])
        print(f"new  {f['name']}: post-timestamp={ts} size={f['size']}", file=sys.stderr)
        m = re.match(rf"^.*-{re.escape(a.device)}-(.+)\.zip$", f["name"])
        entries.append({
            "datetime": ts,
            "filename": f["name"],
            "id": f["md5"] or f"{f['name']}-{ts}",
            "romtype": m.group(1) if m else "Community",
            "size": f["size"],
            "url": f["url"],
            "version": a.version,
        })

    entries.sort(key=lambda e: e["datetime"], reverse=True)
    new_text = json.dumps({"response": entries[: a.keep]}, indent=2) + "\n"
    try:
        old_text = open(a.out).read()
    except FileNotFoundError:
        old_text = ""
    if new_text != old_text:
        open(a.out, "w").write(new_text)
        print("feed updated", file=sys.stderr)
    else:
        print("feed unchanged", file=sys.stderr)


if __name__ == "__main__":
    main()
