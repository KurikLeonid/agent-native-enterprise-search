import hashlib
import hmac
import http.client
import json
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone

from .manifest import DOMAIN_PATTERN, https_url, snapshot
from .ranking import rank


@dataclass(frozen=True)
class Principal:
    name: str
    groups: tuple = ()
    role: str = "agent"


class APIError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def now():
    return datetime.now(timezone.utc).isoformat()


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def identifier():
    return secrets.token_urlsafe(24)


class SearchStore:
    def __init__(self, path, fetcher, credentials, embedder=None, weights=None, rrf_constant=60, website_crawler=None, search_mode="bm25"):
        self.path = path
        self.fetcher = fetcher
        self.website_crawler = website_crawler
        self.search_mode = search_mode
        self.credentials = [
            (hashlib.sha256(token.encode()).digest(), principal)
            for token, principal in credentials.items()
        ]
        self.embedder = embedder
        self.weights = weights
        self.rrf_constant = rrf_constant
        settings = encode([weights, rrf_constant, getattr(embedder, "model", None)])
        self.ranking_revision = hashlib.sha256(settings.encode()).hexdigest()[:10]
        with self.db() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS domain (
                    name TEXT PRIMARY KEY, owner TEXT NOT NULL, members TEXT NOT NULL DEFAULT '[]',
                    groups TEXT NOT NULL DEFAULT '[]', description TEXT NOT NULL, endpoint TEXT NOT NULL,
                    registered_at TEXT NOT NULL, challenge TEXT NOT NULL, verified INTEGER NOT NULL DEFAULT 0,
                    enabled INTEGER NOT NULL DEFAULT 1, generation INTEGER NOT NULL DEFAULT 0,
                    last_crawl_at TEXT, status TEXT NOT NULL DEFAULT 'pending', error TEXT
                );
                CREATE TABLE IF NOT EXISTS resource (
                    id TEXT PRIMARY KEY, domain TEXT NOT NULL REFERENCES domain(name),
                    hash TEXT NOT NULL, data TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS resource_domain ON resource(domain);
                CREATE TABLE IF NOT EXISTS metadata (version INTEGER NOT NULL);
                INSERT INTO metadata SELECT 0 WHERE NOT EXISTS (SELECT 1 FROM metadata);
                CREATE TABLE IF NOT EXISTS event (
                    sequence INTEGER PRIMARY KEY, kind TEXT NOT NULL, timestamp TEXT NOT NULL,
                    domain TEXT, data TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS event_domain ON event(domain, kind);
                CREATE TABLE IF NOT EXISTS search (
                    id TEXT PRIMARY KEY, actor TEXT NOT NULL, data TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS tracked_query (
                    domain TEXT NOT NULL REFERENCES domain(name), query_key TEXT NOT NULL,
                    query TEXT NOT NULL, PRIMARY KEY (domain, query_key)
                );
                CREATE TABLE IF NOT EXISTS interaction (
                    search_id TEXT, resource_id TEXT, kind TEXT,
                    PRIMARY KEY (search_id, resource_id, kind)
                );
            """)

    @contextmanager
    def db(self, write=False):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            with db:
                yield db
        finally:
            db.close()

    def authenticate(self, token):
        if not isinstance(token, str) or not token or len(token) > 1024:
            raise APIError(401, "A bearer token is required")
        digest = hashlib.sha256(token.encode()).digest()
        for candidate, principal in self.credentials:
            if hmac.compare_digest(digest, candidate):
                return principal
        raise APIError(401, "Invalid bearer token")

    @staticmethod
    def admin(actor):
        if actor.role != "admin":
            raise APIError(403, "Administrator role required")

    @staticmethod
    def event(db, kind, domain=None, **data):
        db.execute(
            "INSERT INTO event(kind,timestamp,domain,data) VALUES (?,?,?,?)",
            (kind, now(), domain, encode(data)),
        )

    @staticmethod
    def get_domain(db, name):
        row = db.execute("SELECT * FROM domain WHERE name=?", (name,)).fetchone()
        if row is None:
            raise APIError(404, "Domain not found")
        return row

    @staticmethod
    def manages(actor, domain):
        return actor.role == "admin" or (
            actor.role == "publisher" and (
                actor.name == domain["owner"] or actor.name in json.loads(domain["members"])
            )
        )

    @staticmethod
    def can_read(actor, domain_groups, resource):
        access = resource["access"]
        return (not domain_groups or bool(set(actor.groups).intersection(domain_groups))) and (
            access["visibility"] == "organization" or bool(set(actor.groups).intersection(access["groups"]))
        )

    @staticmethod
    def bump(db):
        db.execute("UPDATE metadata SET version=version+1")

    def indexable_domains(self):
        with self.db() as db:
            return [
                row["name"] for row in db.execute(
                    "SELECT name FROM domain WHERE verified=1 AND enabled=1 AND endpoint!='managed:'"
                )
            ]

    def register(self, actor, name, description="", endpoint=None, managed=False):
        if actor.role not in {"publisher", "admin"}:
            raise APIError(403, "Publisher role required")
        name = name.strip().lower() if isinstance(name, str) else name
        if not isinstance(name, str) or len(name) > 253 or not re.fullmatch(DOMAIN_PATTERN, name):
            raise ValueError("Enter a domain such as research.company")
        if not isinstance(description, str) or len(description) > 1000:
            raise ValueError("Invalid description")
        if type(managed) is not bool:
            raise ValueError("Invalid domain type")
        if managed:
            endpoint = "managed:"
        elif endpoint is None:
            if self.website_crawler is None:
                raise ValueError("Website discovery is unavailable")
            endpoint = ""
        else:
            self.fetcher.check(endpoint)
        challenge = identifier()
        with self.db(write=True) as db:
            result = db.execute(
                """INSERT INTO domain(name,owner,description,endpoint,registered_at,challenge,verified,status)
                VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(name) DO NOTHING""",
                (name, actor.name, description, endpoint, now(), challenge, managed, "active" if managed else "pending"),
            )
            if result.rowcount == 0:
                raise APIError(409, "Domain already registered")
        return {"name": name, "verification_token": None if managed else challenge}

    def domains(self, actor):
        with self.db() as db:
            result = []
            for row in db.execute("SELECT * FROM domain ORDER BY name"):
                if not self.manages(actor, row):
                    continue
                domain = dict(row)
                domain["members"] = json.loads(domain["members"])
                domain["groups"] = json.loads(domain["groups"])
                domain.pop("generation")
                domain["website"] = not domain["endpoint"]
                domain["managed"] = domain["endpoint"] == "managed:"
                result.append(domain)
            return result

    def policy(self, actor, name, enabled, groups, members):
        values = (groups, members)
        if not isinstance(enabled, bool) or any(
            not isinstance(items, list) or len(items) > 100 or
            any(not isinstance(item, str) or not item or len(item) > 100 for item in items)
            for items in values
        ):
            raise ValueError("Invalid domain policy")
        with self.db(write=True) as db:
            domain = self.get_domain(db, name)
            if actor.role != "admin" and (
                actor.role != "publisher" or actor.name != domain["owner"]
            ):
                raise APIError(403, "Domain owner or administrator required")
            db.execute(
                """UPDATE domain SET enabled=?, groups=?, members=?, generation=generation+1
                WHERE name=?""",
                (enabled, encode(sorted(set(groups))), encode(sorted(set(members))), name),
            )
            self.bump(db)
        return {"name": name, "enabled": enabled}

    def crawl(self, name, actor=None, verify=False):
        with self.db(write=True) as db:
            domain = self.get_domain(db, name)
            if domain["endpoint"] == "managed:":
                raise APIError(409, "Published resources are indexed when they are saved")
            if verify and domain["endpoint"]:
                self.admin(actor)
            elif verify and actor.role != "admin" and actor.name != domain["owner"]:
                raise APIError(403, "Domain owner or administrator required")
            elif actor is not None and not self.manages(actor, domain):
                raise APIError(403, "Domain manager required")
            if not domain["enabled"] or (not verify and not domain["verified"]):
                raise APIError(409, "Domain must be enabled and verified")
            generation = domain["generation"] + 1
            db.execute("UPDATE domain SET generation=? WHERE name=?", (generation, name))

        try:
            require_proof = verify and not domain["verified"]
            if domain["endpoint"]:
                resources = snapshot(self.fetcher, domain, require_proof=require_proof)
            else:
                resources = self.website_crawler.snapshot(domain, require_proof)
        except (ValueError, OSError, http.client.HTTPException, RecursionError) as error:
            message = str(error)[:300]
            with self.db(write=True) as db:
                if self.get_domain(db, name)["generation"] == generation:
                    db.execute(
                        "UPDATE domain SET status='failed',last_crawl_at=?,error=? WHERE name=?",
                        (now(), message, name),
                    )
                    self.event(db, "crawl.failed", name, error=message)
            raise APIError(422, message) from error

        with self.db(write=True) as db:
            if self.get_domain(db, name)["generation"] != generation:
                raise APIError(409, "A newer crawl or policy update superseded this crawl")
            previous = {
                row["id"]: row for row in db.execute("SELECT * FROM resource WHERE domain=?", (name,))
            }
            counts = dict(indexed=0, updated=0, removed=0)
            for local_id, resource in resources.items():
                key = f"{name}/{local_id}"
                data = encode(resource)
                digest = hashlib.sha256(data.encode()).hexdigest()
                old = previous.pop(key, None)
                if old and (json.loads(old["data"]).get("published") or old["hash"] == digest):
                    continue
                db.execute(
                    """INSERT INTO resource VALUES (?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET hash=excluded.hash,data=excluded.data""",
                    (key, name, digest, data),
                )
                change = "updated" if old else "indexed"
                counts[change] += 1
                self.event(db, f"resource.{change}", name, resource_id=key, hash=digest,
                           manifest_version=resource["manifest_version"])
            for key, old in previous.items():
                if json.loads(old["data"]).get("published"):
                    continue
                db.execute("DELETE FROM resource WHERE id=?", (key,))
                counts["removed"] += 1
                self.event(db, "resource.removed", name, resource_id=key,
                           manifest_version=json.loads(old["data"])["manifest_version"])
            if any(counts.values()):
                self.bump(db)
            db.execute(
                "UPDATE domain SET verified=1,status='indexed',error=NULL,last_crawl_at=? WHERE name=?",
                (now(), name),
            )
            self.event(db, "crawl.completed", name, **counts)
        return counts

    def published_resources(self, actor, name):
        with self.db() as db:
            if not self.manages(actor, self.get_domain(db, name)):
                raise APIError(403, "Domain manager required")
            return [
                json.loads(row["data"]) for row in db.execute(
                    "SELECT data FROM resource WHERE domain=? AND json_extract(data,'$.published')=1 ORDER BY id",
                    (name,),
                )
            ]

    @staticmethod
    def publication(slug, title, description, reference, groups=None, instructions="",
                    keywords=None, negative_keywords=None):
        fields = ((slug, 512), (title, 200), (description, 1000), (reference, 2048))
        if any(not isinstance(value, str) or not value.strip() or len(value) > limit
               for value, limit in fields):
            raise ValueError("Enter a path, title, description and source reference")
        slug, title, description, reference = (value.strip() for value, _ in fields)
        slug = slug.removeprefix("/")
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,99}(?:/[a-zA-Z0-9][a-zA-Z0-9._-]{0,99})*", slug):
            raise ValueError("Enter a path such as Spain/Benefits/Reimbursement")
        if any(not char.isprintable() for char in reference):
            raise ValueError("Invalid source reference")
        if not isinstance(instructions, str) or len(instructions) > 4000:
            raise ValueError("Usage instructions must be at most 4000 characters")

        lists = {}
        for label, values in (("groups", groups), ("keywords", keywords),
                              ("negative_keywords", negative_keywords)):
            values = [] if values is None else values
            if not isinstance(values, list) or len(values) > 30 or any(
                not isinstance(value, str) or not value.strip() or len(value) > 100 for value in values
            ):
                raise ValueError(f"{label} accepts up to 30 entries of 1–100 characters")
            lists[label] = sorted({value.strip() for value in values})

        url = None
        if reference.startswith("https://"):
            https_url(reference.split("#", 1)[0])
            url = reference
        access = {"visibility": "organization"}
        if lists["groups"]:
            access = {"visibility": "restricted", "groups": lists["groups"]}
        return {
            "id": slug, "path": "/" + slug, "type": "resource", "title": title,
            "description": description, "canonical_url": url, "reference": reference if url is None else None,
            "instructions": instructions.strip(), "keywords": lists["keywords"],
            "negative_keywords": lists["negative_keywords"], "access": access,
            "manifest_version": "publisher/1", "published": True,
        }

    def save_publications(self, actor, name, resources, only_new=False):
        with self.db(write=True) as db:
            if not self.manages(actor, self.get_domain(db, name)):
                raise APIError(403, "Domain manager required")
            changed = 0
            for resource in resources:
                key = f"{name}/{resource['id']}"
                data = encode(resource)
                digest = hashlib.sha256(data.encode()).hexdigest()
                existing = db.execute("SELECT hash,data FROM resource WHERE id=?", (key,)).fetchone()
                if existing and only_new:
                    continue
                if existing and not json.loads(existing["data"]).get("published"):
                    raise APIError(409, f"The path {resource['path']} belongs to an indexed resource")
                if existing and existing["hash"] == digest:
                    continue
                db.execute(
                    """INSERT INTO resource VALUES (?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET hash=excluded.hash,data=excluded.data""",
                    (key, name, digest, data),
                )
                change = "updated" if existing else "indexed"
                self.event(db, f"resource.{change}", name, resource_id=key, hash=digest,
                           manifest_version=resource["manifest_version"])
                changed += 1
            if changed:
                self.bump(db)
        return changed

    def publish(self, actor, name, slug, title, description, reference, groups=None,
                instructions="", keywords=None, negative_keywords=None):
        resource = self.publication(slug, title, description, reference, groups, instructions,
                                    keywords, negative_keywords)
        self.save_publications(actor, name, [resource])
        return {"resource_id": f"{name}/{resource['id']}", **resource}

    def publisher_manifest(self, actor, name):
        return {
            "version": "publisher/1", "domain": name,
            "resources": [
                {"slug": row["id"], "title": row["title"], "description": row["description"],
                 "reference": row["canonical_url"] or row["reference"], "groups": row["access"].get("groups", []),
                 "instructions": row.get("instructions", ""), "keywords": row.get("keywords", []),
                 "negative_keywords": row.get("negative_keywords", [])}
                for row in self.published_resources(actor, name)
            ],
        }

    def import_publisher_manifest(self, actor, name, manifest):
        entries = manifest.get("resources")
        if (manifest.get("version") != "publisher/1" or manifest.get("domain") != name
                or not isinstance(entries, list) or len(entries) > 100):
            raise ValueError("Expected this domain's publisher/1 manifest with up to 100 resources")
        try:
            resources = [self.publication(**entry) for entry in entries]
        except TypeError as error:
            raise ValueError("Check the resource fields in the manifest") from error
        if len({resource["id"] for resource in resources}) != len(resources):
            raise ValueError("The manifest contains duplicate resource paths")
        return {"entries": len(resources), "changed": self.save_publications(actor, name, resources)}

    def candidates(self, db, actor):
        results = []
        for row in db.execute("""
            SELECT resource.*, domain.groups FROM resource JOIN domain ON domain.name=resource.domain
            WHERE domain.enabled=1 AND (domain.verified=1 OR json_extract(resource.data,'$.published')=1)
            ORDER BY resource.id
        """):
            resource = json.loads(row["data"])
            if self.can_read(actor, json.loads(row["groups"]), resource):
                results.append({**resource, "resource_id": row["id"], "domain": row["domain"],
                                "content_hash": row["hash"]})
        return results

    def search(self, actor, query, limit=10, mode=None, record=True):
        mode = self.search_mode if mode is None else mode
        if not isinstance(query, str) or not query.strip() or len(query) > 500:
            raise ValueError("Query must have 1–500 characters")
        if type(limit) is not int or not 1 <= limit <= 10:
            raise ValueError("Limit must be an integer from 1 to 10")
        if mode not in ("bm25", "semantic", "hybrid"):
            raise ValueError("Unknown ranking algorithm")
        if mode != "bm25" and self.embedder is None:
            raise APIError(503, "Semantic ranking requires a configured embedding model")
        started = time.monotonic()
        with self.db() as db:
            db.execute("BEGIN")
            version = db.execute("SELECT version FROM metadata").fetchone()[0]
            candidates = self.candidates(db, actor)
        try:
            ranked = rank(query, candidates, mode, self.embedder, self.weights, self.rrf_constant)[:limit]
        except RuntimeError as error:
            raise APIError(503, str(error)) from error
        search_id = identifier() if record else None
        results, details = [], []
        for position, (resource, score) in enumerate(ranked, 1):
            result = {key: resource[key] for key in ("resource_id", "domain", "title", "description", "type")}
            result.update(position=position, url=resource["canonical_url"])
            if resource.get("reference"):
                result["reference"] = resource["reference"]
            if resource.get("instructions"):
                result["instructions"] = resource["instructions"]
            results.append(result)
            details.append({
                **result, "score": score, "manifest_version": resource["manifest_version"],
                "content_hash": resource["content_hash"],
            })
        if record:
            data = {
                "search_id": search_id, "query": query, "agent_id": actor.name,
                "scope": list(actor.groups), "index_version": version, "results": details,
                "algorithm": f"{mode}/2/{self.ranking_revision}", "latency_ms": round((time.monotonic() - started) * 1000, 3),
            }
            with self.db(write=True) as db:
                db.execute("INSERT INTO search VALUES (?,?,?)", (search_id, actor.name, encode(data)))
                self.event(db, "search.executed", **data)
                for result in details:
                    self.event(db, "result.impression", search_id=search_id, **result)
        return {"search_id": search_id, "query": query, "results": results}

    def interact(self, actor, resource_id, search_id, kind):
        if not isinstance(search_id, str) or not isinstance(resource_id, str):
            raise ValueError("Search and resource IDs are required")
        if kind not in {"result.opened", "resource.resolved", "resource.used"}:
            raise ValueError("Unsupported interaction")
        with self.db(write=True) as db:
            event = db.execute(
                "SELECT data FROM search WHERE id=? AND actor=?", (search_id, actor.name)
            ).fetchone()
            results = json.loads(event["data"])["results"] if event else ()
            match = next((result for result in results if result["resource_id"] == resource_id), None)
            row = db.execute("""
                SELECT resource.*,domain.groups FROM resource JOIN domain ON domain.name=resource.domain
                WHERE id=? AND domain.enabled=1
                  AND (domain.verified=1 OR json_extract(resource.data,'$.published')=1)
            """, (resource_id,)).fetchone()
            if match is None or row is None:
                raise APIError(404, "Resource not available for this search")
            resource = json.loads(row["data"])
            if not self.can_read(actor, json.loads(row["groups"]), resource):
                raise APIError(404, "Resource not available for this search")
            insert = db.execute(
                "INSERT OR IGNORE INTO interaction VALUES (?,?,?)", (search_id, resource_id, kind)
            )
            if insert.rowcount:
                self.event(db, kind, row["domain"], search_id=search_id, resource_id=resource_id,
                           position=match["position"], agent_id=actor.name)
        if kind == "resource.resolved":
            resolved = {"resource_id": resource_id, "url": resource["canonical_url"], "type": resource["type"]}
            if resource.get("reference"):
                resolved["reference"] = resource["reference"]
            if resource.get("instructions"):
                resolved["instructions"] = resource["instructions"]
            return resolved
        return {"recorded": True}

    def track_query(self, actor, name, query, track=True):
        if not isinstance(query, str) or not query.strip() or len(query) > 500 or type(track) is not bool:
            raise ValueError("Enter a query of 1–500 characters")
        query = " ".join(query.split())
        key = query.casefold()
        with self.db(write=True) as db:
            if not self.manages(actor, self.get_domain(db, name)):
                raise APIError(403, "Domain manager required")
            if not track:
                db.execute("DELETE FROM tracked_query WHERE domain=? AND query_key=?", (name, key))
            else:
                queries = db.execute("SELECT query_key FROM tracked_query WHERE domain=?", (name,))
                existing = {row["query_key"] for row in queries}
                if key not in existing and len(existing) >= 30:
                    raise APIError(409, "Up to 30 queries can be tracked per domain")
                db.execute("INSERT OR IGNORE INTO tracked_query VALUES (?,?,?)", (name, key, query))
        return {"query": query, "tracked": track}

    def query_positions(self, actor, name):
        with self.db() as db:
            if not self.manages(actor, self.get_domain(db, name)):
                raise APIError(403, "Domain manager required")
            queries = [row["query"] for row in db.execute(
                "SELECT query FROM tracked_query WHERE domain=? ORDER BY query_key", (name,)
            )]
        positions = []
        for query in queries:
            results = self.search(actor, query, record=False)["results"]
            page = next((result for result in results if result["domain"] == name), None)
            positions.append({"query": query, "position": page["position"] if page else None,
                              "page": page["title"] if page else None, "url": page["url"] if page else None})
        return positions

    def analytics(self, actor, name):
        with self.db() as db:
            domain = self.get_domain(db, name)
            if not self.manages(actor, domain):
                raise APIError(403, "Domain manager required")
            rows = db.execute("""
                SELECT kind, COUNT(*) AS count FROM event WHERE domain=?
                GROUP BY kind ORDER BY kind
            """, (name,))
            totals = {row["kind"]: row["count"] for row in rows}
            history = [
                {"timestamp": row["timestamp"], "kind": row["kind"], **json.loads(row["data"])}
                for row in db.execute("""
                    SELECT timestamp,kind,data FROM event WHERE domain=? AND kind LIKE 'crawl.%'
                    ORDER BY sequence DESC LIMIT 20
                """, (name,))
            ]
            visibility = [dict(row) for row in db.execute("""
                SELECT SUBSTR(timestamp,1,10) AS day, COUNT(*) AS impressions,
                       ROUND(AVG(json_extract(data,'$.position')),2) AS average_position
                FROM event WHERE domain=? AND kind='result.impression'
                GROUP BY day ORDER BY day DESC LIMIT 30
            """, (name,))]
        return {"totals": totals, "crawls": history, "visibility": visibility}

    def query_report(self, actor, name):
        queries, resources = {}, {}
        scopes = set(actor.groups)
        with self.db() as db:
            if not self.manages(actor, self.get_domain(db, name)):
                raise APIError(403, "Domain manager required")
            for row in db.execute("SELECT data FROM search ORDER BY rowid"):
                search = json.loads(row["data"])
                if actor.role != "admin" and not scopes.issuperset(search["scope"]):
                    continue
                query = " ".join(search["query"].split())
                stat = queries.setdefault(query.casefold(), {
                    "query": query, "searches": 0, "appearances": 0, "top_three": 0,
                    "position_sum": 0,
                })
                stat["searches"] += 1
                found = [result for result in search["results"] if result["domain"] == name]
                if not found:
                    continue
                best = found[0]["position"]
                stat["appearances"] += 1
                stat["top_three"] += best <= 3
                stat["position_sum"] += best
                for result in found:
                    entry = resources.setdefault(result["resource_id"], {
                        "path": result["resource_id"], "title": result["title"], "impressions": 0,
                        "position_sum": 0,
                    })
                    entry["title"] = result["title"]
                    entry["impressions"] += 1
                    entry["position_sum"] += result["position"]
        for query in queries.values():
            total = query.pop("position_sum")
            query["average_position"] = round(total / query["appearances"], 2) if query["appearances"] else None
        for resource in resources.values():
            resource["average_position"] = round(resource.pop("position_sum") / resource["impressions"], 2)
        return {
            "queries": sorted(queries.values(), key=lambda row: (-row["searches"], row["query"].casefold())),
            "resources": sorted(resources.values(), key=lambda row: (-row["impressions"], row["path"])),
        }

    def audit(self, actor):
        self.admin(actor)
        with self.db() as db:
            return [
                {"timestamp": row["timestamp"], "kind": row["kind"], **json.loads(row["data"])}
                for row in db.execute("SELECT * FROM event ORDER BY sequence DESC LIMIT 100")
            ]
