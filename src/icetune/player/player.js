// SPDX-License-Identifier: GPL-3.0-or-later
// The test player. It knows only what the client API's description says, and everything it shows goes in as text.
"use strict";

const $ = (id) => document.getElementById(id);
let token = "";  // only here: gone when the page is
let path = [];  // the folders above the list, or one search
let list = { address: "", next: null };
let asked = 0;  // so that a slow answer doesn't replace a newer one
let current = null;
let picture = null;

function make(tag, attributes = {}, ...children) {
  const element = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) {
    if (name === "onclick") element.onclick = value;
    else if (value != null) element.setAttribute(name, value);
  }
  element.append(...children.filter((child) => child != null));
  return element;
}

function show(id, text) {
  $(id).textContent = text || "";
  $(id).hidden = !text;
}

function describe(problem) {
  const name = (problem.type || "").replace("urn:icetune:problem:", "");
  const from = problem.connector_instance ? ` (${problem.connector_instance})` : "";
  return [problem.title, problem.detail].filter(Boolean).join(": ") + `${from} [${problem.status} ${name}]`;
}

async function request(method, address) {
  const began = performance.now();
  let response;
  try {
    response = await fetch(address, { method, cache: "no-store", headers: { Authorization: `Bearer ${token}` } });
  } catch {
    throw new Error("IceTune can't be reached.");
  }
  $("request").textContent = `${method} ${address}: ${response.status}, ${Math.round(performance.now() - began)} ms`;
  return response;
}

async function ask(method, address) {
  const response = await request(method, address);
  const answer = await response.json().catch(() => null);
  // A stream's address plays without a token, so it isn't put on show.
  const shown = answer?.url ? { ...answer, url: "/api/v1/streams/…" } : answer;
  $("answer").textContent = JSON.stringify(shown, null, 2);
  if (!response.ok) {
    const error = new Error(answer?.title ? describe(answer) : `IceTune answered ${response.status}.`);
    error.status = response.status;
    throw error;
  }
  return answer;
}

function time(seconds) {
  const whole = Math.round(seconds);
  const parts = [Math.floor(whole / 3600), Math.floor(whole / 60) % 60, whole % 60];
  if (!parts[0]) parts.shift();
  return parts.map((part, n) => (n ? String(part).padStart(2, "0") : part)).join(":");
}

function formatOf(format) {
  if (!format) return null;
  const rate = format.sample_rate ? `${format.sample_rate / 1000} kHz` : null;
  const name = format.container && format.container !== format.codec ? `${format.codec} in ${format.container}`
    : format.codec;
  return [name, rate, format.bit_depth ? `${format.bit_depth} bit` : null,
    format.bitrate ? `${format.bitrate} kbit/s` : null].filter(Boolean).join(", ");
}

// Lists

function row(item) {
  const length = item.live ? "live" : item.duration == null ? null : time(item.duration);
  const by = item.artists?.map((artist) => artist.name).join(", ") || item.subtitle;
  const place = [item.disc_number ? `disc ${item.disc_number}` : null,
    item.track_number ? `${item.kind} ${item.track_number}` : item.kind].filter(Boolean).join(", ");
  const facts = [by, item.album, item.year, place, length, formatOf(item.sources[0]?.format),
    item.sources.length ? null : "no source for now"].filter(Boolean).join(" · ");
  return make("li", { "data-id": item.id, class: item.id === current ? "current" : null },
    make("span", { class: "grow" }, make("strong", {}, item.title), make("div", { class: "quiet" }, facts)),
    item.browsable ? make("button", { type: "button", "aria-label": `Open ${item.title}`, onclick: () => {
      open([...path, { title: item.title, address: `/api/v1/browse?parent=${encodeURIComponent(item.id)}` }]);
    } }, "Open") : null,
    item.playable ? make("button", { type: "button", "aria-label": `Play ${item.title}`, onclick: () => play(item) },
      "Play") : null);
}

function open(where) {
  path = where;
  const last = path.length - 1;
  $("path").replaceChildren(...path.flatMap((part, n) => [n ? "›" : null,
    n === last ? make("strong", { "aria-current": "page" }, part.title)
      : make("button", { type: "button", onclick: () => open(path.slice(0, n + 1)) }, part.title)]).filter(Boolean));
  list = { address: path[last].address, next: null };
  $("items").replaceChildren();
  return load();
}

