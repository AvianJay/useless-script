// Seats in a server space (ExploreRooms.js) with two players: the browser and a second Socket.IO
// client inside the mock backend ("peer"). Sit with the OK key -> drawn in front of the chair ->
// the peer joins and sees the seat -> the peer sits and the browser draws it seated -> stand up by
// tapping the map -> a taken seat is refused -> sit by tapping a seat -> picking up the sofa stands
// both players up.
//   SMOKE_SHOTS=<folder>   also save a screenshot of two players on the sofa
import path from "node:path";
import {
  startBackend, stopBackend, state, post, until, gameUrl, check, pressOk,
  installFakeDiscordSdk, IN_WORLD, ACTIVITY_ORIGIN, GUILDS, ORIGIN,
} from "../harness.mjs";

const HOME = GUILDS.home;
const ME = "4242";
const PEER = "5151";
const SNAP = "ExploreRooms.snapshot()";
const click = (selector) => `(() => { const el = document.querySelector('${selector}'); if (!el) return false; el.click(); return true; })()`;
const pick = (item) => click(`#ed-grid [data-item="${item}"]`);
const tap = (x, y) => `ExploreRooms.tapCell(${x}, ${y}); 0`;
const playerIn = async (uid) => ((await state()).players[HOME] || {})[uid];
const peerEvents = async () => (await fetch(`${ORIGIN}/__test/peer/events`)).json();
const REMOTE = `$gameMap.events().find((e) => e && e._eventData && e._eventData.uniqueId === 'explore_remote_player:${PEER}')`;
const SEATED = (expr, x, y) => `(() => { const c = ${expr}; return !!c && !!c._exploreSeat && c.x === ${x} && c.y === ${y}; })()`;
const STANDING = (expr) => `(() => { const c = ${expr}; return !!c && !c._exploreSeat; })()`;
// Where a character's sprite and a piece of furniture end up in the tilemap's draw order.
const ORDER = (expr, objX, objY) => `(() => {
  const set = SceneManager._scene._spriteset;
  const character = ${expr};
  const sprite = set._characterSprites.find((s) => s._character === character);
  const furniture = set._exploreFurnitureSprites.find((s) => s._object.x === ${objX} && s._object.y === ${objY});
  set._tilemap._sortChildren();
  return { character: set._tilemap.children.indexOf(sprite), furniture: set._tilemap.children.indexOf(furniture), pivot: sprite.pivot.y, z: sprite.z };
})()`;

async function walkTo(page, x, y) {
  await page.evaluate(`$gameTemp.setDestination(${x}, ${y}); 0`);
  await page.waitFor(`$gamePlayer.x === ${x} && $gamePlayer.y === ${y} && !$gamePlayer.isMoving()`, 15000, `walked to ${x},${y}`);
}

