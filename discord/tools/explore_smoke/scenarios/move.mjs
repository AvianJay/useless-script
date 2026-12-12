// Moving furniture (ExploreRooms.js) with two players: the browser and a second Socket.IO client
// inside the mock backend ("peer").
// The admin picks the move tool -> taps the sofa the peer sits on, which is drawn faded -> a spot
// taken by other furniture is refused before anything is sent -> the new spot is stored, both
// players see it and the peer stands up -> a one-cell shift that overlaps its own old cells is
// allowed -> tapping its own spot puts it back without sending
// anything -> a painting moves along the wall but not onto the floor, and keeps its emoji -> a
// member moves their own furniture but not someone else's, and the server refuses that too.
//   SMOKE_SHOTS=<folder>   also save a screenshot while the sofa is being carried
import path from "node:path";
import {
  startBackend, stopBackend, state, post, until, gameUrl, check,
  installFakeDiscordSdk, IN_WORLD, ACTIVITY_ORIGIN, GUILDS, ORIGIN,
} from "../harness.mjs";

const HOME = GUILDS.home;
const ME = "4242";
const PEER = "5151";
const SNAP = "ExploreRooms.snapshot()";
const HINT = "((SceneManager._scene._hintBarSprite || {})._text || '')";
const click = (selector) => `(() => { const el = document.querySelector('${selector}'); if (!el) return false; el.click(); return true; })()`;
const tap = (x, y) => `ExploreRooms.tapCell(${x}, ${y}); 0`;
const objects = async () => (await state()).objects[HOME];
const byItem = async (itemId) => (await objects()).find((o) => o.item_id === itemId);
const playerIn = async (uid) => ((await state()).players[HOME] || {})[uid];
const peerEvents = async () => (await fetch(`${ORIGIN}/__test/peer/events`)).json();
const REMOTE = `$gameMap.events().find((e) => e && e._eventData && e._eventData.uniqueId === 'explore_remote_player:${PEER}')`;
const SEATED = (expr, x, y) => `(() => { const c = ${expr}; return !!c && !!c._exploreSeat && c.x === ${x} && c.y === ${y}; })()`;
const STANDING = (expr) => `(() => { const c = ${expr}; return !!c && !c._exploreSeat; })()`;
const SPRITE = (id) => `(((SceneManager._scene._spriteset || {})._exploreFurnitureSprites || []).find((s) => s._object && s._object.id === ${id}) || null)`;
const TOOL_TEXT = "document.getElementById('ed-tool').textContent";