async function load() {
  const mine = ++asked;
  const { address, next } = list;
  show("problem");
  show("partial");
  $("empty").hidden = $("more").hidden = true;
  $("items").setAttribute("aria-busy", "true");
  try {
    const page = await ask("GET", next === null ? address
      : `${address}${address.includes("?") ? "&" : "?"}cursor=${encodeURIComponent(next)}`);
    if (mine !== asked) return;
    $("items").append(...page.items.map(row));
    list.next = page.next;
    $("more").hidden = page.next === null;
    $("empty").hidden = page.next !== null || $("items").childElementCount > 0;
    if (page.partial) {
      show("partial", `Something is missing here. ${(page.errors || []).map(
        (it) => `${it.instance}: ${describe(it.problem)}`).join(" ")}`);
    }
  } catch (error) {
    if (mine !== asked) return;
    if (error.status === 401) leave(error.message);
    else show("problem", error.message);
  } finally {
    if (mine === asked) $("items").removeAttribute("aria-busy");
  }
}

const home = () => ({ title: "All connectors", address: "/api/v1/browse" });

// Playing

async function play(item) {
  current = item.id;
  for (const entry of $("items").children) entry.classList.toggle("current", entry.dataset.id === item.id);
  $("playing").hidden = false;
  $("now").className = "";
  $("now").textContent = `Asking for ${item.title}…`;
  $("audio").removeAttribute("src");
  $("audio").load();
  art(item);
  try {
    const stream = await ask("POST", `/api/v1/items/${encodeURIComponent(item.id)}/resolve`);
    if (current !== item.id) return;
    $("now").textContent = [item.title, item.subtitle, `source: ${formatOf(stream.source_format)}`,
      stream.live ? "live" : null, `from ${stream.instance}`].filter(Boolean).join(" · ");
    $("audio").src = stream.url;
    await $("audio").play();
  } catch (error) {
    if (current !== item.id || error.name === "AbortError") return;
    if (error.status === 401) leave(error.message);
    else if (error.status || error.message.startsWith("IceTune")) failed(error.message);
    else if (!silent()) failed(`This browser can't play it: ${error.message}`);
  }
}

function failed(text) {
  $("now").className = "problem";
  $("now").textContent = text;
}

// Firefox stops with this error where there is nothing to play sound on. Chrome plays on without a sound.
function silent() {
  const nowhere = /mediasink/i.test($("audio").error?.message || "");
  if (nowhere) {
    failed("This browser has no sound device to play on. Connect speakers or headphones, or check the computer's "
      + "sound settings, then press Play again.");
  }
  return nowhere;
}

$("audio").onerror = () => {
  if ($("audio").getAttribute("src") && !silent()) failed(`Playing failed: ${$("audio").error?.message || "no reason given"}`);
};

// Images need the token, which an <img> can't send.
async function art(item) {
  if (picture) URL.revokeObjectURL(picture);
  picture = null;
  $("art").hidden = true;
  if (!item.art) return;
  const response = await fetch(item.art, { headers: { Authorization: `Bearer ${token}` } }).catch(() => null);
  if (!response?.ok || current !== item.id) return;
  const data = await response.blob();
  if (current !== item.id) return;
  picture = URL.createObjectURL(data);
  $("art").src = picture;
  $("art").hidden = false;
}

// Connecting

$("token-form").onsubmit = async (event) => {
  event.preventDefault();
  show("token-problem");
  token = $("token").value.trim();
  const button = event.currentTarget.querySelector("button");
  button.disabled = true;
  try {
    if (!/^[\x21-\x7e]+$/.test(token)) throw new Error("That isn't a token.");
    const version = await ask("GET", "/version");
    $("token").value = "";
    $("connected").textContent = `Connected to IceTune ${version.version}, API ${version.api}`;
    $("connecting").hidden = true;
    $("player").hidden = $("disconnect").hidden = false;
    $("q").focus();
    open([home()]);
  } catch (error) {
    token = "";
    show("token-problem", error.message);
    $("token").focus();
  } finally {
    button.disabled = false;
  }
};

function leave(reason) {
  asked += 1;
  token = "";
  current = null;
  path = [];
  $("audio").pause();
  $("audio").removeAttribute("src");
  $("audio").load();
  art({});
  for (const id of ["items", "path", "answer", "request", "now", "connected"]) $(id).replaceChildren();
  $("q").value = "";
  $("player").hidden = $("disconnect").hidden = $("playing").hidden = true;
  $("connecting").hidden = false;
  show("token-problem", typeof reason === "string" ? reason : "");
  $("token").focus();
}

$("disconnect").onclick = () => leave();
$("more").onclick = () => load();
$("search-form").onsubmit = (event) => {
  event.preventDefault();
  const q = $("q").value.trim();
  if (q) open([home(), { title: `Search: ${q}`, address: `/api/v1/search?q=${encodeURIComponent(q)}` }]);
  else open([home()]);
};
