// Shared helpers for the Explore smoke scenarios: backend lifecycle, fake Discord SDK, small utilities.
import { spawn, execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
export const PORT = Number(process.env.SMOKE_PORT || 8766);
export const ORIGIN = `http://127.0.0.1:${PORT}`;
export const RUN_DIR = fs.mkdtempSync(path.join(os.tmpdir(), "explore-smoke-"));
export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
// The run folder (database and backend log) is kept when a scenario fails, to read backend.log;
// a passing run deletes it on exit unless SMOKE_KEEP=1.
process.on("exit", (code) => {
  if (code !== 0 || process.env.SMOKE_KEEP) return;
  try {
    fs.rmSync(RUN_DIR, { recursive: true, force: true });
  } catch (_) {}
});

const DB_PATH = path.join(RUN_DIR, "explore.db");
let backend = null;

/** Start (or restart) the backend. The database survives restarts, like production. */
export async function startBackend() {
  const log = fs.openSync(path.join(RUN_DIR, "backend.log"), "a");
  const windows = process.platform === "win32";
  const python = process.env.PYTHON || (windows ? "py" : "python3");
  const args = [...(python === "py" ? ["-3"] : []), path.join(HERE, "mock_backend.py"), String(PORT), DB_PATH];
  backend = spawn(python, args, { stdio: ["ignore", log, log] });
  for (let i = 0; i < 80; i++) {
    try {
      const r = await fetch(`${ORIGIN}/__test/state`);
      if (r.ok) return await r.json();
    } catch (_) {}
    await sleep(500);
  }
  throw new Error(`backend did not start; see ${path.join(RUN_DIR, "backend.log")}`);
}

/** Kill the backend the hard way, like a crashed or restarted bot. */
export function stopBackend() {
  if (!backend) return;
  try {
    if (process.platform === "win32") {
      execFileSync("taskkill", ["/PID", String(backend.pid), "/T", "/F"], { stdio: "ignore" });
    } else {
      backend.kill("SIGKILL");
    }
  } catch (_) {}
  backend = null;
}

export const state = async () => (await fetch(`${ORIGIN}/__test/state`)).json();
export async function post(route) {
  const response = await fetch(`${ORIGIN}${route}`, { method: "POST" });
  if (!response.ok) throw new Error(`${route} failed with ${response.status}`);
  return response.json();
}

export async function until(fn, timeoutMs, label) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    try {
      const value = await fn();
      if (value) return { value, ms: Date.now() - start };
    } catch (_) {}
    await sleep(250);
  }
  throw new Error("timeout waiting for: " + label);
}

// Same shape as a real Activity origin (<application_id>.discordsays.com); the driver maps
// *.discordsays.com to this machine. The game reads its client id from this hostname.
export const CLIENT_ID = "123456789012345678";
export const ACTIVITY_ORIGIN = `http://${CLIENT_ID}.discordsays.com:${PORT}`;
/** Fake guilds known to mock_backend.py; the smoke user is a member (and admin) of `home` only. */
export const GUILDS = { home: "900000000000000001", public: "900000000000000002", private: "900000000000000003" };

/** URL of the game as served by the backend. Extra params switch off dev mode (instance_id). */
export const gameUrl = (build, params = "", origin = ORIGIN) => `${origin}/explore/build/${build}/${params ? "?" + params : ""}`;
/** Requests the backend has seen for an API route since it started, e.g. apiCount(st, "POST /api/explore/auth/session"). */
export const apiCount = (st, route) => (st.api_requests && st.api_requests[route]) || 0;

export const ON_MAP = "SceneManager._scene instanceof Scene_Map && SceneManager._scene.isActive()";
/** Left the wait room (map 3) and the boot event has finished: the player can act. */
export const IN_WORLD = `typeof $gameMap !== 'undefined' && $gameMap && $gameMap.mapId() > 0 && $gameMap.mapId() !== 3 && ${ON_MAP} && !$gameMap.isEventRunning()`;

