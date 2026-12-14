// The street (ExploreStreet.js): the lobby's public space directory and the random-visit door.
// The guide lists only spaces anyone can enter (the private server is left out) -> the home server
// turned public shows up as "your server", with the peer counted inside -> "Visit" takes the player
// into the public space as a visitor (counted as a cross-server visit) -> inside it, the directory
// marks "you're here" and a random visit finds nowhere else to go -> back in the lobby the door
// picks the public space (never your own server) -> once it turns private, the door says there is
// nowhere to go and the player stays in the lobby.
//   SMOKE_SHOTS=<folder>   also save a screenshot of the directory
import path from "node:path";
import {
  startBackend, stopBackend, state, post, until, sleep, gameUrl, check, pressOk,
  installFakeDiscordSdk, IN_WORLD, ACTIVITY_ORIGIN, GUILDS, ORIGIN,
} from "../harness.mjs";

const HOME = GUILDS.home;
const PUBLIC = GUILDS.public;
const PRIVATE = GUILDS.private;
const ME = "4242";
const STREET = "ExploreStreet.snapshot()";
const SNAP = "ExploreRooms.snapshot()";
const HINT = "((SceneManager._scene._hintBarSprite || {})._text || '')";
const GUIDE = { x: 13, y: 3 };
const DOOR = { x: 3, y: 3 };
const ROWS = `[...document.querySelectorAll('#est-list [data-space]')].map((row) => ({
  id: row.dataset.space,
  text: row.textContent,
  button: row.querySelector('[data-go]').textContent,
  disabled: row.querySelector('[data-go]').disabled,
}))`;
const postJson = async (route, body) => {
  const response = await fetch(`${ORIGIN}${route}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  if (!response.ok) throw new Error(`${route} failed with ${response.status}`);
  return response.json();
};
const street = async () => Object.fromEntries((await state()).metrics.filter((row) => row[0] === "street").map((row) => [row[1], row[3]]));

/** Like page.waitFor, but returns the expression's value (page.waitFor returns the time it took). */
async function waitValue(page, expression, timeoutMs, label) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    const value = await page.evaluate(expression).catch(() => null);
    if (value) return value;
    await sleep(100);
  }
  throw new Error("timeout waiting for: " + label);
}

async function pressEscape(page) {
  const key = { key: "Escape", code: "Escape", windowsVirtualKeyCode: 27, nativeVirtualKeyCode: 27 };
  await page.send("Input.dispatchKeyEvent", { type: "keyDown", ...key });
  await sleep(80);
  await page.send("Input.dispatchKeyEvent", { type: "keyUp", ...key });
}

/** Stand below a lobby event, face it and press OK (the real event runs its plugin command). */
async function talkTo(page, at) {
  await page.evaluate(`$gamePlayer.locate(${at.x}, ${at.y + 1}); $gamePlayer.setDirection(8); 0`);
  await sleep(200);
  await pressOk(page);
}

export default async (page) => {
  const out = {};
  try {
    const boot = await startBackend();
    await installFakeDiscordSdk(page);
    const launchLobby = async () => {
      await page.navigate(gameUrl(boot.build, "instance_id=smoke&frame_id=smoke&platform=desktop", ACTIVITY_ORIGIN));
      await page.waitFor(`${IN_WORLD} && $gameMap.mapId() === 1`, 90000, "in the lobby");
      await until(async () => (await state()).sessions.find((s) => s.user_id === ME && s.guild_id === "world"), 20000, "joined the lobby");
    };
    await launchLobby();

    // 1) The guide opens the directory: only spaces anyone can enter.
    await talkTo(page, GUIDE);
    await page.waitFor(`${STREET}.open && ${STREET}.spaces`, 10000, "the directory loaded");
    out.first = await page.evaluate(ROWS);
    check(JSON.stringify(out.first.map((r) => r.id)) === JSON.stringify([PUBLIC]), `only the public space (got ${JSON.stringify(out.first)})`);
    check(out.first[0].text.includes("Smoke Public") && out.first[0].text.includes("🐕 小柴 Lv.1"), "name and mascot");
    check(out.first[0].button === "前往" && !out.first[0].disabled, "a visit button");
    check(!(await page.evaluate("$gamePlayer.canMove()")), "the player cannot walk while it is open");
    await pressEscape(page);
    await page.waitFor(`!${STREET}.open && $gamePlayer.canMove()`, 3000, "Escape closes it");

    // 2) The home server turns public and the peer is inside: listed as "your server", busy first.
    await postJson(`/__test/server-config/${HOME}`, { is_public: true });
    await post("/__test/peer/start/5/9");
    await until(async () => (await state()).sessions.some((s) => s.user_id === "5151" && s.guild_id === HOME), 10000, "peer in the home space");
    await talkTo(page, GUIDE);
    await page.waitFor(`${STREET}.open && ${STREET}.spaces && ${STREET}.spaces.length === 2`, 10000, "two spaces listed");
    out.second = await page.evaluate(ROWS);
    check(out.second[0].id === HOME && out.second[0].text.includes("你的伺服器") && out.second[0].text.includes("🟢 1 人在裡面"), `home first, busy, yours (got ${JSON.stringify(out.second)})`);
    check(!out.second.some((r) => r.id === PRIVATE), "the private server stays out");
    if (process.env.SMOKE_SHOTS) {
      await page.screenshot(path.join(process.env.SMOKE_SHOTS, "street-directory.png"));
    }

    // 3) "Visit" takes the player into the public space as a visitor.
    await page.evaluate(`document.querySelector('#est-list [data-go="${PUBLIC}"]').click(); 0`);
    await page.waitFor(`$gameMap.mapId() === 2 && ${SNAP}.guildId === '${PUBLIC}' && ${SNAP}.catalogLoaded`, 20000, "in the public space");
    await until(async () => (await state()).sessions.find((s) => s.user_id === ME && s.guild_id === PUBLIC), 10000, "joined the public room");
    check(!(await page.evaluate(`${STREET}.open`)), "the directory closed");
    check(!(await page.evaluate(`${SNAP}.decor && ${SNAP}.decor.can_decorate`)), "a visitor cannot decorate");
    out.countsAfterVisit = await street();
    check(out.countsAfterVisit.visit_other === 1 && out.countsAfterVisit.directory === 2, `counted (got ${JSON.stringify(out.countsAfterVisit)})`);

    // 4) Inside, the directory marks where the player is; a random visit finds nowhere else to go.
    await page.evaluate("ExploreStreet.openDirectory(); 0");
    await page.waitFor(`${STREET}.spaces && ${STREET}.spaces.length === 2`, 10000, "directory inside the space");
    const here = (await page.evaluate(ROWS)).find((r) => r.id === PUBLIC);
    check(here.button === "你在這裡" && here.disabled, `"you're here" (got ${JSON.stringify(here)})`);
    await page.evaluate("ExploreStreet.randomVisit(); 0");
    out.nowhere = await waitValue(page, `${STREET}.status`, 5000, "the random visit answered");
    check(out.nowhere === "現在沒有別人的公開空間可以逛。", `neither this space nor your own (got ${out.nowhere})`);
    check(await page.evaluate(`$gameMap.mapId() === 2 && ${SNAP}.guildId === '${PUBLIC}'`), "still in the public space");
    await page.evaluate("ExploreStreet.closeCard(); 0");

    // 5) Back in the lobby, the door picks the public space (never your own server).
    await post("/__test/peer/stop");
    await launchLobby();
    await talkTo(page, DOOR);
    await page.waitFor(`$gameMap.mapId() === 2 && ${SNAP}.guildId === '${PUBLIC}'`, 20000, "the door led to the public space");
    // One random visit from the door, one that found nothing (inside the public space); two visits to another server's space.
    await until(async () => (await street()).visit_other === 2, 10000, "the second visit is counted");
    out.countsAfterDoor = await street();
    check(out.countsAfterDoor.random === 1 && out.countsAfterDoor.random_empty === 1, `random visits counted (got ${JSON.stringify(out.countsAfterDoor)})`);

    // 6) The public space turns private: the door has nowhere to go and the player stays.
    //    Leave it first: a guest still inside gets sent out by the access check (tested on its own in the backend tests).
    await launchLobby();
    await postJson(`/__test/server-config/${PUBLIC}`, { is_public: false });
    await talkTo(page, DOOR);
    out.doorHint = await waitValue(page, `${HINT}.includes('沒有別人的公開空間') ? ${HINT} : null`, 5000, "the door's hint");
    await sleep(800);
    check(await page.evaluate("$gameMap.mapId() === 1"), "still in the lobby");
    return out;
  } finally {
    await post("/__test/peer/stop").catch(() => null);
    stopBackend();
  }
};
