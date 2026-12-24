"use strict";

const $ = selector => document.querySelector(selector);
const paths = {
  cpu: "M5 5h14v14H5z M9 9h6v6H9z M9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3",
  ram: "M2 6h20v11h-8l-2-2-2 2H2z M6 10v3m4-3v2m4-2v2m4-2v3 M6 17v2m12-2v2",
  layers: "M12 3 2 8l10 5 10-5z M2 12l10 5 10-5M2 16l10 5 10-5",
  threads: "M5 3v13a4 4 0 1 0 4-4H5m14 9V8a4 4 0 1 0-4 4h4",
  wave: "M2 12h5l3-8 4 16 3-8h5",
  pause: "M7 5v14m10-14v14",
  play: "M6 4l13 8-13 8z",
  download: "M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5",
  check: "m5 12 4 4L19 6",
  alert: "M12 4 2 21h20z M12 10v4m0 3v.1"
};
const colors = ["#ed592c", "#3475dc", "#129880", "#8856d8", "#b88113", "#c95588"];
const feeds = new Map();
let socket, selected, minutes = 1, cursor, delay = 1000;
const stamp = time => new Date(time).toTimeString().slice(0, 8);

function icon(name, size = 18) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", size);
  svg.setAttribute("height", size);
  svg.setAttribute("aria-hidden", true);
  svg.innerHTML = '<path fill="none" stroke="currentColor" stroke-width="1.9" ' +
    'stroke-linejoin="round" stroke-linecap="round" d="' + paths[name] + '"/>';
  return svg;
}

function element(tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  return node;
}

function report(label, message, symbol, color) {
  const list = $("#events");
  const item = element("li", "");
  const badge = element("i", "");
  badge.style.setProperty("--accent", color);
  badge.append(icon(symbol, 15));
  const description = element("div", "");
  description.append(element("b", label), element("span", message));
  item.append(badge, description, element("time", stamp(Date.now())));
  list.prepend(item);
  if (list.children.length > 80) list.lastChild.remove();
}

function addFeed(id, name, format, label) {
  const card = $("#card").content.firstElementChild.cloneNode(true);
  const key = {cpu:"cpu", memory:"ram", processes:"layers", threads:"threads"}[name] || "wave";
  const color = colors[id % colors.length];
  const unit = format === "percent" ? "%" : "";
  const feed = {id, name, format, label, key, color, card, unit, samples:[], wanted:true, skipped:0};
  card.style.setProperty("--accent", color);
  card.querySelector("i").append(icon(key));
  card.querySelector(".label").textContent = label;
  card.querySelector(".select").onclick = () => {
    selected = feed;
    cursor = undefined;
    render();
  };
  const toggle = card.querySelector(".toggle");
  toggle.setAttribute("aria-label", label);
  toggle.onclick = () => change(feed, !feed.active);
  $("#feeds").append(card);
  feeds.set(id, feed);
  selected ??= feed;
  return feed;
}

function change(feed, start) {
  if (socket.readyState !== WebSocket.OPEN || feed.pending) return;
  feed.wanted = start;
  feed.pending = true;
  socket.send((start ? "start " : "stop ") + feed.id);
  render();
}

function receive(text) {
  const match = text.match(/^(\w+) (\d+)(?: ([\s\S]*))?$/);
  if (!match) return;
  const [, type, index, data] = match;
  const id = Number(index);
  if (type === "feed") {
    const metadata = data.match(/^(\w+) (percent|count|number) (.+)$/);
    if (!metadata) return;
    const [, name, format, label] = metadata;
    const old = feeds.get(id);
    if (old && old.name === name && old.format === format && old.label === label) {
      old.seen = true;
      return;
    }
    if (old === selected) selected = undefined;
    old?.card.remove();
    addFeed(id, name, format, label).seen = true;
    return;
  }
  if (type === "ready") {
    for (const [id, feed] of feeds) {
      if (feed.seen) continue;
      if (selected === feed) selected = undefined;
      feed.card.remove();
      feeds.delete(id);
    }
    selected ??= feeds.values().next().value;
    render();
    return;
  }
  const feed = feeds.get(id);
  if (!feed) return;
  const now = Date.now();
  if (type === "sample") {
    const [value, skipped] = data.split(" ").map(Number);
    if (!Number.isFinite(value)) return;
    feed.skipped += skipped || 0;
    const values = feed.samples;
    values.push({time:now, value, gap:!feed.fresh});
    feed.fresh = true;
    while (values.length > 9000 || values[0].time < now - 900000) values.shift();
    $("#export").disabled = false;
    return;
  }
  feed.pending = false;
  feed.active = type === "start";
  feed.started = now;
  feed.fresh = false;
  feed.error = type === "timeout" ? "Timed out waiting for a sample" : type === "error" ? data : "";
  if (feed.active && !feed.wanted) return change(feed, false);
  if (feed.error) report(feed.label, feed.error, "alert", "#b23a20");
  else report(feed.label, feed.active ? "Feed started" : "Feed paused", feed.key, feed.color);
  render();
}