// Stands in for js/libs/embedded-app-sdk/index.mjs. Records every call in window.__sdkCalls and
// keeps event handlers in window.__sdkSubs so a scenario can fire Discord events by hand.
const FAKE_SDK = `
const calls = (window.__sdkCalls = window.__sdkCalls || []);
const subs = (window.__sdkSubs = window.__sdkSubs || {});
export const Common = {
  OrientationLockStateTypeObject: { UNHANDLED: -1, UNLOCKED: 1, PORTRAIT: 2, LANDSCAPE: 3 },
  LayoutModeTypeObject: { UNHANDLED: -1, FOCUSED: 0, PIP: 1, GRID: 2 },
  ThermalStateTypeObject: { UNHANDLED: -1, NOMINAL: 0, FAIR: 1, SERIOUS: 2, CRITICAL: 3 },
};
export const Events = { ACTIVITY_LAYOUT_MODE_UPDATE: "ACTIVITY_LAYOUT_MODE_UPDATE", THERMAL_STATE_UPDATE: "THERMAL_STATE_UPDATE" };
export class DiscordSDK {
  constructor(clientId) {
    const params = new URLSearchParams(window.location.search);
    if (!params.get("frame_id")) throw new Error("frame_id query param is not defined");
    calls.push(["construct", clientId]);
    this.clientId = clientId;
    this.platform = params.get("platform");
    const record = (name, result) => async (args) => {
      calls.push([name, args === undefined ? null : args]);
      return result();
    };
    this.commands = {
      authorize: record("authorize", () => ({ code: "fake-code" })),
      authenticate: record("authenticate", () => ({ user: { id: "4242", username: "smoke" } })),
      setActivity: record("setActivity", () => ({})),
      setOrientationLockState: record("setOrientationLockState", () => null),
      openExternalLink: record("openExternalLink", () => ({})),
    };
  }
  async ready() { calls.push(["ready", null]); }
  async subscribe(event, handler) {
    calls.push(["subscribe", event]);
    (subs[event] = subs[event] || []).push(handler);
  }
}
`;

/** Serve the fake SDK instead of the real one (which needs a Discord client to talk to). */
export async function installFakeDiscordSdk(page) {
  await page.send("Fetch.enable", {
    patterns: [{ urlPattern: "*embedded-app-sdk/index.mjs*", requestStage: "Request" }],
  });
  page.on("Fetch.requestPaused", (paused) => page.send("Fetch.fulfillRequest", {
    requestId: paused.requestId,
    responseCode: 200,
    responseHeaders: [{ name: "Content-Type", value: "text/javascript" }],
    body: Buffer.from(FAKE_SDK).toString("base64"),
  }));
}

/** Press Enter through the real input path (advances messages, confirms choices). */
export async function pressOk(page) {
  const key = { key: "Enter", code: "Enter", windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13 };
  await page.send("Input.dispatchKeyEvent", { type: "keyDown", ...key });
  await sleep(80);
  await page.send("Input.dispatchKeyEvent", { type: "keyUp", ...key });
}

/** Click the middle of map cell (x, y) with a real mouse event (TouchInput sees it like a player's click). */
export async function clickCell(page, x, y) {
  const at = await page.evaluate(`(() => {
    const rect = Graphics._canvas.getBoundingClientRect();
    const scale = rect.width / Graphics.width;
    const tw = $gameMap.tileWidth(), th = $gameMap.tileHeight();
    return { x: rect.left + ($gameMap.adjustX(${x}) * tw + tw / 2) * scale, y: rect.top + ($gameMap.adjustY(${y}) * th + th / 2) * scale };
  })()`);
  const mouse = { x: at.x, y: at.y, button: "left", clickCount: 1 };
  await page.send("Input.dispatchMouseEvent", { type: "mousePressed", ...mouse });
  await sleep(80);
  await page.send("Input.dispatchMouseEvent", { type: "mouseReleased", ...mouse });
}

/** Hold an arrow key through the real input path (RMMZ reads the keyboard once per frame). */
export async function holdKey(page, key, ms = 250) {
  const codes = { ArrowLeft: 37, ArrowUp: 38, ArrowRight: 39, ArrowDown: 40 };
  const event = { key, code: key, windowsVirtualKeyCode: codes[key], nativeVirtualKeyCode: codes[key] };
  await page.send("Input.dispatchKeyEvent", { type: "keyDown", ...event });
  await sleep(ms);
  await page.send("Input.dispatchKeyEvent", { type: "keyUp", ...event });
}

/** A launch without a guild_id is a DM: you land in your personal room. */
export const IN_OWN_ROOM = `${IN_WORLD} && $gameMap.mapId() === 2 && DiscordExploreBridge.currentGuildId() === DiscordExploreBridge.homeRoom() && !SceneManager._scene.isBusy()`;

/** From your room's landing spot, walk down into the door (one cell below) and out to the lobby. */
export async function walkToLobby(page) {
  await page.waitFor(IN_OWN_ROOM, 90000, "landed in the personal room");
  for (let i = 0; i < 5 && !(await page.evaluate("$gameMap.mapId() === 1")); i++) {
    await holdKey(page, "ArrowDown");
    await sleep(700);
  }
  // also wait for the fade-in: the map ignores the action button until the scene is no longer busy
  await page.waitFor(`${IN_WORLD} && $gameMap.mapId() === 1 && !SceneManager._scene.isBusy()`, 30000, "walked out to the lobby");
}

/** Keep confirming messages and default choices until `expression` becomes true. */
export async function advanceUntil(page, expression, timeoutMs, label) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    if (await page.evaluate(expression)) return Date.now() - start;
    if (await page.evaluate("$gameMessage.isBusy()")) await pressOk(page);
    await sleep(300);
  }
  throw new Error("timeout waiting for: " + label);
}

export function check(condition, label) {
  if (!condition) throw new Error("check failed: " + label);
}
