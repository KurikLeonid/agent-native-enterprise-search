let token = "";
let identity;
let selection;
let refreshVersion = 0;
let editorDomain;
let report = [];
let reportPage = 0;

function table(container, headers, rows, empty) {
  container.replaceChildren();
  if (!rows.length) {
    container.append(node("p", empty, "muted"));
    return;
  }
  const element = node("table", "");
  const header = element.createTHead().insertRow();
  for (const label of headers) header.append(node("th", label));
  const body = element.createTBody();
  for (const values of rows) {
    const row = body.insertRow();
    for (const value of values) {
      const cell = node("td", "");
      cell.append(value instanceof Node ? value : String(value));
      row.append(cell);
    }
  }
  container.append(element);
}

function domainPath(name, actionName) {
  return "/api/domains/" + encodeURIComponent(name) + "/" + actionName;
}

function timestamp(value) {
  return value ? new Date(value).toLocaleString() : "Never";
}

async function refresh() {
  const version = ++refreshVersion;
  const domains = await api("/api/domains");
  if (version !== refreshVersion) return;
  const active = domains.find((domain) => domain.name === selection) || domains[0];
  selection = active?.name;
  byId("domains").replaceChildren();
  for (const domain of domains) {
    const row = node("div", "", "domain-row");
    const button = node("button", domain.name, "quiet");
    button.setAttribute("aria-pressed", domain.name === selection);
    action(button, "click", async () => {
      selection = domain.name;
      await refresh();
    });
    row.append(button, node("small", domain.enabled ? domain.status : "disabled"));
    byId("domains").append(row);
  }
  byId("selected").hidden = !active;
  if (!active) {
    byId("domains").append(node("p", "No managed domains.", "muted"));
    return;
  }
  byId("domain-name").textContent = active.name;
  byId("domain-meta").textContent = active.managed
    ? active.description
    : [active.description, "Last crawl " + timestamp(active.last_crawl_at)].filter(Boolean).join(" · ");
  if (editorDomain !== active.name) {
    resetResourceEditor();
    editorDomain = active.name;
    byId("filter-queries").value = "";
    byId("appeared-only").checked = false;
    byId("manifest-status").textContent = "";
    reportPage = 0;
  }
  byId("domain-error").textContent = active.error || "";
  byId("challenge").hidden = Boolean(active.verified);
  byId("challenge-value").value = active.challenge;
  byId("challenge-instructions").textContent = active.website
    ? "Put this token in /.well-known/enterprise-search-verification.txt on your site."
    : "Put this token in the existing domain verification field.";
  byId("crawl").hidden = active.managed || !active.verified || !active.enabled;
  byId("verify").hidden = Boolean(active.verified) || (identity.role !== "admin" && (!active.website || identity.name !== active.owner)) || !active.enabled;
  byId("policy-editor").hidden = identity.role !== "admin" && identity.name !== active.owner;
  const fields = byId("policy").elements;
  fields.enabled.checked = Boolean(active.enabled);
  fields.groups.value = active.groups.join(", ");
  fields.members.value = active.members.join(", ");
  for (const id of ["metrics", "tracked-queries", "history", "visibility", "published-resources", "query-report", "query-pages", "resource-report"]) {
    byId(id).replaceChildren();
  }
  const [analytics, queries, resources, performance] = await Promise.all([
    api(domainPath(active.name, "analytics")),
    api(domainPath(active.name, "queries")),
    api(domainPath(active.name, "resources")),
    api(domainPath(active.name, "query-report")),
  ]);
  if (version !== refreshVersion) return;
  report = performance.queries;
  renderQueryReport();
  table(byId("resource-report"), ["Resource", "Impressions", "Avg. rank"],
    performance.resources.map((row) => [row.path, row.impressions, row.average_position]),
    "No resources have appeared in searches.");
  renderDomainMap(active.name, resources);
  const metrics = {
    "result.impression": "Impressions", "result.opened": "Opens",
    "resource.resolved": "Resolutions", "resource.used": "Reported uses",
  };
  for (const [kind, label] of Object.entries(metrics)) {
    const metric = node("div", "", "metric");
    metric.append(node("strong", analytics.totals[kind] || 0), node("small", label));
    byId("metrics").append(metric);
  }
  table(byId("tracked-queries"), ["Query", "Position", "Best resource", ""], queries.map((row) => {
    const remove = node("button", "Remove", "quiet");
    remove.setAttribute("aria-label", "Stop tracking " + row.query);
    action(remove, "click", async () => {
      await api(domainPath(active.name, "queries"), {query: row.query, track: false});
      await refresh();
    });
    let page = row.page || "—";
    if (row.url) {
      page = node("a", row.page);
      page.href = row.url;
    }
    return [row.query, row.position ?? "Outside top 10", page, remove];
  }), "Add a query to see your domain’s position.");
  table(byId("visibility"), ["Date (UTC)", "Impressions", "Avg. rank"], analytics.visibility.map((row) =>
    [row.day, row.impressions, row.average_position]), "No impressions yet.");
  table(byId("history"), ["Time", "Result"], analytics.crawls.map((row) => [
    timestamp(row.timestamp),
    row.error ?? (row.indexed + " indexed · " + row.updated + " updated · " + row.removed + " removed"),
  ]), "No crawls recorded.");
}


