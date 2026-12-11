const byId = (id) => document.getElementById(id);
const formData = (id) => Object.fromEntries(new FormData(byId(id)));
const ACCESS_KEY = "enterprise-search-access";
const terms = (input) => input.split(",").map((value) => value.trim()).filter(Boolean);

function node(tag, value, className) {
  const element = document.createElement(tag);
  element.textContent = value;
  if (className) element.className = className;
  return element;
}

async function api(path, body) {
  const response = await fetch(path, {
    method: body === undefined ? "GET" : "POST",
    headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error);
  return result;
}

function action(element, eventName, work) {
  element.addEventListener(eventName, async (event) => {
    event.preventDefault();
    byId("status").textContent = "";
    const button = event.submitter || element;
    button.disabled = true;
    try {
      await work();
    } catch (error) {
      byId("status").textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
}

