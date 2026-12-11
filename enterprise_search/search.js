let token = "";
let searchVersion = 0;

async function signIn(value) {
  token = value;
  try {
    const identity = await api("/api/me");
    sessionStorage.setItem(ACCESS_KEY, token);
    byId("identity").textContent = identity.name;
    byId("account").hidden = false;
    byId("login").hidden = true;
    byId("login").reset();
  } catch (error) {
    token = "";
    sessionStorage.removeItem(ACCESS_KEY);
    byId("login").hidden = false;
    throw error;
  }
}

async function runSearch() {
  if (!token) {
    byId("login").hidden = false;
    byId("login").elements.token.focus();
    return;
  }
  const version = ++searchVersion;
  const result = await api("/api/search", formData("search"));
  if (version !== searchVersion) return;
  const target = byId("results");
  target.replaceChildren();
  document.body.classList.add("has-results");
  if (!result.results.length) {
    target.append(node("p", "No accessible matches.", "muted"));
    return;
  }
  for (const entry of result.results) {
    const item = node("article", "", "result");
    const heading = node("h2", entry.title);
    if (entry.url) {
      const link = node("a", entry.title);
      link.href = entry.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.addEventListener("click", async () => {
        try {
          await api("/api/interactions", {
            search_id: result.search_id, resource_id: entry.resource_id, kind: "result.opened",
          });
        } catch (error) {
          byId("status").textContent = error.message;
        }
      });
      heading.replaceChildren(link);
    }
    item.append(node("small", entry.resource_id), heading, node("p", entry.description));
    if (entry.reference) item.append(node("small", entry.reference));
    if (entry.instructions) {
      const instructions = node("details", "");
      instructions.append(node("summary", "How to use"), node("p", entry.instructions));
      item.append(instructions);
    }
    target.append(item);
  }
}

action(byId("search"), "submit", runSearch);
action(byId("login"), "submit", async () => {
  await signIn(formData("login").token.trim());
  if (formData("search").query.trim()) await runSearch();
});
action(byId("signout"), "click", async () => {
  searchVersion++;
  token = "";
  sessionStorage.removeItem(ACCESS_KEY);
  byId("account").hidden = true;
  byId("results").replaceChildren();
  document.body.classList.remove("has-results");
});

const savedToken = sessionStorage.getItem(ACCESS_KEY);
if (savedToken) signIn(savedToken).catch((error) => { byId("status").textContent = error.message; });