async function signIn(value) {
  token = value;
  identity = await api("/api/me");
  sessionStorage.setItem(ACCESS_KEY, token);
  byId("login").reset();
  byId("login").hidden = true;
  byId("account").hidden = false;
  byId("workspace").hidden = false;
  byId("identity").textContent = identity.name;
  byId("registration").hidden = identity.role === "agent";
  await refresh();
}

action(byId("login"), "submit", async () => signIn(formData("login").token.trim()));
const savedToken = sessionStorage.getItem(ACCESS_KEY);
if (savedToken) signIn(savedToken).catch((error) => { byId("status").textContent = error.message; });

action(byId("signout"), "click", async () => {
  refreshVersion++;
  token = "";
  selection = undefined;
  editorDomain = undefined;
  resetResourceEditor();
  byId("account").hidden = true;
  byId("workspace").hidden = true;
  byId("login").hidden = false;
  sessionStorage.removeItem(ACCESS_KEY);
});

action(byId("refresh"), "click", refresh);
action(byId("register"), "submit", async () => {
  const {name, description, domain_type} = formData("register");
  const result = await api("/api/domains", {name, description, managed: domain_type === "managed"});
  selection = result.name;
  byId("register").reset();
  await refresh();
});
for (const name of ["crawl", "verify"]) {
  action(byId(name), "click", async () => {
    try {
      await api(domainPath(selection, name), {});
    } finally {
      await refresh();
    }
  });
}
function resetResourceEditor() {
  const form = byId("publish-resource");
  form.reset();
  form.elements.slug.readOnly = false;
  byId("cancel-resource").hidden = true;
  byId("resource-editor").open = false;
}

action(byId("cancel-resource"), "click", async () => resetResourceEditor());
action(byId("publish-resource"), "submit", async () => {
  const {groups, keywords, negative_keywords, ...resource} = formData("publish-resource");
  const domain = selection;
  await api(domainPath(domain, "resources"), {
    ...resource, groups: terms(groups), keywords: terms(keywords), negative_keywords: terms(negative_keywords),
  });
  if (selection === domain) resetResourceEditor();
  await refresh();
});
action(byId("track-query"), "submit", async () => {
  await api(domainPath(selection, "queries"), formData("track-query"));
  byId("track-query").reset();
  await refresh();
});
action(byId("policy"), "submit", async () => {
  const policy = formData("policy");
  const list = (value) => value.split(",").map((item) => item.trim()).filter(Boolean);
  await api(domainPath(selection, "policy"), {
    enabled: policy.enabled === "on", groups: list(policy.groups), members: list(policy.members),
  });
  await refresh();
});
function renderDomainMap(domain, resources) {
  const target = byId("published-resources");
  target.replaceChildren();
  if (!resources.length) {
    target.append(node("p", "No published resources.", "muted"));
    return;
  }
  const tree = {children: new Map()};
  for (const resource of resources) {
    let branch = tree;
    for (const segment of resource.id.split("/")) {
      if (!branch.children.has(segment)) branch.children.set(segment, {children: new Map()});
      branch = branch.children.get(segment);
    }
    branch.resource = resource;
  }
  target.append(node("strong", domain));
  target.append(renderBranches(tree.children));
}

