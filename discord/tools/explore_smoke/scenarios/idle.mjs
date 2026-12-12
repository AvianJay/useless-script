// Idle display (ExploreIdle.js): fewer redraws while seated, in picture-in-picture or when the phone
// runs hot, while the game logic keeps its 60 updates a second.
// Counts real calls to the PIXI app's render() and Graphics.frameCount (logic frames) for a few
// seconds at a time: standing -> seated (after the 2 s settle) -> a key press while seated -> stood
// up -> picture-in-picture -> thermal state SERIOUS, standing and seated -> back to normal -> a
// simulated 120 Hz screen (no redraw on the ticks where the logic did not run).
// Runs as a mobile client, the only platform that subscribes to thermal updates.
import {
  startBackend, stopBackend, state, until, sleep, gameUrl, check, pressOk,
  installFakeDiscordSdk, IN_WORLD, ACTIVITY_ORIGIN, GUILDS,
} from "../harness.mjs";

const HOME = GUILDS.home;
const ME = "4242";
const SNAP = "ExploreRooms.snapshot()";
const IDLE = "ExploreIdle.snapshot()";
const SAMPLE_MS = 3000;
const click = (selector) => `(() => { const el = document.querySelector('${selector}'); if (!el) return false; el.click(); return true; })()`;
const fire = (event, payload) => `window.__sdkSubs.${event}[0](${JSON.stringify(payload)}); 0`;
const SEATED = "!!$gamePlayer._exploreSeat";
const capIs = (cap) => `${IDLE}.cap === ${cap}`;

// Counts render() calls on the PIXI app independently of ExploreIdle's own counters.
const INSTALL_RENDER_COUNTER = `(() => {
  if (window.__renders == null) {
    const app = Graphics._app;
    const render = app.render;
    window.__renders = 0;
    app.render = function () { window.__renders++; return render.apply(this, arguments); };
  }
  return true;
})()`;
const SAMPLE = `(async () => {
  const r0 = window.__renders, f0 = Graphics.frameCount, t0 = performance.now();
  await new Promise((resolve) => setTimeout(resolve, ${SAMPLE_MS}));
  const secs = (performance.now() - t0) / 1000;
  const s = ExploreIdle.snapshot();
  const rate = (n) => Math.round((n / secs) * 10) / 10;
  return { renders: rate(window.__renders - r0), logic: rate(Graphics.frameCount - f0), cap: s.cap, reasons: s.reasons };
})()`;

// 120 ticks of half a frame each (deltaTime 0.5), with the real ticker paused meanwhile.
const HIGH_REFRESH = `(() => {
  const ticker = Graphics._app.ticker;
  ticker.stop();
  const r0 = window.__renders, f0 = Graphics.frameCount, u0 = ExploreIdle.snapshot().unchanged;
  try {
    for (let i = 0; i < 120; i++) Graphics._onTick(0.5);
  } finally {
    ticker.start();
  }
  return { ticks: 120, renders: window.__renders - r0, logic: Graphics.frameCount - f0, unchanged: ExploreIdle.snapshot().unchanged - u0 };
})()`;

async function press(page, key, vk) {
  const k = { key, code: key, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk };
  await page.send("Input.dispatchKeyEvent", { type: "keyDown", ...k });
  await sleep(80);
  await page.send("Input.dispatchKeyEvent", { type: "keyUp", ...k });
}

// Where the player is and why it might not be moving; attached to a walking timeout.
const PLAYER_STATE = `JSON.stringify({
  at: [$gamePlayer.x, $gamePlayer.y], moving: $gamePlayer.isMoving(), canMove: $gamePlayer.canMove(),
  destination: $gameTemp.isDestinationValid() ? [$gameTemp.destinationX(), $gameTemp.destinationY()] : null,
  dir4: Input.dir4, seated: !!$gamePlayer._exploreSeat, event: $gameMap.isEventRunning(), message: $gameMessage.isBusy(),
})`;

async function walkTo(page, x, y) {
  await page.evaluate(`$gameTemp.setDestination(${x}, ${y}); 0`);
  try {
    await page.waitFor(`$gamePlayer.x === ${x} && $gamePlayer.y === ${y} && !$gamePlayer.isMoving()`, 15000, `walked to ${x},${y}`);
  } catch (error) {
    throw new Error(`${error.message} ${await page.evaluate(PLAYER_STATE).catch(() => "?")}`);
  }
}

async function sitOnChair(page) {
  await walkTo(page, 3, 8);
  await page.evaluate("$gamePlayer.setDirection(8); 0");
  await pressOk(page);
  await page.waitFor(SEATED, 10000, "sat on the chair");
}

const near = (value, target, tolerance) => Math.abs(value - target) <= tolerance;