function connect() {
  socket = new WebSocket("ws://" + location.host + "/live");
  socket.onopen = () => {
    for (const feed of feeds.values()) feed.seen = false;
    delay = 1000;
    $("#link").textContent = "Connected";
    $("#link").className = "online";
    report("Relay connected", "Live session opened", "check", "#19835f");
  };
  socket.onmessage = event => receive(event.data);
  socket.onclose = () => {
    $("#link").textContent = "Reconnecting";
    $("#link").className = "error";
    if (delay === 1000) report("Connection lost", "Trying to reconnect", "alert", "#b23a20");
    for (const feed of feeds.values()) feed.active = feed.pending = false;
    render();
    setTimeout(connect, delay);
    delay = Math.min(delay * 2, 15000);
  };
}

// Keep timestamps in wall time. A pause or reconnect starts a new line segment.
function number(value, feed, decimals = feed.unit ? 1 : 0) {
  if (feed.format === "number") return value.toLocaleString(undefined, {maximumSignificantDigits:7});
  return value.toLocaleString(undefined, {minimumFractionDigits:decimals, maximumFractionDigits:decimals});
}

function chart(canvas, feed, samples, start, end, detail) {
  const width = canvas.clientWidth, height = canvas.clientHeight;
  const scale = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * scale);
  canvas.height = Math.round(height * scale);
  const ctx = canvas.getContext("2d");
  ctx.scale(scale, scale);
  const left = detail ? 48 : 2, right = width - (detail ? 12 : 2);
  const top = detail ? 12 : 3, base = height - (detail ? 30 : 2);
  const x = point => left + (point.time - start) / (end - start) * (right - left);
  const values = samples.map(s => s.value);
  const min = Math.min(...values), max = Math.max(...values);
  const span = Math.max(max - min, Math.abs(max) * .02, .1);
  let floor = min - span * .25, ceiling = max + span * .25;
  if (detail && feed.unit === "%") {
    floor = 0;
    ceiling = 100;
  } else if (detail && feed.format === "count") {
    floor = Math.max(0, Math.floor(floor) - 1);
    ceiling = floor + 4 * Math.max(1, Math.ceil((ceiling - floor) / 4));
  }
  const y = point => base - (point.value - floor) / (ceiling - floor) * (base - top);
  if (detail) {
    ctx.strokeStyle = "#e6e9ed";
    ctx.fillStyle = "#74808d";
    ctx.font = "11px Segoe UI, sans-serif";
    ctx.setLineDash([4, 4]);
    ctx.textAlign = "right";
    for (let i = 0; i <= 4; i++) {
      const line = top + (base - top) * i / 4;
      const label = ceiling - (ceiling - floor) * i / 4;
      ctx.fillText(number(label, feed, 0) + feed.unit, left - 10, line + 4, left - 10);
      ctx.beginPath();
      ctx.moveTo(left, line);
      ctx.lineTo(right, line);
      ctx.stroke();
    }
    ctx.setLineDash([]);
    const steps = width < 460 ? 3 : 6;
    for (let i = 0; i <= steps; i++) {
      ctx.textAlign = i === 0 ? "left" : i === steps ? "right" : "center";
      ctx.fillText(stamp(start + (end - start) * i / steps), left + (right - left) * i / steps, height - 6);
    }
  }
  const fill = ctx.createLinearGradient(0, top, 0, base);
  fill.addColorStop(0, feed.color + "42");
  fill.addColorStop(1, feed.color + "03");
  ctx.strokeStyle = feed.color;
  ctx.lineJoin = "round";
  ctx.lineWidth = detail ? 2.3 : 1.7;
  for (let i = 0; i < samples.length; ) {
    const first = samples[i++];
    ctx.beginPath();
    ctx.moveTo(x(first), y(first));
    while (i < samples.length && !samples[i].gap) {
      const point = samples[i++];
      ctx.lineTo(x(point), y(point));
    }
    const last = samples[i - 1];
    ctx.stroke();
    ctx.lineTo(x(last), base);
    ctx.lineTo(x(first), base);
    ctx.fillStyle = fill;
    ctx.fill();
  }
  let point = samples.at(-1);
  if (detail && cursor !== undefined) {
    point = samples.reduce((a,b) => Math.abs(x(b)-cursor) < Math.abs(x(a)-cursor) ? b : a);
    ctx.beginPath();
    ctx.moveTo(x(point), top);
    ctx.lineTo(x(point), base);
    ctx.lineWidth = 1;
    ctx.stroke();
    const hint = $("#hint");
    hint.textContent = stamp(point.time) + "  " + number(point.value, feed) + feed.unit;
    hint.hidden = false;
    hint.style.left = Math.max(0, Math.min(width - hint.offsetWidth, x(point) - hint.offsetWidth/2)) + "px";
  }
  ctx.fillStyle = feed.color;
  ctx.beginPath();
  ctx.arc(x(point), y(point), detail ? 4.5 : 2, 0, 2 * Math.PI);
  ctx.fill();
  if (detail) {
    ctx.strokeStyle = "#fff";
    ctx.lineWidth = 1.5;
    ctx.stroke();
  }
}

