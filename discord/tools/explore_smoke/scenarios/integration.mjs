// End to end against the real backend handlers with a fake Discord SDK:
// login -> socket join -> metrics -> layout support -> token refresh -> server drops an expired
// session -> bot restart.
// The game is opened on an Activity-shaped hostname (<client id>.discordsays.com).
//
//   SMOKE_PLATFORM=desktop|mobile   platform reported by the fake SDK (default desktop)
//   SMOKE_CLICK=1                   for builds that still have the "click to start" gate
//   SMOKE_LEGACY_LOGIN=1            the backend answers 404 on the merged login endpoint
import {
  startBackend, stopBackend, state, post, until, sleep, gameUrl, check, apiCount,
  installFakeDiscordSdk, IN_WORLD, ACTIVITY_ORIGIN, CLIENT_ID,
} from "../harness.mjs";

const PLATFORM = process.env.SMOKE_PLATFORM || "desktop";
const metric = (st, name, dim) => st.metrics.filter((m) => m[0] === name && m[1] === dim).reduce((n, m) => n + m[3], 0);
const joined = (st) => st.sessions.find((s) => s.user_id === "4242" && s.guild_id);
const sdkCalls = async (page, name) => (await page.evaluate("window.__sdkCalls")).filter((c) => c[0] === name);
const request = (route) => `DiscordExploreBridge.request('${route}').then(d => ({ ok: true, data: d }), e => ({ ok: false, status: e.status, message: e.message }))`;

const SHELLS = "['explore-music-shell','explore-chat-shell','explore-editor-shell'].map(id => document.getElementById(id)).filter(Boolean)";
const VISIBLE_DOCK = `${SHELLS}.filter(el => getComputedStyle(el).display !== 'none').map(el => { const r = el.getBoundingClientRect(); return { id: el.id, left: Math.round(r.left), bottomGap: Math.round(window.innerHeight - r.bottom) }; })`;
const fireLayoutMode = (mode) => `window.__sdkSubs.ACTIVITY_LAYOUT_MODE_UPDATE[0]({ layout_mode: ${mode} }); 0`;
const setSafeArea = (left, bottom) => `document.documentElement.style.setProperty('--discord-safe-area-inset-left', '${left}'); document.documentElement.style.setProperty('--discord-safe-area-inset-bottom', '${bottom}'); 0`;