export default async (page) => {
  const out = {};
  try {
    const boot = await startBackend();
    await installFakeDiscordSdk(page);
    await page.navigate(gameUrl(boot.build, `instance_id=smoke&frame_id=smoke&platform=mobile&guild_id=${HOME}`, ACTIVITY_ORIGIN));
    await page.waitFor(IN_WORLD, 90000, "left the wait room");
    await until(async () => (await state()).sessions.find((s) => s.user_id === ME && s.guild_id === HOME), 20000, "joined the room");
    await page.waitFor(`$gameMap.mapId() === 2 && ${SNAP}.catalogLoaded && ${SNAP}.guildId === '${HOME}'`, 15000, "space furniture loaded");
    out.subscribed = (await page.evaluate("window.__sdkCalls")).filter((c) => c[0] === "subscribe").map((c) => c[1]);
    check(out.subscribed.includes("THERMAL_STATE_UPDATE"), "the mobile client subscribes to thermal updates");

    // A chair at (3,7), placed by the admin through the panel.
    await page.evaluate(click("#ed-launcher"));
    await page.evaluate(click(`#ed-grid [data-item="chair_wood"]`));
    await page.evaluate("ExploreRooms.tapCell(3, 7); 0");
    await until(async () => (await state()).objects[HOME].length === 1, 10000, "chair stored");
    await page.evaluate(click("#ed-launcher"));
    await page.evaluate(INSTALL_RENDER_COUNTER);

    // 1) Standing: every tick is drawn.
    out.standing = await page.evaluate(SAMPLE);
    const logic = out.standing.logic;
    check(out.standing.cap === 0 && logic >= 50, "standing: no cap, the game runs at full speed");
    check(near(out.standing.renders, logic, logic * 0.1), "standing: one redraw per logic frame");

    // 2) Seated: full rate for the first 2 s, then 30 FPS; the logic does not slow down.
    await sitOnChair(page);
    out.settleMs = await page.waitFor(capIs(30), 6000, "idle after sitting");
    check(out.settleMs >= 1500, "the redraw rate drops only after the player has settled");
    out.seated = await page.evaluate(SAMPLE);
    check(JSON.stringify(out.seated.reasons) === '["seated"]', "seated is the reason");
    check(near(out.seated.renders, 30, 4), "seated: about 30 redraws a second");
    check(near(out.seated.logic, logic, logic * 0.1), "seated: the game logic keeps its speed");

    // 3) A key press while seated (Shift does nothing here): full rate again, idle 2 s later.
    await press(page, "Shift", 16);
    out.afterKeyMs = await page.waitFor(capIs(0), 2000, "full rate after a key press");
    check(await page.evaluate(SEATED), "still seated after the key press");
    out.resettleMs = await page.waitFor(capIs(30), 6000, "idle again");
    check(out.resettleMs >= 1200, "a key press restarts the settle time");

    // 4) Standing up restores the full rate at once.
    await press(page, "ArrowDown", 40);
    await page.waitFor(`!${SEATED}`, 5000, "stood up");
    out.standUpMs = await page.waitFor(capIs(0), 2000, "full rate after standing up");
    check(out.standUpMs <= 500, "standing up restores the full rate at once");

    // 5) Picture-in-picture: 30 FPS even while standing; back to normal afterwards.
    await page.evaluate(fire("ACTIVITY_LAYOUT_MODE_UPDATE", { layout_mode: 1 }));
    out.pip = await page.evaluate(SAMPLE);
    check(out.pip.cap === 30 && JSON.stringify(out.pip.reasons) === '["pip"]', "picture-in-picture caps the redraw rate");
    check(near(out.pip.renders, 30, 4) && near(out.pip.logic, logic, logic * 0.1), "picture-in-picture: 30 redraws, full-speed logic");
    await page.evaluate(fire("ACTIVITY_LAYOUT_MODE_UPDATE", { layout_mode: 0 }));
    await page.waitFor(capIs(0), 2000, "full rate after leaving picture-in-picture");

    // 6) Thermal state SERIOUS: 30 FPS while walking around, 20 FPS while seated.
    await page.evaluate(fire("THERMAL_STATE_UPDATE", { thermal_state: 2 }));
    await page.waitFor(capIs(30), 2000, "hot: capped while standing");
    await sitOnChair(page);
    await page.waitFor(capIs(20), 6000, "hot and seated");
    out.hotSeated = await page.evaluate(SAMPLE);
    check(JSON.stringify(out.hotSeated.reasons) === '["seated","thermal"]', "seated and hot are both reasons");
    check(near(out.hotSeated.renders, 20, 3) && near(out.hotSeated.logic, logic, logic * 0.1), "hot and seated: 20 redraws, full-speed logic");

    // 7) Cooled down: back to the seated rate; standing up removes the cap.
    await page.evaluate(fire("THERMAL_STATE_UPDATE", { thermal_state: 0 }));
    await page.waitFor(capIs(30), 2000, "cooled down while seated");
    await press(page, "ArrowDown", 40);
    await page.waitFor(`!${SEATED} && ${capIs(0)}`, 5000, "stood up, no cap");
    out.after = await page.evaluate(SAMPLE);
    check(out.after.cap === 0 && near(out.after.renders, out.after.logic, out.after.logic * 0.1), "back to one redraw per logic frame");

    // 8) A 120 Hz screen: the ticker is paused and driven by hand with half-frame ticks, the way PIXI
    //    calls RMMZ on a 120 Hz display. The logic runs on every other tick; the ticks in between
    //    would draw the same picture again, so they are skipped.
    out.highRefresh = await page.evaluate(HIGH_REFRESH);
    check(out.highRefresh.logic >= 55 && out.highRefresh.logic <= 65, "120 Hz: the logic runs on about every other tick");
    check(out.highRefresh.renders <= out.highRefresh.logic + 1, "120 Hz: no redraw without a logic update");
    check(out.highRefresh.renders >= out.highRefresh.logic - 1, "120 Hz: every logic update is drawn");
    await sleep(500);
    out.afterHighRefresh = await page.evaluate(SAMPLE);
    check(near(out.afterHighRefresh.renders, out.afterHighRefresh.logic, out.afterHighRefresh.logic * 0.1)
      && out.afterHighRefresh.logic >= 50, "the normal loop runs again afterwards");
    return out;
  } finally {
    stopBackend();
  }
};
