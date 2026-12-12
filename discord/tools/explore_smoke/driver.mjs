// Headless Chrome driver for the Explore smoke tests (CDP over Node's built-in WebSocket).
//
//   node driver.mjs scenarios/<name>.mjs
//
// A scenario default-exports `async (page) => result`. The driver prints
// {"result": ..., "errors": [...]} and exits 0 (clean), 2 (page errors) or 1 (scenario failed).
// Needs Node 22+ and Chrome/Chromium; set CHROME_PATH when it is not in a default location.
import { execFileSync, spawn } from "node:child_process";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";

const scenarioPath = process.argv[2];
if (!scenarioPath) {
  console.log("usage: node driver.mjs scenarios/<name>.mjs");
  process.exit(1);
}

function findChrome() {
  const candidates = [
    process.env.CHROME_PATH,
    "C:/Program Files/Google/Chrome/Application/chrome.exe",
    "C:/Program Files (x86)/Google/Chrome/Application/chrome.exe",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
  ].filter(Boolean);
  const found = candidates.find((path) => existsSync(path));
  if (!found) throw new Error("Chrome not found; set CHROME_PATH");
  return found;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const port = 9300 + Math.floor(Math.random() * 400);
const profile = mkdtempSync(join(tmpdir(), "explore-smoke-chrome-"));
const proc = spawn(findChrome(), [
  "--headless=new", `--remote-debugging-port=${port}`, `--user-data-dir=${profile}`,
  "--no-first-run", "--mute-audio", "--autoplay-policy=no-user-gesture-required",
  "--window-size=1280,720",
  // Lets a scenario open the game on a real-looking Activity hostname served from this machine.
  "--host-resolver-rules=MAP *.discordsays.com 127.0.0.1",
  "about:blank",
], { stdio: "ignore" });

async function debuggerUrl() {
  for (let i = 0; i < 50; i++) {
    try {
      const list = await (await fetch(`http://127.0.0.1:${port}/json`)).json();
      const target = list.find((t) => t.type === "page");
      if (target) return target.webSocketDebuggerUrl;
    } catch (_) {}
    await sleep(200);
  }
  throw new Error("chrome did not start");
}

let exitCode = 0;
const errors = [];
const requests = [];
const listeners = new Map();
try {
  const ws = new WebSocket(await debuggerUrl());
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  let seq = 0;
  const pending = new Map();
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.id && pending.has(msg.id)) { pending.get(msg.id)(msg); pending.delete(msg.id); return; }
    if (msg.method === "Runtime.exceptionThrown") {
      const details = msg.params.exceptionDetails;
      errors.push("EXC " + (details.exception?.description || details.text));
    }
    if (msg.method === "Runtime.consoleAPICalled" && msg.params.type === "error") {
      errors.push("CONSOLE " + msg.params.args.map((a) => a.value ?? a.description).join(" ").slice(0, 300));
    }
    if (msg.method === "Network.responseReceived") {
      const { url, status, headers = {} } = msg.params.response;
      const cacheControl = Object.entries(headers).find(([name]) => name.toLowerCase() === "cache-control")?.[1] || "";
      requests.push({ url, status, cacheControl, type: msg.params.type });
    }
    for (const fn of listeners.get(msg.method) || []) fn(msg.params);
  };
  const send = (method, params = {}) => new Promise((res) => {
    const id = ++seq;
    pending.set(id, res);
    ws.send(JSON.stringify({ id, method, params }));
  });
  await send("Runtime.enable");
  await send("Network.enable");
  await send("Page.enable");
  // RPG Maker MZ pauses the game while the document has no focus.
  await send("Emulation.setFocusEmulationEnabled", { enabled: true });

  const page = {
    errors, requests, sleep, send,
    on(method, fn) { listeners.set(method, [...(listeners.get(method) || []), fn]); },
    navigate(url) { return send("Page.navigate", { url }); },
    async evaluate(expression) {
      const r = await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
      const details = r.result?.exceptionDetails;
      if (details) throw new Error("evaluate failed: " + (details.exception?.description || details.text));
      return r.result?.result?.value;
    },
    async waitFor(expression, timeoutMs = 30000, label = expression) {
      const start = Date.now();
      while (Date.now() - start < timeoutMs) {
        try { if (await page.evaluate(expression)) return Date.now() - start; } catch (_) {}
        await sleep(100);
      }
      throw new Error("timeout waiting for: " + label);
    },
    async screenshot(path) {
      const r = await send("Page.captureScreenshot", { format: "png" });
      const { writeFileSync } = await import("node:fs");
      writeFileSync(path, Buffer.from(r.result.data, "base64"));
      return path;
    },
  };

  const scenario = (await import(pathToFileURL(resolve(scenarioPath)).href)).default;
  const result = await scenario(page);
  console.log(JSON.stringify({ result, errors }, null, 1));
  if (errors.length) exitCode = 2;
  ws.close();
} catch (e) {
  console.log("DRIVER_ERROR " + (e.stack || e));
  console.log(JSON.stringify({ errors, failed: requests.filter((r) => r.status >= 400) }, null, 1));
  exitCode = 1;
} finally {
  // Kill the whole Chrome tree (renderers keep the profile open on Windows), then delete the
  // profile: every run gets a fresh one of about 80 MB, which used to pile up in the temp folder.
  try {
    if (process.platform === "win32") execFileSync("taskkill", ["/PID", String(proc.pid), "/T", "/F"], { stdio: "ignore" });
    else proc.kill("SIGKILL");
  } catch (_) {}
  await sleep(300);
  try {
    rmSync(profile, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
  } catch (e) {
    console.error(`could not delete the Chrome profile ${profile}: ${e.message}`);
  }
  process.exit(exitCode);
}
