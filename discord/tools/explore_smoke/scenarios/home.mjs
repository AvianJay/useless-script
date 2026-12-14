// Personal rooms (Phase 3): a launch without a server (a DM) lands in the host's room -> only the owner
// decorates, with furniture that is not tied to a server -> a friend from the same Activity comes in,
// cannot decorate, sits and leaves a note -> someone from another Activity is turned away -> the room
// door in the lobby lists your room and the rooms of people in this Activity -> visiting a friend's room
// -> an Activity Discord does not confirm only opens your own room -> the door plate in English.
//   SMOKE_SHOTS=<folder>   also save screenshots of the room, the room list and the panel
import path from "node:path";
import {
  startBackend, stopBackend, state, post, until, sleep, gameUrl, check, pressOk, holdKey,
  installFakeDiscordSdk, IN_WORLD, IN_OWN_ROOM, ACTIVITY_ORIGIN, ORIGIN, walkToLobby,
} from "../harness.mjs";

const ME = "4242";
const PEER = "5151";
const MY_ROOM = `u${ME}`;
const PEER_ROOM = `u${PEER}`;
const DM = "i-1-pc-777"; // the DM where both of us opened the Activity
const OTHER_DM = "i-2-pc-888";
const HOME_DOOR = { x: 13, y: 9 }; // the room door in the lobby (Map001)
const SNAP = "ExploreRooms.snapshot()";
const STREET = "ExploreStreet.snapshot()";
const SHOWN = (id) => `(() => { const el = document.getElementById('${id}'); return !!el && getComputedStyle(el).display !== 'none'; })()`;
const click = (selector) => `(() => { const el = document.querySelector('${selector}'); if (!el) return false; el.click(); return true; })()`;
const pick = (item) => click(`#ed-grid [data-item="${item}"]`);
const tap = (x, y) => `ExploreRooms.tapCell(${x}, ${y}); 0`;
const REMOTE = `$gameMap.events().some((e) => e && e._eventData && e._eventData.uniqueId === 'explore_remote_player:${PEER}')`;
const session = (st) => st.sessions.find((s) => s.user_id === ME);
const peerEvents = async (name) => (await (await fetch(`${ORIGIN}/__test/peer/events`)).json()).filter(([event]) => event === name).map(([, data]) => data);
const home = async () => Object.fromEntries((await state()).metrics.filter((row) => row[0] === "home").map((row) => [row[1], row[3]]));
// Every item the panel offers, tab by tab (the grid shows one category at a time)
const PANEL_ITEMS = `(() => {
  const ids = [];
  const notes = [];
  for (const tab of document.querySelectorAll('#ed-tabs button')) {
    tab.click();
    for (const el of document.querySelectorAll('#ed-grid [data-item]')) ids.push(el.dataset.item);
    if (document.getElementById('ed-home-note')) notes.push(tab.textContent);
  }
  document.querySelector('#ed-tabs button').click();
  return { ids, notes };
})()`;