function renderBranches(branches) {
  const list = node("ul", "", "domain-map");
  for (const [segment, branch] of branches) {
    const item = node("li", "");
    const row = node("div", "", "domain-map-row");
    row.append(node("span", segment));
    if (branch.resource) {
      const resource = branch.resource;
      const edit = node("button", "Edit", "quiet");
      edit.setAttribute("aria-label", "Edit " + resource.title);
      action(edit, "click", async () => {
        const fields = byId("publish-resource").elements;
        fields.slug.value = resource.id;
        fields.slug.readOnly = true;
        fields.title.value = resource.title;
        fields.description.value = resource.description;
        fields.reference.value = resource.canonical_url || resource.reference;
        fields.instructions.value = resource.instructions || "";
        fields.keywords.value = (resource.keywords || []).join(", ");
        fields.negative_keywords.value = (resource.negative_keywords || []).join(", ");
        fields.groups.value = (resource.access.groups || []).join(", ");
        byId("resource-editor").open = true;
        byId("cancel-resource").hidden = false;
        fields.title.focus();
      });
      const source = node("small", resource.title + " · " + (resource.canonical_url || resource.reference));
      row.append(source, edit);
    }
    item.append(row);
    if (branch.children.size) item.append(renderBranches(branch.children));
    list.append(item);
  }
  return list;
}

function renderQueryReport() {
  const filter = byId("filter-queries").value.trim().toLowerCase();
  const onlyAppearances = byId("appeared-only").checked;
  const rows = report.filter((row) => row.query.toLowerCase().includes(filter)
    && (!onlyAppearances || row.appearances > 0));
  const size = 15;
  const pages = Math.ceil(rows.length / size);
  reportPage = Math.max(0, Math.min(reportPage, pages - 1));
  table(byId("query-report"), ["Query", "Searches", "Top 10", "Top 3", "Avg. best rank"],
    rows.slice(reportPage * size, (reportPage + 1) * size).map((row) =>
      [row.query, row.searches, row.appearances, row.top_three, row.average_position ?? "—"]),
    "No matching queries in your search scope.");
  const controls = byId("query-pages");
  controls.replaceChildren();
  if (pages <= 1) return;
  for (const [label, change] of [["Previous", -1], ["Next", 1]]) {
    const button = node("button", label, "quiet");
    button.disabled = reportPage + change < 0 || reportPage + change >= pages;
    button.addEventListener("click", () => {
      reportPage += change;
      renderQueryReport();
    });
    controls.append(button);
  }
  controls.append(node("small", (reportPage + 1) + " / " + pages));
}

for (const id of ["filter-queries", "appeared-only"]) {
  byId(id).addEventListener("input", () => {
    reportPage = 0;
    renderQueryReport();
  });
}

action(byId("export-manifest"), "click", async () => {
  const domain = selection;
  const data = await api(domainPath(domain, "manifest"));
  const file = new Blob([JSON.stringify(data, null, 2)], {type: "application/json"});
  const link = node("a", "");
  link.href = URL.createObjectURL(file);
  link.download = domain + ".json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
});

action(byId("import-manifest"), "submit", async () => {
  const domain = selection;
  const file = formData("import-manifest").file;
  if (!file?.size || file.size > 2 * 1024 * 1024) throw new Error("Choose a JSON file of up to 2 MiB.");
  const entries = JSON.parse(await file.text());
  const result = await api(domainPath(domain, "manifest"), entries);
  if (selection === domain) {
    byId("import-manifest").reset();
    byId("manifest-status").textContent = result.changed + " entries updated.";
  }
  await refresh();
});
