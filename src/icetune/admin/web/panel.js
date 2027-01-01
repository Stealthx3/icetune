// SPDX-License-Identifier: GPL-3.0-or-later
// The panel's page. Everything it shows goes in as text, never as HTML.
"use strict";

const $ = (id) => document.getElementById(id);
const SCOPES = {
  catalogue: "Search and browse", stream: "Play", download: "Download (not built yet)",
  record: "Record (not built yet)", import: "Import playlists (not built yet)",
};
const EVERY = 5000;
const KEY = "icetune-key";
const GONE = "IceTune can't be reached.";
let state = null;
let shown = {};

function make(tag, attributes = {}, ...children) {
  const element = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) {
    if (name === "onclick" || name === "onsubmit") element[name] = value;
    else if (value === true) element.setAttribute(name, "");
    else if (value !== false && value != null) element.setAttribute(name, value);
  }
  element.append(...children.filter((child) => child != null));
  return element;
}

const when = (seconds) => new Date(seconds * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });

function say(text) {
  $("message").textContent = text || "";
  $("message").hidden = !text;
}

async function ask(method, path, body, again = true) {
  // Other services on this server get the cookie, too. This key stays with this port, and only both together count.
  const key = localStorage.getItem(KEY) || "";
  const options = { method, cache: "no-store", headers: { "X-IceTune-Key": key } };
  if (body !== undefined) {
    options.body = JSON.stringify(body);
    options.headers["Content-Type"] = "application/json";
  }
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new Error(GONE);
  }
  const answer = await response.json().catch(() => ({}));
  if (response.status === 401) {
    const now = localStorage.getItem(KEY) || "";
    if (now !== key && now && again) return ask(method, path, body, false);  // another tab signed in meanwhile
    if (now === key) localStorage.removeItem(KEY);
    signedOut();
  }
  if (!response.ok) {
    throw Object.assign(new Error(answer.error || `IceTune answered ${response.status}.`), { fields: answer.fields, before: answer.before });
  }
  return answer;
}

const visible = (element) => element.isConnected && element.getClientRects().length > 0;
let problems = 0;

// Shows what went wrong where it happened: at the fields it is about, or below the form or button.
function report(element, error) {
  if (!visible(element)) { say(error.message); return; }
  const note = (text) => make("p", { class: "problem", role: "alert", id: `problem-${problems += 1}` }, text);
  const wrong = Object.entries(error.fields || {}).map(([name, text]) =>
    [element.querySelector(`[data-field="${CSS.escape(name)}"]`), text]);
  if (!wrong.length || wrong.some(([field]) => !field)) {
    if (element.matches("form")) element.append(note(error.message));
    else if (element.closest("li")) element.closest("li").append(note(error.message));
    else element.after(note(error.message));
    return;
  }
  for (const [field, text] of wrong) {
    const problem = note(text[0].toUpperCase() + text.slice(1));
    field.after(problem);
    field.setAttribute("aria-invalid", "true");
    field.dataset.described = field.getAttribute("aria-describedby") || "";
    field.setAttribute("aria-describedby", `${problem.id} ${field.dataset.described}`.trim());
  }
  const first = wrong[0][0];
  (first.matches("fieldset") ? first.querySelector("input") : first).focus();
}

function forget(element) {
  const place = element.closest("li, section") || element;
  place.querySelectorAll("[role=alert].problem").forEach((problem) => problem.remove());
  place.querySelectorAll("[aria-invalid]").forEach((field) => {
    field.removeAttribute("aria-invalid");
    if (field.dataset.described) field.setAttribute("aria-describedby", field.dataset.described);
    else field.removeAttribute("aria-describedby");
  });
}

// Runs what a button or form does, once at a time, and shows what went wrong.
async function act(element, work) {
  const buttons = element.matches("button") ? [element] : [...element.querySelectorAll("button")];
  const section = element.closest("section");
  buttons.forEach((button) => { button.disabled = true; });
  say("");
  forget(element);
  let problem = null;
  try {
    await work();
  } catch (error) {
    problem = error;
  }
  buttons.forEach((button) => { button.disabled = false; });
  if (problem) report(element, problem);
  // Whoever uses the keyboard goes on where they were, or at the section's title if that is gone.
  if (document.activeElement && document.activeElement !== document.body && visible(document.activeElement)) return;
  if (buttons[0] && visible(buttons[0])) buttons[0].focus();
  else if (section && visible(section)) section.querySelector("h2").focus();
  else $(state ? "apps-title" : "code").focus();
}

const button = (text, work, label) => make("button", {
  type: "button", "aria-label": label, onclick: (event) => act(event.currentTarget, work),
}, text);