export default async (page) => {
  const out = {};
  try {
    const boot = await startBackend();
    await installFakeDiscordSdk(page);
    const launch = async () => {
      await page.navigate(gameUrl(boot.build, `instance_id=smoke&frame_id=smoke&platform=desktop&guild_id=${HOME}`, ACTIVITY_ORIGIN));
      await page.waitFor(IN_WORLD, 90000, "left the wait room");
      await until(async () => (await state()).sessions.find((s) => s.user_id === ME && s.guild_id === HOME), 20000, "joined the room");
      await page.waitFor(`$gameMap.mapId() === 2 && ${SNAP}.catalogLoaded && ${SNAP}.guildId === '${HOME}'`, 20000, "space furniture loaded");
    };

    // Someone else's 4-wide sofa at (7..10, 8), a stool at (3,5) and a painting at (3,1).
    const sofa = await post("/__test/place-object/sofa/7/8");
    await post("/__test/place-object/stool/3/5");
    const painting = await post("/__test/place-object/emoji_frame/3/1?emoji=6001");
    await launch();
    await page.waitFor(`${SNAP}.objects.length === 3`, 10000, "furniture shown");

    // The peer sits on the sofa.
    await post("/__test/peer/start/8/9");
    await page.waitFor(`!!${REMOTE}`, 15000, "peer shown in the browser");
    await post("/__test/peer/sit/8/8");
    await page.waitFor(SEATED(REMOTE, 8, 8), 10000, "peer drawn seated");

    // 1) The move tool: tap the sofa to carry it; it is drawn faded.
    check(await page.evaluate(click("#ed-launcher")), "opened the decorate panel");
    check(await page.evaluate(click("#ed-move")), "move tool");
    out.choose = await page.evaluate(`({ tool: ${SNAP}.tool, text: ${TOOL_TEXT} })`);
    check(out.choose.tool && out.choose.tool.type === "move" && out.choose.tool.objectId === undefined, "the move tool starts by choosing");
    await page.evaluate(tap(8, 8));
    await page.waitFor(`${SPRITE(sofa.id)}.opacity < 255`, 3000, "carried sofa faded"); // on the sprite's next update
    out.carry = await page.evaluate(`({ tool: ${SNAP}.tool, text: ${TOOL_TEXT}, opacity: ${SPRITE(sofa.id)}.opacity })`);
    check(out.carry.tool.objectId === sofa.id && out.carry.tool.itemId === "sofa", "tapping the sofa picks it up");
    check(out.carry.opacity < 255 && out.carry.text.includes("沙發"), `the carried sofa is faded and named (got ${JSON.stringify(out.carry)})`);

    if (process.env.SMOKE_SHOTS) {
      await page.evaluate("$gamePlayer.locate(11, 10); 0");
      await page.sleep(400);
      await page.screenshot(path.join(process.env.SMOKE_SHOTS, "move-carry.png"));
    }

    // 2) Refused before anything is sent: the stool's spot.
    await page.evaluate(tap(4, 5)); // the sofa would cover (3..6, 5)
    out.refusedHint = await page.evaluate(HINT);
    await page.sleep(800);
    check(out.refusedHint.includes("已經有東西"), `a taken spot is refused (got ${out.refusedHint})`);
    check((await byItem("sofa")).y === 8, "nothing sent for the taken spot");

    // 3) The new spot: stored, both players see it, the peer stands up.
    await page.evaluate(tap(9, 5)); // the sofa covers (8..11, 5)
    await until(async () => {
      const moved = await byItem("sofa");
      return moved.x === 8 && moved.y === 5;
    }, 10000, "sofa stored at its new spot");
    await page.waitFor(`${SNAP}.objects.some((o) => o.item_id === 'sofa' && o.x === 8 && o.y === 5)`, 5000, "the browser moved it");
    await page.waitFor(`${SPRITE(sofa.id)} && ${SPRITE(sofa.id)}.opacity === 255`, 3000, "drawn normally again");
    out.after = await page.evaluate(`({ tool: ${SNAP}.tool, opacity: ${SPRITE(sofa.id)}.opacity, seat: ExploreRooms.seatAt(9, 5), oldSeat: ExploreRooms.seatAt(8, 8) })`);
    check(out.after.tool.type === "move" && out.after.tool.objectId === undefined && out.after.opacity === 255, "back to choosing, drawn normally");
    check(out.after.seat && !out.after.oldSeat, "its seats moved with it");
    const peerMoved = await until(async () => (await peerEvents()).find(([name]) => name === "object_moved"), 10000, "the peer was told");
    out.peerMoved = peerMoved.value[1].object;
    check(out.peerMoved.id === sofa.id && out.peerMoved.x === 8 && out.peerMoved.y === 5, "the peer got the new spot");
    await until(async () => (await peerEvents()).some(([name, data]) => name === "user_stood" && data.user_id === PEER), 10000, "the peer stood up");
    check((await playerIn(PEER)).seat === null, "the server stood the peer up");
    await page.waitFor(STANDING(REMOTE), 10000, "the browser draws the peer standing");

    // 4) One cell to the right overlaps its own old cells: allowed.
    await page.evaluate(`${tap(9, 5)}; ${tap(10, 5)}`); // now (9..12, 5)
    await until(async () => (await byItem("sofa")).x === 9, 10000, "sofa shifted by one cell");

    // 5) Tapping its own spot puts it back without sending anything.
    await page.waitFor(`${SNAP}.objects.some((o) => o.item_id === 'sofa' && o.x === 9)`, 5000, "the browser shifted it");
    const movesBefore = (await peerEvents()).filter(([name]) => name === "object_moved").length;
    await page.evaluate(`${tap(10, 5)}; ${tap(10, 5)}`);
    await page.sleep(800);
    out.putBack = await page.evaluate(`${SNAP}.tool`);
    check(out.putBack.objectId === undefined, "tapping its own spot drops it");
    check((await peerEvents()).filter(([name]) => name === "object_moved").length === movesBefore, "nothing sent for putting it back");

    // 6) A painting moves along the wall, not onto the floor, and keeps its emoji.
    await page.evaluate(tap(3, 1));
    check((await page.evaluate(`${SNAP}.tool`)).objectId === painting.id, "picked up the painting");
    await page.evaluate(tap(5, 4));
    out.paintingFloor = await page.evaluate(HINT);
    check(out.paintingFloor.includes("牆面"), `the painting is refused on the floor (got ${out.paintingFloor})`);
    await page.evaluate(tap(6, 1));
    const movedPainting = await until(async () => {
      const found = (await objects()).find((o) => o.id === painting.id);
      return found && found.x === 6 && found;
    }, 10000, "painting moved");
    check(movedPainting.value.y === 1 && movedPainting.value.emoji && movedPainting.value.emoji.id === "6001", "the painting kept its emoji");

    // 7) A member moves their own furniture but not someone else's.
    await page.evaluate(click("#ed-member"));
    await until(async () => (await state()).member_decor[HOME], 10000, "member decorating opened");
    await post("/__test/set-admin/0");
    await launch();
    await page.evaluate(click("#ed-launcher"));
    await page.evaluate(click("#ed-tabs button:nth-child(2)"));
    check(await page.evaluate(click('#ed-grid [data-item="cactus"]')), "picked a cactus");
    await page.evaluate(tap(5, 9));
    const cactus = await until(async () => byItem("cactus"), 10000, "member's cactus stored");
    await page.evaluate(click("#ed-move"));
    await page.evaluate(tap(5, 9));
    await page.evaluate(tap(6, 9));
    await until(async () => (await byItem("cactus")).x === 6, 10000, "the member moved their own cactus");

    await page.evaluate(tap(9, 5)); // someone else's sofa
    out.memberSofa = await page.evaluate(`({ tool: ${SNAP}.tool, hint: ${HINT} })`);
    check(out.memberSofa.tool.objectId === undefined && out.memberSofa.hint.includes("自己放的"), `a member cannot pick up someone else's sofa (got ${JSON.stringify(out.memberSofa)})`);
    await page.evaluate(`DiscordExploreBridge.emit('object_move', { id: ${sofa.id}, x: 8, y: 7 }); 0`);
    await page.sleep(1000);
    const sofaNow = await byItem("sofa");
    check(sofaNow.x === 9 && sofaNow.y === 5, "the server refuses it too");
    out.cactus = cactus.value.id;
    await post("/__test/set-admin/1");
    return out;
  } finally {
    try {
      await post("/__test/peer/stop");
    } catch {
      // the backend may already be gone
    }
    stopBackend();
  }
};