export default async (page) => {
  const out = { platform: PLATFORM };
  try {
    const boot = await startBackend();
    await installFakeDiscordSdk(page);
    await page.navigate(gameUrl(boot.build, `instance_id=smoke&frame_id=smoke&platform=${PLATFORM}`, ACTIVITY_ORIGIN));

    // 1) Login flow -> world map, controllable.
    if (process.env.SMOKE_CLICK) {
      await page.waitFor("typeof $gameSwitches !== 'undefined' && $gameSwitches && $gameSwitches.value(1)", 60000, "auth finished");
      await sleep(4500);
      await page.evaluate("$gameSwitches.setValue(2, true); 0");
    }
    await page.waitFor(IN_WORLD, 90000, "reach the world");
    out.landed = await page.evaluate("({ map: $gameMap.mapId(), pos: [$gamePlayer.x, $gamePlayer.y], speed: $gamePlayer.moveSpeed(), authenticated: DiscordExploreBridge.isAuthenticated(), devMode: DiscordExploreBridge.isDevMode() })");
    out.marks = await page.evaluate("ExploreTelemetry.snapshot()");
    check(out.landed.authenticated && !out.landed.devMode, "logged in through the (fake) SDK");
    check(out.landed.speed === 4, "the wait room's walking speed does not leak into the world");

    // Round trips spent on logging in. Builds with the merged login use one backend call and
    // take the client id from the hostname; older builds are only recorded.
    const afterLogin = await state();
    const count = (route) => apiCount(afterLogin, route);
    out.loginRequests = {
      status: count("GET /api/status"),
      session: count("POST /api/explore/auth/session"),
      legacyExchange: count("POST /api/explore/authenticate"),
      legacyToken: count("POST /api/explore/auth/discord-token"),
      me: count("GET /api/explore/me"),
      saveData: count("GET /api/explore/me/save-data"),
      quests: count("GET /api/explore/quests"),
      sdkClientId: (await sdkCalls(page, "construct")).map((c) => c[1]),
    };
    if (out.loginRequests.session) {
      const r = out.loginRequests;
      if (process.env.SMOKE_LEGACY_LOGIN) {
        check(r.session === 1 && r.legacyExchange === 1 && r.legacyToken === 1 && r.me === 1, "falls back to the two-step login on an older backend");
      } else {
        check(r.session === 1 && r.status + r.legacyExchange + r.legacyToken + r.me + r.saveData + r.quests === 0, "login takes a single backend round trip");
      }
      check(r.sdkClientId.length === 1 && r.sdkClientId[0] === CLIENT_ID, "the client id comes from the Activity hostname");
    }

    // 2) Socket joined; platform and boot timings stored by the real backend.
    const first = await until(async () => {
      const st = await state();
      return joined(st) && metric(st, "boot_ms", `${PLATFORM}:ready`) ? st : null;
    }, 20000, "session joined and boot telemetry stored");
    out.session = joined(first.value);
    out.metrics = {
      session_start: metric(first.value, "session_start", PLATFORM),
      boot_ready: metric(first.value, "boot_ms", `${PLATFORM}:ready`),
      step_gate_to_ready: metric(first.value, "boot_step_ms", `${PLATFORM}:gate_to_ready`),
    };
    check(out.session.platform === PLATFORM, "the session carries the client platform");
    check(out.metrics.session_start === 1 && out.metrics.step_gate_to_ready === 1, "session and boot metrics recorded once");
    // Login step timing (builds that mark the login steps): sent as soon as the socket connects.
    if (await page.evaluate("typeof ExploreTelemetry.markLogin === 'function'")) {
      const loginSteps = first.value.metrics.filter((m) => m[0] === "login_step_ms" && m[1].startsWith(`${PLATFORM}:`));
      out.metrics.login_steps = loginSteps.map((m) => m[1].slice(PLATFORM.length + 1)).sort();
      check(metric(first.value, "login_step_ms", `${PLATFORM}:total`) === 1, "login step timing recorded once");
      check(out.metrics.login_steps.includes("sdk_to_code") && !out.metrics.login_steps.some((s) => s.includes("scripts")), "login steps come from the login marks only");
    }

    // 3) Layout support (builds without it simply do not subscribe).
    const lockCalls = (await sdkCalls(page, "setOrientationLockState")).map((c) => c[1]);
    const subscribed = (await sdkCalls(page, "subscribe")).map((c) => c[1]);
    out.sdk = { orientationLock: lockCalls, subscribed };
    if (subscribed.length) {
      check(lockCalls.length === (PLATFORM === "mobile" ? 1 : 0), "orientation is locked on mobile only");
      // Builds with the idle display (ExploreIdle.js) also lower the redraw rate in
      // picture-in-picture and follow the thermal state, which Discord only sends on mobile.
      const hasIdle = await page.evaluate("typeof ExploreIdle !== 'undefined'");
      if (hasIdle) {
        check(subscribed.includes("THERMAL_STATE_UPDATE") === (PLATFORM === "mobile"), "thermal updates are subscribed on mobile only");
      }
      const idlePip = () => page.evaluate("typeof ExploreIdle !== 'undefined' && ExploreIdle.snapshot().pip");
      const normal = await page.evaluate(VISIBLE_DOCK);
      await page.evaluate(fireLayoutMode(1));
      const inPip = await page.evaluate(VISIBLE_DOCK);
      const idleInPip = await idlePip();
      await page.evaluate(fireLayoutMode(0));
      const afterPip = await page.evaluate(VISIBLE_DOCK);
      if (hasIdle) check(idleInPip && !(await idlePip()), "picture-in-picture reaches the idle display");
      await page.evaluate(setSafeArea("40px", "20px"));
      const withSafeArea = await page.evaluate(VISIBLE_DOCK);
      await page.evaluate(setSafeArea("0px", "0px"));
      out.dock = { normal, inPip, afterPip: afterPip.length, withSafeArea };
      check(normal.length > 0 && inPip.length === 0 && afterPip.length === normal.length, "the dock hides in picture-in-picture and comes back");
      check(withSafeArea[0].left === normal[0].left + 40 && withSafeArea[0].bottomGap === normal[0].bottomGap + 20, "the dock respects the safe area");
    }

    // 4) Explore token forgotten by the server: HTTP 401 -> silent re-exchange -> retry.
    const verifyBefore = (await state()).counters.verify;
    await post("/__test/forget-tokens");
    out.http401Retry = await page.evaluate(request("/api/explore/me"));
    out.http401Retry.tokenReExchanges = (await state()).counters.verify - verifyBefore;
    check(out.http401Retry.ok && out.http401Retry.tokenReExchanges === 1, "a 401 is retried after one token re-exchange");

    // 5) The Discord access token expired as well: silent re-authorize through the SDK.
    await post("/__test/forget-tokens");
    await post("/__test/expire-discord-token");
    out.reauthorize = await page.evaluate(request("/api/explore/me"));
    out.reauthorize.sdkAuthorizeCalls = (await sdkCalls(page, "authorize")).length;
    check(out.reauthorize.ok && out.reauthorize.sdkAuthorizeCalls === 2, "falls back to a silent SDK re-authorize");

    // 5b) The socket still carries the login token the server forgot (what an expired token looks like):
    // the access check drops the connection, and socket.io does not reconnect by itself after a
    // server-side disconnect. The client must get a new token and come back on its own.
    const oldSid = joined(await state()).sid;
    const verifyBeforeDrop = (await state()).counters.verify;
    const errorsBeforeDrop = page.errors.length;
    await post("/__test/revalidate");
    const rejoined = await until(async () => {
      const s = joined(await state());
      return s && s.sid !== oldSid ? s : null;
    }, 20000, "client reconnected after the server dropped its expired session");
    // The server says "Session expired" before dropping the connection; the client logs it as a socket error.
    const dropErrors = page.errors.splice(errorsBeforeDrop);
    out.serverDrop = {
      rejoinedAfterMs: rejoined.ms,
      tokenReExchanges: (await state()).counters.verify - verifyBeforeDrop,
      sdkAuthorizeCalls: (await sdkCalls(page, "authorize")).length,
      expectedErrors: dropErrors,
    };
    check(out.serverDrop.tokenReExchanges >= 1 && out.serverDrop.sdkAuthorizeCalls === 2, "reconnected with a new token, no extra authorize");
    check(dropErrors.every((e) => e.includes("Socket error")), "the only page error is the session-expired notice");

    // 6) Bot restart: the process dies, tokens are gone, the client must come back by itself.
    const errorsBefore = page.errors.length;
    stopBackend();
    await sleep(3000);
    const restarted = await startBackend();
    const back = await until(async () => joined(await state()), 60000, "client rejoined after the restart");
    out.restart = {
      newProcess: restarted.pid !== boot.pid,
      rejoinedAfterMs: back.ms,
      session: back.value,
      tokenReExchanges: (await state()).counters.verify,
      sdkAuthorizeCalls: (await sdkCalls(page, "authorize")).length,
    };
    // Requests that were in flight while the backend was down are expected to fail.
    out.errorsWhileDown = page.errors.splice(errorsBefore).length;
    check(out.restart.newProcess && out.restart.sdkAuthorizeCalls === 2, "rejoined a new process without another authorize");

    // 7) Still playable.
    const before = await page.evaluate("[$gamePlayer.x, $gamePlayer.y]");
    await page.evaluate("$gamePlayer.moveStraight(2); 0");
    await page.waitFor("!$gamePlayer.isMoving()", 5000, "step finished");
    out.moved = { before, after: await page.evaluate("[$gamePlayer.x, $gamePlayer.y]") };
    return out;
  } finally {
    stopBackend();
  }
};