function signedOut() {
  state = null;
  shown = {};
  for (const id of ["clients", "instances", "sessions", "log", "scopes", "instance-form", "token-value", "new-code"]) {
    $(id).replaceChildren();
  }
  $("token").hidden = $("new-code").hidden = $("panel").hidden = $("sign-out").hidden = true;
  $("version").textContent = $("token-copied").textContent = "";
  $("signing-in").hidden = false;
}

async function refresh(poll = false) {
  state = await ask("GET", poll ? "/api/state?poll" : "/api/state");
  $("signing-in").hidden = true;
  $("panel").hidden = $("sign-out").hidden = false;
  $("version").textContent = state.version;
  $("warning").textContent = state.warning || "";
  $("warning").hidden = !state.warning;
  $("network").textContent = state.network || "";
  $("network").hidden = !state.network;
  showHome(state.home);
  $("register").textContent = state.register || "";
  $("register").hidden = !state.register;
  $("runner").hidden = state.runner === "ok";
  part("scopes", state.scopes, showScopes);
  part("clients", state.clients, showClients);
  part("instances", state.instances, showInstances);
  part("instance-form", [state.connectors, state.instances.map((it) => it.connector)], showAdding);
  part("sessions", state.sessions.map(({ used, ...rest }) => rest), () => showSessions(state.sessions));
  part("log", state.log, showLog);
}

// The addresses that connectors never reach because they are taken for the home's.
function showHome(home) {
  const from = (it) => (it.name ? ` (${it.name}, looked up ${when(it.at)})` : "");
  $("home").textContent = home.length ? `Taken for your home's public address: ${
    home.map((it) => it.address + from(it)).join(", ")}. If that isn't yours any more, correct ICETUNE_OWN_NETWORKS.` : "";
  $("home").hidden = !home.length;
}

// Draws a part again only when it changed, and never under a form that someone has open.
function part(id, data, draw) {
  const text = JSON.stringify(data);
  const open = id === "instance-form" ? $("instance-adding").open : $(id).querySelector("form");
  if (shown[id] === text || open) return;
  shown[id] = text;
  draw(data);
}

function list(id, rows, empty) {
  $(id).replaceChildren(rows.length ? make("ul", { class: "list" }, ...rows) : make("p", { class: "quiet" }, empty));
}

// Apps

function showScopes(scopes) {
  $("scopes").replaceChildren(...scopes.map((scope) => make("label", { class: "check" },
    make("input", { type: "checkbox", name: "scope", value: scope, checked: ["catalogue", "stream"].includes(scope) }),
    ` ${SCOPES[scope] || scope}`)));
}

function showClients(clients) {
  list("clients", clients.map((it) => make("li", {},
    make("span", { class: "grow" }, make("strong", {}, it.name), " ",
      make("span", { class: "quiet" }, it.scopes.map((scope) => (SCOPES[scope] || scope)).join(", "))),
    button("Remove", async () => {
      if (!confirm(`Remove ${it.name}? It can't use IceTune any more, and what it plays stops.`)) return;
      await ask("DELETE", `/api/clients/${it.id}`);
      await refresh();
    }, `Remove ${it.name}`))), "No app yet.");
}

$("client-form").onsubmit = (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  act(form, async () => {
    const name = form.elements.name.value;
    const scopes = [...form.querySelectorAll("[name=scope]:checked")].map((box) => box.value);
    const made = await ask("POST", "/api/clients", { name, scopes });
    $("token-for").textContent = `The token for ${name}. Copy it now: it isn't shown again.`;
    $("token-value").textContent = made.token;
    $("token-copied").textContent = "";
    $("token").hidden = false;
    form.reset();
    form.closest("details").open = false;
    $("token-copy").focus();
    await refresh();
  });
};

$("token-copy").onclick = () => {
  // The clipboard works only over HTTPS and on the server itself. Elsewhere the token is selected instead.
  const tell = (text) => { $("token-copied").textContent = text; };
  const select = () => {
    getSelection().selectAllChildren($("token-value"));
    tell("The token is selected. Copy it with your browser.");
  };
  tell("");
  if (navigator.clipboard) {
    navigator.clipboard.writeText($("token-value").textContent).then(() => tell("Copied."), select);
  } else select();
};

$("token-done").onclick = () => {
  $("token-value").textContent = $("token-copied").textContent = "";
  $("token").hidden = true;
  $("apps-title").focus();
};

// Connectors

