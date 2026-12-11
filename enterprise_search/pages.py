"""Discover HTML pages within one approved origin."""
import fnmatch
import hashlib
import re
import time
from collections import deque
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

from .manifest import fetch_https, https_url

BOT = "enterprisesearchbot"
MAX_PAGES = 30
MAX_DISCOVERED = 120
MAX_TOTAL_BYTES = 8 * 1024 * 1024


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.title = ""
        self.description = ""
        self.directives = set()
        self.links = []
        self.in_title = False

    def handle_starttag(self, tag, attributes):
        attributes = dict(attributes)
        if tag == "title":
            self.in_title = True
        if tag == "a" and attributes.get("href") and len(self.links) < MAX_DISCOVERED:
            if "nofollow" not in (attributes.get("rel") or "").lower().split():
                self.links.append(attributes["href"])
        if tag == "meta":
            directive = (attributes.get("name") or "").lower()
            content = attributes.get("content") or ""
            if directive == "description":
                self.description = content[:1000]
            if directive in {"robots", BOT}:
                self.directives.update(re.split(r"[,\s]+", content.lower()))

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False

    def handle_data(self, data):
        if self.in_title:
            self.title = (self.title + data)[:200]


def robots_policy(content):
    """Read crawler and wildcard groups, including path wildcards and Allow ties."""
    groups = []
    agents, rules, sitemaps = [], [], []
    for line in content.splitlines():
        key, separator, value = line.partition("#")[0].partition(":")
        if not separator:
            continue
        key, value = key.strip().lower(), value.strip()
        if key == "sitemap" and value:
            sitemaps.append(value)
        if key == "user-agent":
            if rules:
                groups.append((agents, rules))
                agents, rules = [], []
            agents.append(value.lower())
        if key in {"allow", "disallow"} and agents:
            rules.append((key == "allow", value))
    groups.append((agents, rules))
    selected = [group for names, group in groups if BOT in names]
    if not selected:
        selected = [group for names, group in groups if "*" in names]
    compiled = []
    for group in selected:
        for allowed, path in group:
            if not path or len(path) > 1024:
                continue
            glob = path.removesuffix("$").replace("[", "[[]").replace("?", "[?]")
            if not path.endswith("$"):
                glob += "*"
            compiled.append((len(path.rstrip("$").replace("*", "")), allowed, re.compile(fnmatch.translate(glob))))

    def can_fetch(path):
        return max(((length, allowed) for length, allowed, regex in compiled if regex.search(path)),
                   default=(0, True))[1]

    return can_fetch, sitemaps


class WebsiteCrawler:
    def __init__(self, approved_hosts, fetch=fetch_https):
        self.approved_hosts = frozenset(host.casefold() for host in approved_hosts)
        self.fetch = fetch

    def check(self, hostname):
        if hostname not in self.approved_hosts:
            raise ValueError("Domain needs an approved website host before it can be crawled")

    def snapshot(self, domain, verify):
        host = domain["name"]
        self.check(host)
        root = f"https://{host}/"
        started = time.monotonic()
        downloaded = 0

        def read(url, accept):
            nonlocal downloaded
            if time.monotonic() - started > 60:
                raise ValueError("Website crawl exceeded its time limit")
            status, headers, raw = self.fetch(url, accept)
            downloaded += len(raw)
            if downloaded > MAX_TOTAL_BYTES:
                raise ValueError("Website crawl exceeded its byte limit")
            return status, headers, raw

        if verify:
            status, _, raw = read(root + ".well-known/enterprise-search-verification.txt", "text/plain")
            if status != 200 or raw.decode("utf-8").strip() != domain["challenge"]:
                raise ValueError("Publish the token at /.well-known/enterprise-search-verification.txt")

        status, _, raw = read(root + "robots.txt", "text/plain")
        if status not in {200, 404, 410}:
            raise ValueError(f"robots.txt returned HTTP {status}")
        can_fetch, sitemaps = robots_policy(raw.decode("utf-8-sig", errors="replace"))
        seen, pending = set(), deque()

        def parsed_link(base, link):
            try:
                parsed = https_url(urljoin(base, link).split("#", 1)[0])
            except ValueError:
                return None
            if (parsed.hostname != host or parsed.query or len(parsed.path) > 512
                    or "%" in parsed.path):
                return None
            return parsed.path or "/"

        def enqueue(base, link):
            path = parsed_link(base, link)
            if path and path not in seen and len(seen) < MAX_DISCOVERED and can_fetch(path):
                if not path.startswith("/.well-known/"):
                    seen.add(path)
                    pending.append(path)

        enqueue(root, "/")
        for sitemap in (sitemaps or ["/sitemap.xml"])[:3]:
            path = parsed_link(root, sitemap)
            if not path or not can_fetch(path):
                continue
            status, _, raw = read(root.rstrip("/") + path, "application/xml, text/xml")
            if status == 200:
                try:
                    xml = raw.decode("utf-8-sig")
                    if "<!DOCTYPE" in xml.upper():
                        continue
                    document = ElementTree.fromstring(xml)
                except (ElementTree.ParseError, UnicodeError):
                    continue
                if document.tag.split("}")[-1] == "urlset":
                    for entry in document:
                        for location in entry:
                            if location.tag.split("}")[-1] == "loc" and location.text:
                                enqueue(root, location.text.strip())

        resources = {}
        for _ in range(MAX_PAGES):
            if not pending:
                break
            path = pending.popleft()
            url = root.rstrip("/") + path
            status, headers, raw = read(url, "text/html")
            if status in {301, 302, 303, 307, 308}:
                if headers.get("Location"):
                    enqueue(url, headers["Location"])
                continue
            if status in {401, 403, 404, 410}:
                continue
            if status != 200:
                raise ValueError(f"Page {path} returned HTTP {status}")
            if headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "text/html":
                continue
            page = Page()
            page.feed(raw.decode("utf-8", errors="replace"))
            header = headers.get("X-Robots-Tag", "").lower()
            directives = page.directives | set(re.split(r"[,\s]+", header))
            if directives.isdisjoint({"nofollow", "none"}):
                for link in page.links:
                    enqueue(url, link)
            if not directives.isdisjoint({"noindex", "none"}):
                continue
            title = " ".join(page.title.split()) or f"{host}{path}"
            identifier = hashlib.sha256(path.encode()).hexdigest()[:32]
            resources[identifier] = {
                "id": identifier, "path": path, "type": "document", "title": title,
                "description": " ".join(page.description.split()), "canonical_url": url,
                "access": {"visibility": "organization"}, "manifest_version": "html/1",
            }
        return resources