export default async (page) => {
  const out = {};
  try {
    const boot = await startBackend();
    await installFakeDiscordSdk(page);
    await page.navigate(gameUrl(boot.build, `instance_id=smoke&frame_id=smoke&platform=desktop&guild_id=${HOME}`, ACTIVITY_ORIGIN));
    await page.waitFor(IN_WORLD, 90000, "left the wait room");
    await until(async () => (await state()).sessions.find((s) => s.user_id === ME && s.guild_id === HOME), 20000, "joined the room");
    await page.waitFor(`$gameMap.mapId() === 2 && ${SNAP}.catalogLoaded && ${SNAP}.guildId === '${HOME}'`, 15000, "space furniture loaded");

    // A chair at (3,7) and a 4-wide sofa at (7..10, 8), placed by the admin through the panel.
    await page.evaluate(click("#ed-launcher"));
    await page.evaluate(pick("chair_wood"));
    await page.evaluate(tap(3, 7));
    await page.evaluate(pick("sofa"));
    await page.evaluate(tap(8, 8));
    await until(async () => (await state()).objects[HOME].length === 2, 10000, "furniture stored");
    await page.evaluate(click("#ed-launcher")); // close the panel: taps move the player again
    out.seatCells = await page.evaluate("[[3,7],[7,8],[10,8],[8,7],[6,8]].map(([x, y]) => ExploreRooms.seatAt(x, y))");
    check(JSON.stringify(out.seatCells) === "[true,true,true,false,false]", "the bottom row of seat furniture can be sat on");

    // 1) Sit on the chair with the OK key while facing it.
    await walkTo(page, 3, 8);
    await page.evaluate("$gamePlayer.setDirection(8); 0");
    await pressOk(page);
    await page.waitFor(SEATED("$gamePlayer", 3, 7), 10000, "sat on the chair");
    await until(async () => (await playerIn(ME))?.seat?.x === 3, 10000, "the server knows the seat");
    out.chair = await page.evaluate(ORDER("$gamePlayer", 3, 7));
    check(out.chair.character > out.chair.furniture && out.chair.pivot > 0, "a seated player is drawn in front of the chair");

    // 2) The peer joins: the room snapshot already shows the browser player seated.
    await post("/__test/peer/start/8/9");
    await page.waitFor(`!!${REMOTE}`, 15000, "peer shown in the browser");
    const snapshot = await until(async () => (await peerEvents()).find(([name]) => name === "room_state"), 10000, "peer got the room state");
    out.peerSawSeat = (snapshot.value[1].players.find((p) => p.user_id === ME) || {}).seat;
    check(out.peerSawSeat && out.peerSawSeat.x === 3 && out.peerSawSeat.y === 7, "a player joining later sees who is seated");

    // 3) The peer sits on the sofa: the browser draws it seated, in front of the sofa.
    await post("/__test/peer/sit/8/8");
    await page.waitFor(SEATED(REMOTE, 8, 8), 10000, "peer drawn seated");
    out.peerOnSofa = await page.evaluate(ORDER(REMOTE, 7, 8));
    check(out.peerOnSofa.character > out.peerOnSofa.furniture && out.peerOnSofa.z === 3, "the peer is drawn in front of the sofa");

    // 4) Stand up by tapping the map; the peer is told.
    await page.evaluate("$gameTemp.setDestination(5, 9); 0");
    await page.waitFor(`$gamePlayer.x === 5 && $gamePlayer.y === 9 && ${STANDING("$gamePlayer")}`, 15000, "stood up and walked on");
    await until(async () => (await playerIn(ME))?.seat === null, 10000, "the server knows the player stood up");
    await until(async () => (await peerEvents()).some(([name, data]) => name === "user_stood" && data.user_id === ME), 10000, "peer told the player stood up");

    // 5) The peer's seat is taken: refused, the player stays where it was.
    await walkTo(page, 8, 9);
    await page.evaluate("$gamePlayer.setDirection(8); 0");
    await pressOk(page);
    await page.sleep(1500);
    out.refused = await page.evaluate(`({ seated: !!$gamePlayer._exploreSeat, x: $gamePlayer.x, y: $gamePlayer.y })`);
    check(!out.refused.seated && out.refused.x === 8 && out.refused.y === 9, "a taken seat is refused");

    // 6) Sit by tapping a free seat on the sofa (walks next to it, then sits).
    await page.evaluate("$gameTemp.setDestination(9, 8); 0");
    await page.waitFor(SEATED("$gamePlayer", 9, 8), 15000, "sat on the sofa by tapping it");
    await until(async () => (await peerEvents()).some(([name, data]) => name === "user_seated" && data.user_id === ME && data.x === 9), 10000, "peer told the player sat down");
    if (process.env.SMOKE_SHOTS) {
      await page.sleep(500);
      await page.screenshot(path.join(process.env.SMOKE_SHOTS, "seats-sofa.png"));
    }

    // 7) Picking up the sofa stands both players up where they are.
    await page.evaluate(click("#ed-launcher"));
    await page.evaluate(click("#ed-remove"));
    await page.evaluate(tap(8, 7)); // the backrest, above the footprint
    await until(async () => (await state()).objects[HOME].length === 1, 10000, "sofa picked up");
    await page.waitFor(`${STANDING("$gamePlayer")} && ${STANDING(REMOTE)}`, 10000, "both players stand after the sofa is gone");
    const stood = (await peerEvents()).filter(([name]) => name === "user_stood").map(([, data]) => data.user_id);
    check(stood.includes(PEER), "the peer is told it stood up");
    out.after = { me: await playerIn(ME), peer: await playerIn(PEER) };
    check(out.after.me.seat === null && out.after.peer.seat === null, "the server freed both seats");
    return out;
  } finally {
    await post("/__test/peer/stop").catch(() => null);
    stopBackend();
  }
};
