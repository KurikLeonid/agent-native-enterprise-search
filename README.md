# Agent-native Enterprise Search

A search engine for an internal internet. Publishers register a domain and publish searchable descriptions of resources under it. A domain can also discover website pages through crawling. Agents submit a query and receive up to ten ranked resources they can access. Publishers save queries and see where their domains appear.

## Run locally

Requires Python 3.11+ with SQLite. The core MVP has no third-party dependencies.

```sh
python3 -m enterprise_search --demo serve --port 8765
```

Open [Search](http://127.0.0.1:8765/search) or the [Publisher Console](http://127.0.0.1:8765/publisher-consol). The alternate spelling `/publish-consol` also opens the console. Use one of these credentials in the local demo.

| Token | Identity |
| --- | --- |
| `demo-publisher` | Owner of `research.company` |
| `demo-agent` | Agent with organization-wide discovery |
| `demo-finance` | Agent with Finance group access |
| `demo-admin` | Administrator and owner of the Finance and Engineering demo domains |

Demo URLs use reserved example domains. The manifests, index, ranking and telemetry are functional. The CLI creates a local SQLite database. Pass `--db <path>` before the subcommand to choose a location.

### Load example catalogs

```sh
python3 -m enterprise_search --demo seed-examples
```

Sign in as `demo-publisher` to see the HR, IT and Oracle catalogs, their nested resource paths, tracked queries and simulated search traffic. Try **taxi allowance Spain**, **reset VPN access**, or **create supplier invoice**. The example links, references and traffic are synthetic. Re-running the command skips existing resources and previously recorded sample searches.

### Publish a resource

1. Sign in as `demo-publisher` and register `oracle.company` as a **Resource catalog**, or select a domain you manage.
2. Open **Published resources → Add resource**. Enter a path such as `Spain/Benefits/Reimbursement`, a title, a search description and the address of the original resource. Use an HTTPS link or a reference such as `oracle-mcp#create_invoice`.
3. Publish and search using the words in the description. The entry is available immediately to matching identities. Add allowed groups to limit visibility, or leave them blank to inherit organization and domain access.

The catalog stores the description, address and optional **How to use** instructions. Put discoverability terms in **Keywords**. A matching negative keyword phrase excludes that resource from the ranked results. The agent uses its existing access to the original source. Resource catalogs are local namespaces and do not require a live website.

Export the domain's versioned JSON from **Domain manifest** to inspect or edit the resource map. Import merges rows by path in one transaction. Paths omitted from the import remain published. The web and agent search APIs use the same published records.

### Optimize visibility

The **Search queries** report groups recorded human and API searches by query. It shows total searches, domain appearances in the top ten and top three, and the average best rank when the domain appeared. Queries where the domain did not appear are visible in the same report. Publishers see groups of searches within their authorized search scope, without searcher identities. **Most visible resources** shows impressions and average rank for individual resources. **Tracked queries** previews current rankings separately from traffic history.

### Track a query in the demo

1. Sign in as `demo-publisher` and select `research.company`.
2. Add **compare competitor pricing** under **Tracked queries**. The domain’s first matching page appears with its position in the global top ten for your access scope.
3. Add **competitive intelligence**. It starts outside the top ten. Add `Competitive intelligence` to the capabilities of `competitor-analysis` in `demo/research.json` and click **Reindex domain**. The same tracked query now shows the matching page and its rank.
4. Open **Search** in the header and run the same queries to inspect the full result lists. A tracked position check does not create search impressions.

Run the repeatable benchmark before and after the edit.

```sh
python3 -m enterprise_search --demo benchmark --limit 3
python3 -m unittest discover -s tests -v
```

The benchmark takes a JSON array of labeled queries with relevant stable IDs. It reports mean reciprocal rank, recall, nDCG and mean latency at the chosen cutoff, alongside per-query results. Benchmarks use the configured identity's access and leave production search statistics alone.

## REST and MCP

Send a bearer token in the Authorization header. An example REST request follows.

```sh
curl -sS http://127.0.0.1:8765/api/search \
  -H 'Authorization: Bearer demo-agent' \
  -H 'Content-Type: application/json' \
  -d '{"query":"compare competitor pricing"}'
```

| Method | Route | Request |
| --- | --- | --- |
| POST | `/api/search` | `query` |
| POST | `/api/resolve` | `resource_id`, `search_id` |
| POST | `/api/interactions` | `resource_id`, `search_id`, `kind` (`result.opened` or `resource.used`) |
| GET | `/api/domains` | Managed domains |
| POST | `/api/domains` | `name`, optional `description`, optional `managed` (defaults to true) |
| GET | `/api/domains/{name}/resources` | Publisher-managed resource entries |
| POST | `/api/domains/{name}/resources` | `slug`, `title`, `description`, `reference`, optional `groups`. Creates or updates an entry |
| POST | `/api/domains/{name}/verify` | Empty body or `{}`. Domain owner or administrator |
| POST | `/api/domains/{name}/crawl` | Empty body or `{}`. Verified domain managers or administrators |
| POST | `/api/domains/{name}/policy` | `enabled`, `groups`, `members`. Verified owner or administrator |
| GET/POST | `/api/domains/{name}/manifest` | Export or merge a `publisher/1` resource map |
| GET | `/api/domains/{name}/query-report` | Query counts and domain/resource visibility aggregates |
| GET | `/api/domains/{name}/analytics` | Domain traffic and crawl aggregates |
| GET | `/api/domains/{name}/queries` | Saved queries and current best position in caller’s search scope |
| POST | `/api/domains/{name}/queries` | `query`, optional `track: false` to remove it |
| GET | `/api/audit` | Most recent 100 telemetry events. Administrator only |

Register a local stdio MCP server with command `python3` and arguments `-m enterprise_search --demo mcp`. Set the client's working directory to the project root and set `ENTERPRISE_SEARCH_TOKEN` to the desired identity. Pass the same configuration and database path to both adapters to share the index. The MCP server supports the handshake-based revisions through 2025-11-25 and provides `search`, `resolve` and `report_interaction`.

## Configure a private instance

Run with `--config /absolute/path/config.json` in place of `--demo`. Start from [the example configuration](config.example.json) and use separate randomly generated bearer tokens of at least 24 characters per identity. Keep the configuration and SQLite database private. The REST server binds to loopback. Scheduled reindexing defaults to every five minutes and `serve --crawl-interval 0` disables the scheduler.

Choose **Crawl a website** to register a hostname such as `research.company`. Include the exact hostname in `website_allowlist` before verifying and crawling it. The publisher places their verification token in the plain-text file `/.well-known/enterprise-search-verification.txt` on that host and clicks **Verify and index**. The crawler starts from the HTTPS home page, discovers same-host links and simple XML sitemaps, and reads page titles and meta descriptions. It respects robots crawl rules and page indexing directives. It supports up to 30 page requests per crawl, static HTML and public-IP HTTPS endpoints. Host each site’s pages on its registered HTTPS domain. Network or server failure preserves the previous successful snapshot.

Older domains that already use a publishing manifest and preloaded demo domains continue to use their existing source. See the [manifest protocol](protocol/PROTOCOL.md) for those sources.

BM25 uses configurable field weights. Set `ollama_embedding_model` to an installed embedding model on the local Ollama instance to enable `semantic` and `hybrid`. Configure `search_mode` on the server to choose what backs the query endpoint. Set `ollama_port` if needed. The optional provider uses published fields for resource embeddings and caches vectors in memory. Hybrid uses reciprocal rank fusion with a configurable `rrf_constant`. The benchmark can compare all three modes via `--modes bm25 semantic hybrid`.

## Module boundaries

- `pages.py` handles site verification, link and sitemap discovery, and HTML metadata extraction.
- `manifest.py` handles bounded HTTPS fetching and compatibility with existing manifest snapshots.
- `store.py` handles the registry, policies, incremental index, search history and interactions.
- `ranking.py` handles field-weighted BM25, the optional embedding provider and hybrid fusion.
- `http_api.py` and `mcp_stdio.py` expose the same authorized search service.
- `console.*` shows domain status, crawls, impressions, average position, explicit interactions and positions for publisher-tracked queries.
- `benchmark.py` compares ranking strategies and publishing changes using relevance judgments.

The MVP ranks over the authorized metadata corpus in SQLite and Python. It targets a local prototype workload. Publishers set their own tracked queries. Publishers see scoped aggregates per query. Individual search events and searcher identities remain administrator-only. Establish data retention and search log permissions before collecting enterprise queries.