// The fields for a connector's settings, from its manifest. `known` is an instance that is being changed.
function fields(prefix, connector, known) {
  return connector.settings.flatMap((setting) => {
    const id = `${prefix}-${setting.key}`;
    const value = known?.settings[setting.key] ?? (known ? undefined : setting.default);
    const address = known?.addresses[setting.key];
    const help = [setting.help, address ? `Set now: ${address} To change it, enter the whole address.` : null].filter(Boolean).join(" ");
    const hint = help ? make("span", { class: "quiet", id: `${id}-help` }, help) : null;
    const common = { id, "data-key": setting.key, "data-type": setting.type, "data-field": `settings.${setting.key}`,
      "aria-describedby": hint ? `${id}-help` : null };
    let field, clearing = null;
    if (setting.type === "boolean") {
      field = make("select", common, ...[["", "As the connector has it"], ["true", "Yes"], ["false", "No"]].map(
        ([key, text]) => make("option", { value: key, selected: key === String(value ?? "") }, text)));
    } else if (setting.type === "choice") {
      field = make("select", common, make("option", { value: "" }, "As the connector has it"),
        ...setting.choices.map((it) => make("option", { value: it.value, selected: it.value === value },
          it.label || it.value)));
    } else {
      const secret = setting.type === "secret";
      const set = known?.secrets.includes(setting.key);
      field = make("input", { ...common, type: secret ? "password" : setting.type === "integer" ? "number" : "text",
        value: secret || set ? null : value, min: setting.minimum, max: setting.maximum, autocomplete: "off",
        placeholder: set ? "Set. Empty keeps it" : setting.default, required: Boolean(setting.required) && !set
          && setting.default === undefined });
      if (set && !setting.required) {
        clearing = make("label", { class: "check" }, make("input", { type: "checkbox", "data-clears": setting.key }),
          " Remove the one that is set");
      }
    }
    return [make("label", { for: id }, setting.label || setting.key), field, hint, clearing];
  });
}

function entered(form) {
  const values = {};
  for (const box of form.querySelectorAll("[data-clears]:checked")) values[box.dataset.clears] = null;
  for (const field of form.querySelectorAll("[data-key]")) {
    if (field.value === "") continue;
    const kind = field.dataset.type;
    values[field.dataset.key] = kind === "integer" ? Number(field.value) : kind === "boolean"
      ? field.value === "true" : field.value;
  }
  return values;
}

const connectorOf = (it) => state.connectors.find((connector) => connector.id === it.connector);

function showInstances(instances) {
  list("instances", instances.map((it) => {
    const row = make("li", {},
      make("span", { class: "grow" }, make("strong", {}, it.name), " ",
        make("span", { class: "quiet" }, it.id === it.connector ? it.id : `${it.id}, ${it.connector}`),
        it.problem ? make("div", { class: "problem" }, it.problem) : null,
        it.note ? make("div", { class: "quiet" }, `The connector says: ${it.note}`) : null,
        it.old.length ? make("div", { class: "quiet" }, `It no longer has these settings: ${it.old.join(", ")}. `
          + "Their old values are hidden. Change and save it to remove them. A version that has them, "
          + "such as an older one, then needs them entered again.") : null),
      make("span", { class: `status ${it.status}` }, it.status),
      it.known ? button("Change", async () => change(row, it), `Change ${it.name}`) : null,
      button("Remove", async () => {
        if (!confirm(`Remove ${it.name}? What apps have from it can't be played until it is back under the same id, `
          + `${it.id}. Its files stay.`)) return;
        await ask("DELETE", `/api/instances/${it.id}`);
        await refresh();
      }, `Remove ${it.name}`));
    return row;
  }), "No connector yet.");
}

function change(row, it) {
  const open = row.querySelector("form");
  if (open) { open.remove(); return; }
  const form = make("form", { onsubmit: (event) => {
    event.preventDefault();
    act(form, async () => {
      await ask("PUT", `/api/instances/${it.id}`, { name: form.elements.name.value, settings: entered(form) });
      form.remove();
      delete shown.instances;
      await refresh();
    });
  } }, make("label", { for: `change-${it.id}-name` }, "Name"),
    make("input", { id: `change-${it.id}-name`, name: "name", "data-field": "name", value: it.name, maxlength: 100,
      autocomplete: "off" }),
    ...fields(`change-${it.id}`, connectorOf(it), it).filter(Boolean), make("button", {}, "Save and restart it"));
  row.append(form);
  form.elements.name.focus();
}