function status(feed, now) {
  if (socket.readyState !== WebSocket.OPEN) return "Offline";
  if (feed.error) return "Retry";
  if (!feed.active) return "Paused";
  if (now - (feed.fresh ? feed.samples.at(-1).time : feed.started) > 3000) return "Slow";
  return feed.fresh ? "Live" : "Starting";
}

function card(feed, now) {
  const {card, samples, active} = feed;
  const state = status(feed, now);
  const label = card.querySelector(".state");
  label.textContent = state;
  label.className = "state " + (feed.error ? "error" : state.toLowerCase());
  card.title = feed.error || feed.label;
  const toggle = card.querySelector(".toggle");
  toggle.disabled = feed.pending || socket.readyState !== WebSocket.OPEN;
  toggle.setAttribute("aria-checked", Boolean(active));
  toggle.title = feed.error ? "Retry" : active ? "Pause" : "Resume";
  card.classList.toggle("selected", feed === selected);
  card.querySelector(".select").setAttribute("aria-pressed", feed === selected);
  if (!samples.length) return;
  const value = card.querySelector(".value");
  value.textContent = number(samples.at(-1).value, feed);
  value.classList.toggle("long", value.textContent.length > 7);
  if (feed.unit) value.append(element("small", feed.unit));
  const points = samples.slice(-40);
  chart(card.querySelector("canvas"), feed, points, points[0].time, points.at(-1).time + 1, false);
}

function detail(now) {
  if (!selected) return;
  const feed = selected;
  $("#metric").textContent = feed.label;
  const start = now - minutes * 60000;
  const samples = feed.samples.filter(point => point.time >= start);
  const last = samples.at(-1);
  const empty = $("#empty");
  empty.hidden = !!last;
  $("#hint").hidden = true;
  const canvas = $(".plot canvas");
  if (last) chart(canvas, feed, samples, start, now, true);
  else {
    canvas.width = canvas.clientWidth;
    empty.textContent = feed.active ? "Waiting for samples…" : "No samples in this window";
  }
  const state = status(feed, now);
  const lastTime = last ? " · Last update " + stamp(last.time) : "";
  const skipped = feed.skipped ? " · " + feed.skipped.toLocaleString() + " skipped" : "";
  $("#summary").textContent = feed.error || (state + lastTime + skipped);
  const values = samples.map(s => s.value);
  const stats = $("#stats");
  stats.replaceChildren();
  const average = values.reduce((a,b) => a+b, 0) / values.length;
  for (const [key, n] of [["Latest",last?.value],["Minimum", Math.min(...values)],
      ["Average",average],["Maximum", Math.max(...values)]]) {
    const cell = element("div", key);
    const decimals = key === "Average" ? 1 : undefined;
    cell.append(element("b", last ? number(n, feed, decimals) + feed.unit : "—"));
    stats.append(cell);
  }
}

function render() {
  const now = Date.now();
  $("#clock").textContent = stamp(now);
  const active = [...feeds.values()].filter(feed => feed.active).length;
  const pause = $("#pause");
  pause.disabled = socket.readyState !== WebSocket.OPEN || !feeds.size;
  pause.replaceChildren(icon(active ? "pause" : "play", 15), active ? "Pause all" : "Resume all");
  $("#count").textContent = active + " of " + feeds.size + " feeds enabled";
  for (const feed of feeds.values()) card(feed, now);
  detail(now);
}

$("#pause").onclick = () => {
  const start = ![...feeds.values()].some(feed => feed.active);
  for (const feed of feeds.values()) if (Boolean(feed.active) !== start) change(feed, start);
};
$("#clear").onclick = () => $("#events").replaceChildren();
$("#export").prepend(icon("download", 16));
$("#export").onclick = () => {
  const rows = ["timestamp,feed,value"];
  for (const {label, samples} of feeds.values()) {
    const quoted = '"' + label.replaceAll('"','""') + '"';
    for (const {time, value} of samples) rows.push([new Date(time).toISOString(), quoted, value].join(","));
  }
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([rows.join("\r\n")], {type:"text/csv"}));
  link.download = "relay-" + Date.now() + ".csv";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
};
for (const button of document.querySelectorAll(".ranges button")) {
  button.onclick = () => {
    minutes = Number(button.dataset.minutes);
    for (const other of button.parentNode.children) other.setAttribute("aria-pressed", other === button);
    detail(Date.now());
  };
}
$(".plot canvas").onpointermove = e => { cursor = e.offsetX; detail(Date.now()); };
$(".plot canvas").onpointerleave = () => { cursor = undefined; detail(Date.now()); };
window.addEventListener("resize", render);
setInterval(render, 1000);
connect();
render();