const postJson = async (route, body) => {
  const response = await fetch(`${ORIGIN}${route}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}),
  });
  if (!response.ok) throw new Error(`${route} failed with ${response.status}`);
  return response.json();
};

/** Like page.waitFor, but returns the expression's value. */
async function waitValue(page, expression, timeoutMs, label) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    const value = await page.evaluate(expression).catch(() => null);
    if (value) return value;
    await sleep(100);
  }
  throw new Error("timeout waiting for: " + label);
}

/** Walk down into the room's door (one cell below the landing spot) until the lobby loads. */
async function walkOut(page) {
  for (let i = 0; i < 5 && !(await page.evaluate("$gameMap.mapId() === 1")); i++) {
    await holdKey(page, "ArrowDown");
    await sleep(700);
  }
  await page.waitFor(`${IN_WORLD} && $gameMap.mapId() === 1`, 30000, "out in the lobby");
}

/** Stand below the lobby's room door, face it and press OK: the real event opens the room list. */
async function openRoomDoor(page) {
  await page.waitFor("!SceneManager._scene.isBusy()", 10000, "lobby faded in");
  await page.evaluate(`$gamePlayer.locate(${HOME_DOOR.x}, ${HOME_DOOR.y + 1}); $gamePlayer.setDirection(8); 0`);
  await sleep(200);
  await pressOk(page);
  return waitValue(page, `${STREET}.open && ${STREET}.mode === 'homes' && ${STREET}.homes`, 10000, "the room list loaded");
}

export default async (page) => {
  const out = {};
  const shot = async (name) => {
    if (process.env.SMOKE_SHOTS) await page.screenshot(path.join(process.env.SMOKE_SHOTS, name));
  };
  try {
    const boot = await startBackend();
    await installFakeDiscordSdk(page);
    const launch = async (instance) => {
      await page.navigate(gameUrl(boot.build, `instance_id=${instance}&frame_id=smoke&platform=desktop`, ACTIVITY_ORIGIN));
      await page.waitFor(IN_OWN_ROOM, 90000, "landed in my room");
      await page.waitFor(`${SNAP}.guildId === '${MY_ROOM}' && ${SNAP}.decor && ${SNAP}.catalogLoaded`, 10000, "room data loaded");
    };
    // Discord lists both of us in the DM's Activity
    await postJson(`/__test/activity/${DM}`, { users: [ME, PEER] });

    // 1) Opened in a DM: you are the first one in, so it is your room. Only you decorate.
    await launch(DM);
    await until(async () => session(await state())?.guild_id === MY_ROOM, 20000, "joined my room on the server");
    out.landed = await page.evaluate(`({ map: $gameMap.mapId(), pos: [$gamePlayer.x, $gamePlayer.y], room: DiscordExploreBridge.currentGuildId(),
      kind: ${SNAP}.kind, plate: ${SNAP}.plate, decor: ${SNAP}.decor, mascot: !!(window.ExploreMascot && ExploreMascot.snapshot && ExploreMascot.snapshot().data) })`);
    check(out.landed.map === 2 && out.landed.kind === "home", `a personal room on the space map (got ${JSON.stringify(out.landed)})`);
    check(out.landed.plate === "smoke 的房間", `the door plate has my name (got ${out.landed.plate})`);
    check(out.landed.decor.can_decorate && out.landed.decor.can_manage, "the owner decorates");
    check(!out.landed.mascot, "no mascot in a personal room");
    const presence = (await page.evaluate("window.__sdkCalls")).filter((c) => c[0] === "setActivity").map((c) => c[1].activity.details);
    out.presence = presence[presence.length - 1];
    check(out.presence === "在 smoke 的房間", `Discord shows where I am (got ${out.presence})`);
    check(!(await page.evaluate(SHOWN("explore-growth-shell"))) && !(await page.evaluate(SHOWN("explore-editor-shell"))), "no growth card and no tile editor in a room");

    await page.waitFor(SHOWN("explore-decor-shell"), 10000, "the decorate button");
    check(await page.evaluate(click("#ed-launcher")), "opened the decorate panel");
    out.panel = await page.evaluate(PANEL_ITEMS);
    out.panel.title = await page.evaluate("document.getElementById('ed-title').textContent");
    out.panel.memberToggle = await page.evaluate(SHOWN("ed-member-row"));
    for (const serverOnly of ["emoji_frame", "sticker_poster", "voice_board", "orchestrion", "feast_table", "monument"]) {
      check(!out.panel.ids.includes(serverOnly), `${serverOnly} stays in server spaces`);
    }
    for (const fits of ["sofa", "guestbook", "piano", "teddy_bear", "souvenir_metal_pipe"]) {
      check(out.panel.ids.includes(fits), `${fits} is offered`);
    }
    check(out.panel.notes.length > 0 && !out.panel.memberToggle && out.panel.title === "🪑 佈置房間", `room wording, no member toggle (got ${JSON.stringify({ notes: out.panel.notes, title: out.panel.title })})`);
    await shot("home-panel.png");

    for (const [item, x, y] of [["sofa", 8, 8], ["guestbook", 3, 7]]) {
      check(await page.evaluate(pick(item)), `picked ${item}`);
      await page.evaluate(tap(x, y));
    }
    const placed = await until(async () => {
      const objects = (await state()).homes[MY_ROOM].objects;
      return objects.length === 2 && objects;
    }, 10000, "furniture stored in my room");
    out.placed = placed.value.map((o) => o.item_id).sort();
    check(JSON.stringify(out.placed) === JSON.stringify(["guestbook", "sofa"]), `stored (got ${out.placed})`);
    await page.evaluate(click("#ed-launcher"));
    await shot("home-room.png");

    // 2) A friend from the same Activity comes in: sees my furniture, cannot decorate, leaves a note.
    await post(`/__test/peer/start/9/9?room=${MY_ROOM}&instance=${DM}`);
    await page.waitFor(REMOTE, 10000, "my friend appears in my room");
    await post("/__test/peer/place/table_small/14/9");
    const refused = await until(async () => (await peerEvents("decor_error"))[0], 5000, "the friend's furniture is refused");
    out.friendDecor = refused.value.code;
    check(out.friendDecor === "forbidden", `only the owner decorates (got ${out.friendDecor})`);
    await post(`/__test/peer/note/${encodeURIComponent("nice room")}`);
    await page.waitFor(`${SNAP}.board.notes.some((n) => n.text === 'nice room' && n.user_id === '${PEER}')`, 5000, "the note arrives");
    const st = await state();
    check(st.homes[MY_ROOM].objects.length === 2 && st.homes[MY_ROOM].notes.length === 1, "nothing else changed");
    check(st.bridge.length === 0, "nothing is posted to Discord from a room");
    await post("/__test/peer/stop");
    await page.waitFor(`!${REMOTE}`, 10000, "my friend left");

    // 3) Someone from another Activity is turned away.
    await post(`/__test/peer/start/9/9?room=${MY_ROOM}&instance=${OTHER_DM}`);
    const turnedAway = await until(async () => (await peerEvents("error"))[0], 5000, "the stranger is refused");
    out.stranger = turnedAway.value;
    check(out.stranger.message === "Forbidden", `another Activity cannot come in (got ${JSON.stringify(out.stranger)})`);
    await post("/__test/peer/stop");

    // 4) The door plate explains who can come in; no visitor list in a room.
    await page.evaluate("$gamePlayer.locate(12, 10); $gamePlayer.setDirection(2); 0");
    await sleep(200);
    await pressOk(page);
    await page.waitFor("document.getElementById('ex-heading') && document.getElementById('ex-heading').textContent === '🔑 誰能來'", 5000, "the door card");
    check(!(await page.evaluate(SHOWN("ex-hide-row"))), "no visitor settings in a room");
    await page.evaluate(click("#ex-close"));
    await page.evaluate("$gamePlayer.locate(11, 11); 0"); // back to the doorway

    // 5) Out to the lobby; the room door lists my room and my friend's.
    await walkToLobby(page);
    out.rooms = await openRoomDoor(page);
    check(JSON.stringify(out.rooms.map((r) => [r.room, r.mine, r.inside])) === JSON.stringify([[MY_ROOM, true, 0], [PEER_ROOM, false, 0]]),
      `my room first, then my friend's; nobody inside (got ${JSON.stringify(out.rooms)})`);
    out.roomLabels = await page.evaluate("[...document.querySelectorAll('#est-list [data-home]')].map((row) => row.textContent)");
    check(out.roomLabels[0].includes("我的房間") && out.roomLabels[1].includes("peer 的房間"), `labels (got ${JSON.stringify(out.roomLabels)})`);
    await shot("home-list.png");

    // 6) Visiting my friend's room: their plate, nothing to decorate.
    check(await page.evaluate(click(`#est-list [data-go="${PEER_ROOM}"]`)), "picked my friend's room");
    await page.waitFor(`${IN_WORLD} && $gameMap.mapId() === 2 && ${SNAP}.guildId === '${PEER_ROOM}' && ${SNAP}.decor`, 30000, "in my friend's room");
    out.visit = await page.evaluate(`({ plate: ${SNAP}.plate, decor: ${SNAP}.decor, objects: ${SNAP}.objects.length })`);
    check(out.visit.plate === "peer 的房間" && !out.visit.decor.can_decorate && out.visit.objects === 0, `a visitor (got ${JSON.stringify(out.visit)})`);
    await sleep(500);
    check(!(await page.evaluate(SHOWN("explore-decor-shell"))), "no decorate button in someone else's room");

    // 7) Back home through the lobby: my furniture is still there.
    await walkOut(page);
    await openRoomDoor(page);
    check(await page.evaluate(click(`#est-list [data-go="${MY_ROOM}"]`)), "picked my room");
    await page.waitFor(`${IN_WORLD} && ${SNAP}.guildId === '${MY_ROOM}' && ${SNAP}.objects.length === 2`, 30000, "back in my room");

    // 8) An Activity Discord does not list me in: only my own room, and the list explains why.
    await launch("i-9-pc-unknown");
    out.unconfirmed = await page.evaluate("DiscordExploreBridge.request('/api/explore/homes')");
    check(!out.unconfirmed.shared && out.unconfirmed.rooms.length === 1 && out.unconfirmed.rooms[0].room === MY_ROOM,
      `only my room (got ${JSON.stringify(out.unconfirmed)})`);

    // 9) The plate in English.
    await post("/__test/set-locale/en");
    await launch(DM);
    out.english = await page.evaluate(`${SNAP}.plate`);
    check(out.english === "smoke's room", `English plate (got ${out.english})`);
    await post("/__test/set-locale/auto");

    // Anonymous counts only: landings, entering your own / someone else's room, opening the list.
    out.metrics = await home();
    // enter_other: my friend coming into my room, and my visit to theirs
    check(out.metrics.landed === 3 && out.metrics.enter_other === 2 && out.metrics.enter_own >= 3 && out.metrics.list === 3,
      `home metrics (got ${JSON.stringify(out.metrics)})`);
    return out;
  } finally {
    stopBackend();
  }
};