function showAdding([connectors, used]) {
  const free = connectors.filter((it) => it.multiple || !used.includes(it.id));
  $("instance-adding").hidden = !free.length;
  const form = $("instance-form");
  const choice = make("select", { id: "adding-connector", name: "connector", "data-field": "connector" },
    ...free.map((it) => make("option", { value: it.id }, it.name)));
  const rest = make("div", {});
  rest.style.display = "contents";
  const draw = () => {
    const connector = free.find((it) => it.id === choice.value);
    if (!connector) return;
    let id = connector.id;
    for (let n = 2; state.instances.some((it) => it.id === id); n += 1) id = `${connector.id}-${n}`;
    rest.replaceChildren(make("span", { class: "quiet" }, connector.summary),
      connector.sends ? make("p", { class: connector.sends.loud ? "loud" : "quiet" }, connector.sends.text) : "",
      make("label", { for: "adding-id" }, "Id"),
      make("input", { id: "adding-id", name: "id", value: id, required: true, pattern: "[a-z0-9][a-z0-9\\-]{0,63}",
        autocomplete: "off", "data-field": "id", "aria-describedby": "adding-id-help" }),
      make("span", { class: "quiet", id: "adding-id-help" }, "a-z, 0-9 and hyphens. It can't be changed later."),
      make("label", { for: "adding-name" }, "Name"),
      make("input", { id: "adding-name", name: "name", "data-field": "name", value: connector.name, maxlength: 100,
        autocomplete: "off" }),
      ...fields("adding", connector).filter(Boolean));
  };
  choice.onchange = draw;
  draw();
  form.replaceChildren(make("label", { for: "adding-connector" }, "Connector"), choice, rest,
    make("button", {}, "Add connector"));
  const add = async (id, again) => {
    await ask("POST", "/api/instances", { connector: choice.value, id, again,
      name: form.elements.name.value, settings: entered(form) });
    form.closest("details").open = false;
    await refresh();
  };
  form.onsubmit = (event) => {
    event.preventDefault();
    act(form, async () => {
      form.querySelector("#used-before")?.remove();
      try {
        await add(form.elements.id.value, false);
      } catch (error) {
        if (!error.before) throw error;
        const old = form.elements.id.value;
        const ways = make("div", { id: "used-before", class: "loud", role: "alert" }, make("p", {}, error.message),
          button(`Go on with ${old}`, () => add(old, true)), " ",
          button(`Use ${error.before.free} instead`, () => add(error.before.free, false)));
        form.append(ways);
        ways.scrollIntoView({ block: "nearest" });
      }
    });
  };
}

// Signed-in browsers and the log

function showSessions(sessions) {
  list("sessions", sessions.map((it) => make("li", {},
    make("span", { class: "grow" }, it.mine ? make("strong", {}, "This browser: ") : null, it.browser, " ",
      make("span", { class: "quiet" }, `${it.id}, since ${when(it.created)}`)),
    it.mine ? null : button("Sign out", async () => {
      await ask("DELETE", `/api/sessions/${it.id}`);
      await refresh();
    }, `Sign out ${it.id}`))), "");
  $("end-others").hidden = sessions.length < 2;
}

function showLog(log) {
  list("log", log.map((it) => make("li", {},
    make("span", { class: "grow" }, it.what,
      it.count > 1 ? `, ${it.count} times since ${when(it.since)}` : null,
      it.about ? ": " : null, it.about ? make("strong", {}, it.about) : null),
    make("span", { class: "quiet" }, `${it.who || "not signed in"}, ${when(it.at)}`))), "Nothing yet.");
}

$("make-code").onclick = (event) => act(event.currentTarget, async () => {
  const { code } = await ask("POST", "/api/codes", {});
  $("new-code").replaceChildren("Enter this on the other device within 15 minutes. It works once: ",
    make("strong", {}, code));
  $("new-code").hidden = false;
  await refresh();
});

$("end-others").onclick = (event) => act(event.currentTarget, async () => {
  if (!confirm("Sign out all other browsers?")) return;
  await ask("DELETE", "/api/sessions");
  await refresh();
});

$("sign-out").onclick = (event) => act(event.currentTarget, async () => {
  await ask("DELETE", "/api/sessions/mine");
  localStorage.removeItem(KEY);
  signedOut();
});

$("code-form").onsubmit = (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  act(form, async () => {
    const { key } = await ask("POST", "/api/sign-in", { code: form.elements.code.value });
    localStorage.setItem(KEY, key);
    form.reset();
    await refresh();
  });
};

// Another tab signed in: this one is in, too.
addEventListener("storage", (event) => {
  if (event.key === KEY && event.newValue && !state) {
    refresh().then(() => { say(""); $("apps-title").focus(); }, (error) => say(error.message));
  }
});

refresh().catch((error) => {
  if ($("signing-in").hidden) say(error.message);
  else $("code").focus();
});
setInterval(() => {
  // Looking on isn't use: an open page that nobody touches doesn't keep the session alive.
  if (state && !document.hidden) refresh(true).then(
    () => { if ($("message").textContent === GONE) say(""); }, (error) => {
      say(error.message);
      if (!state) $("code").focus();
    });
}, EVERY);
