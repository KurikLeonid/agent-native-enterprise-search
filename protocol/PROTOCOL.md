# knowledge.json publishing protocol

Version 0.1. The accompanying [JSON Schema](knowledge.schema.json) is the field reference. Publishers operate an HTTPS endpoint serving UTF-8 JSON. The virtual domain is the registered publishing namespace and can differ from the endpoint host.

## Registration and ownership

1. A publisher registers a virtual domain and an approved HTTPS manifest endpoint.
2. The registry returns a random verification token. Add it as `verification_token` in the root manifest.
3. An administrator verifies the claim. A successful verification checks the root challenge and indexes the manifest snapshot. The challenge can then be removed from the manifest.
4. The verified owner can delegate reindexing and analytics access to named publisher accounts. Owners can also restrict the domain to organization groups or disable discovery.

## Resource representations

Publish the full listing of discoverable resources under `resources`, using the allowed type values in the schema. Use the same `id` across edits and URL migrations so visibility history remains attached to it. IDs and paths must be unique within the domain. The index key is `<virtual-domain>/<id>`.

A resource's title, description, capabilities and limitations describe what an agent can find or do at its canonical HTTPS URL. The URL points to the original resource. Use an organization-approved hostname and omit credentials or secrets from published metadata and URLs. Original systems perform their own authorization when accessed.

Visibility `organization` grants search visibility to authenticated users who pass the domain policy. Visibility `restricted` requires at least one matching resource group in addition to the domain policy. Set `index: false` or remove the entry to withdraw it when the next valid crawl commits. `updated_at` is an optional RFC 3339 timestamp supplied by the publisher.

## Snapshot pagination and incremental indexing

For larger domains, set `next` to an absolute, same-origin HTTPS manifest URL. Every page supplies the same domain and declares its protocol version. Each URL must be approved by the operator. End the chain by omitting `next`. The reference crawler accepts up to 16 pages, 1,000 entries and 2 MiB per page, and 16 MiB per snapshot.

A page chain represents one complete snapshot. Publish paginated sets atomically by writing immutable pages and switching the root to reference the new set. The crawler validates every page before committing the snapshot, compares canonical resource hashes, and applies additions, changes and removals in a single transaction. Failed crawls retain the last successful snapshot. An owner can disable a domain immediately when needed.

Consumers dispatch by `protocol_version`. Version 0.1 consumers accept 0.1 manifests and reject unknown versions. Future consumers should retain supported prior validators and normalize supported representations to a common index model.
