// Emoji paintings (ExploreRooms.js): the server's own custom emojis hung on the wall, against the
// real backend handlers and routes (only the CDN fetch is faked), with a second player ("peer").
// The admin picks the painting in the decorate panel -> the emoji picker lists only the emojis
// everyone can use -> the floor and a decorated wall cell are refused -> hanging one on the wall
// draws that emoji in its frame and the peer is told which one -> the server refuses an emoji a
// painting may not use -> touching the painting hints its name -> an emoji deleted in Discord
// leaves the frame with a question mark -> a server icon that fails to load does not stop the game
// at the next scene change (the door plate and paintings load images outside ImageManager's
// cache) -> the painting is picked up again.
//   SMOKE_SHOTS=<folder>   also save a screenshot of the paintings
import path from "node:path";
import {
  startBackend, stopBackend, state, post, until, gameUrl, check,
  installFakeDiscordSdk, IN_WORLD, ACTIVITY_ORIGIN, GUILDS, ORIGIN,
} from "../harness.mjs";

const HOME = GUILDS.home;
const PEER = "5151";
const SNAP = "ExploreRooms.snapshot()";
const HINT = "((SceneManager._scene._hintBarSprite || {})._text || '')";
const click = (selector) => `(() => { const el = document.querySelector('${selector}'); if (!el) return false; el.click(); return true; })()`;
const tap = (x, y) => `ExploreRooms.tapCell(${x}, ${y}); 0`;
const objects = async () => (await state()).objects[HOME];
const peerEvents = async () => (await fetch(`${ORIGIN}/__test/peer/events`)).json();
const ERROR_SHOWN = "(() => { const el = document.getElementById('errorPrinter'); return !!el && el.textContent.trim().length > 0; })()";
// The painting sprite at (x, y): the emoji image's state and the colour in the middle of the frame.
const PAINTING = (x, y) => `(() => {
  const sprites = (SceneManager._scene._spriteset && SceneManager._scene._spriteset._exploreFurnitureSprites) || [];
  const sprite = sprites.find((s) => s._object && s._object.x === ${x} && s._object.y === ${y});
  if (!sprite || !sprite.bitmap) return null;
  const image = sprite._artImage;
  return {
    z: sprite.z,
    ready: !!(image && image.isReady()),
    error: !!(image && image.isError()),
    centre: sprite.bitmap.getPixel(24, 22),
  };
})()`;
const GREEN = "#28b43c"; // smoke_green in the mock backend
const GOLD = "#e6be1e"; // smoke_gold

export default async (page) => {
  const out = {};
  try {
    const boot = await startBackend();
    await installFakeDiscordSdk(page);
    const launch = async () => {
      await page.navigate(gameUrl(boot.build, `instance_id=smoke&frame_id=smoke&platform=desktop&guild_id=${HOME}`, ACTIVITY_ORIGIN));
      await page.waitFor(IN_WORLD, 90000, "left the wait room");
      await page.waitFor(`$gameMap.mapId() === 2 && ${SNAP}.catalogLoaded && ${SNAP}.guildId === '${HOME}'`, 20000, "space furniture loaded");
    };

    await launch();
    await post("/__test/peer/start/15/6");
    await until(async () => ((await state()).players[HOME] || {})[PEER], 10000, "the peer joined");

    // 1) Which cells are wall faces: the inner wall, also above the map's own cabinets (x 3-7 and
    //    15-19 of row 2), but not where the map draws something on the wall, the floor or the outer
    //    wall (outside the map below it).
    //    A wall face with more wall below it (a wall two tiles high, painted with the tile editor) is
    //    not one either: Map002 has none, so (9, 2) briefly becomes a wall top here.
    out.walls = await page.evaluate(`({
      inner: ExploreRooms.wallAt(9, 1), aboveCabinet: ExploreRooms.wallAt(5, 1), right: ExploreRooms.wallAt(15, 1),
      decorated: ExploreRooms.wallAt(13, 1), floor: ExploreRooms.wallAt(3, 5), outer: ExploreRooms.wallAt(3, 12),
      stacked: (() => {
        const index = 2 * $dataMap.width + 9; // layer 0, (9, 2)
        const keep = $dataMap.data[index];
        $dataMap.data[index] = $gameMap.tileId(9, 0, 0);
        try { return ExploreRooms.wallAt(9, 1); } finally { $dataMap.data[index] = keep; }
      })(),
    })`);
    check(out.walls.inner && out.walls.aboveCabinet && out.walls.right && !out.walls.decorated && !out.walls.floor && !out.walls.outer && !out.walls.stacked,
      `wall faces (got ${JSON.stringify(out.walls)})`);
    check(await page.evaluate("ExploreRooms.wallAt(9, 1)"), "the map is back as it was");

    // 2) The picker lists the emojis everyone can use, sorted by name.
    check(await page.evaluate(click("#ed-launcher")), "opened the decorate panel");
    check(await page.evaluate(click("#ed-tabs button:nth-child(2)")), "decor tab");
    check(await page.evaluate(click('#ed-grid [data-item="emoji_frame"]')), "picked the painting");
    await page.waitFor(`${SNAP}.artPicker.count !== null && !${SNAP}.artPicker.loading`, 10000, "emoji list loaded");
    out.picker = await page.evaluate(`({
      snap: ${SNAP}.artPicker,
      tool: ${SNAP}.tool,
      ids: [...document.querySelectorAll('#ed-grid [data-emoji]')].map((b) => b.dataset.emoji),
    })`);
    check(out.picker.snap.open && out.picker.snap.kind === "emoji" && out.picker.tool === null, "the picker opens before anything can be placed");
    check(out.picker.ids.join(",") === "6003,6002,6001", `only usable emojis, by name (got ${out.picker.ids})`);
    await page.waitFor("[...document.querySelectorAll('#ed-grid [data-emoji] img')].every((img) => img.complete && img.naturalWidth === 64)", 10000, "emoji images shown");

    check(await page.evaluate(click('#ed-grid [data-emoji="6002"]')), "picked smoke_green");
    out.tool = await page.evaluate(`({ tool: ${SNAP}.tool, picker: ${SNAP}.artPicker.open,
      thumb: (document.querySelector('#ed-grid [data-item="emoji_frame"] img') || {}).src || '' })`);
    check(out.tool.tool && out.tool.tool.art && out.tool.tool.art.id === "6002" && !out.tool.picker, "the painting tool carries the emoji");
    check(out.tool.thumb.endsWith("/api/explore/icon/emoji/" + HOME + "/6002"), "the panel thumbnail shows the chosen emoji");

    // 3) Refused before anything is sent: the floor and the decorated part of the wall.
    await page.evaluate(tap(3, 5));
    out.floorHint = await page.evaluate(HINT);
    await page.evaluate(tap(13, 1));
    await page.sleep(800);
    check(out.floorHint.includes("牆面"), `tapping the floor explains why (got ${out.floorHint})`);
    check((await objects()).length === 0, "nothing stored for the floor or a decorated wall");

    // 4) Hung on the wall: stored with the emoji, drawn in its frame under the characters,
    //    and the peer is told which emoji.
    await page.evaluate(tap(9, 1));
    const stored = await until(async () => {
      const list = await objects();
      return list.length === 1 && list[0];
    }, 10000, "painting stored");
    out.stored = stored.value;
    check(out.stored.item_id === "emoji_frame" && out.stored.x === 9 && out.stored.y === 1, "stored where tapped");
    check(JSON.stringify(out.stored.emoji) === JSON.stringify({ id: "6002", name: "smoke_green" }), "stored with its emoji");
    await page.waitFor(`(${PAINTING(9, 1)}) && (${PAINTING(9, 1)}).ready`, 10000, "painting drawn");
    out.drawn = await page.evaluate(PAINTING(9, 1));
    check(out.drawn.z === 1 && out.drawn.centre === GREEN, `the emoji is in the frame, below the characters (got ${JSON.stringify(out.drawn)})`);
    const peerSaw = await until(async () => (await peerEvents()).find(([name, data]) => name === "object_placed" && data.object && data.object.emoji), 10000, "the peer was told");
    out.peer = peerSaw.value[1].object.emoji;
    check(out.peer.id === "6002" && out.peer.name === "smoke_green", "the peer got the emoji with the painting");

    // 5) The server only takes emojis everyone can use (integration-managed, role-limited, unknown).
    const before = (await state()).emoji_fetches.length;
    for (const emojiId of ["6004", "6005", "123"]) {
      await page.evaluate(`DiscordExploreBridge.emit('object_place', { item_id: 'emoji_frame', x: 10, y: 1, emoji_id: '${emojiId}' }); 0`);
    }
    await page.waitFor(`${HINT}.includes('表情符號')`, 5000, "refusal hinted");
    await page.sleep(500);
    check((await objects()).length === 1, "the server refuses emojis a painting may not use");
    out.refusedIcon = await (await fetch(`${ORIGIN}/api/explore/icon/emoji/${HOME}/6004`)).status;
    check(out.refusedIcon === 404 && (await state()).emoji_fetches.length === before, "their images are not served either");

    // 6) Touching the painting hints which emoji it is.
    await page.evaluate("ExploreRooms.closePanel(); $gamePlayer.locate(9, 2); $gamePlayer.setDirection(8); $gamePlayer.triggerTouchActionD2(9, 1); 0");
    out.lookHint = await page.evaluate(HINT);
    check(out.lookHint.includes(":smoke_green:"), `touching it names the emoji (got ${out.lookHint})`);

    // 7) Someone else's painting whose emoji was deleted in Discord: the frame stays, with a "?".
    await post(`/__test/place-object/emoji_frame/10/1?emoji=6003`);
    await post("/__test/emoji/delete/6003");
    await launch();
    await page.waitFor(`(${PAINTING(10, 1)}) && (${PAINTING(10, 1)}).error && (${PAINTING(9, 1)}) && (${PAINTING(9, 1)}).ready`, 15000, "both paintings drawn after a relaunch");
    out.deleted = await page.evaluate(PAINTING(10, 1));
    check(out.deleted.centre !== GOLD, "a deleted emoji is not drawn");
    await page.evaluate("$gamePlayer.locate(10, 2); $gamePlayer.setDirection(8); $gamePlayer.triggerTouchActionD2(10, 1); 0");
    out.deletedHint = await page.evaluate(HINT);
    check(out.deletedHint.includes(":smoke_gold:"), "the painting still knows the emoji's name");
    await page.evaluate(click("#ed-launcher"));
    await page.evaluate(click("#ed-tabs button:nth-child(2)"));
    await page.evaluate(click('#ed-grid [data-item="emoji_frame"]'));
    await page.waitFor(`${SNAP}.artPicker.count === 2`, 10000, "the deleted emoji left the picker");
    await page.evaluate("ExploreRooms.closePanel(); 0");

    if (process.env.SMOKE_SHOTS) {
      await page.evaluate("$gamePlayer.locate(9, 4); 0");
      await page.sleep(500);
      await page.screenshot(path.join(process.env.SMOKE_SHOTS, "paintings.png"));
    }

    // 8) The next scene change still works: a failed emoji (above) and a failed server icon on the
    //    door plate must not count as "Failed to load" for the whole game.
    await post("/__test/icon-broken/1");
    await launch();
    await page.waitFor(`(${PAINTING(10, 1)}) && (${PAINTING(10, 1)}).error`, 15000, "painting with the deleted emoji drawn");
    await page.waitFor("(() => { const p = SceneManager._scene._spriteset._exploreDoorPlate; return !!(p && p._icon && p._icon.isError()); })()", 15000, "the door plate's icon failed");
    await page.evaluate("SceneManager.push(Scene_Menu); 0");
    await page.waitFor(`(SceneManager._scene instanceof Scene_Menu && SceneManager._scene.isStarted()) || ${ERROR_SHOWN}`, 15000, "menu opened or failed");
    out.menu = await page.evaluate(`({ menu: SceneManager._scene instanceof Scene_Menu, error: ${ERROR_SHOWN} })`);
    check(out.menu.menu && !out.menu.error, `the menu opens with failed images around (got ${JSON.stringify(out.menu)})`);
    await page.evaluate("SceneManager.pop(); 0");
    await page.waitFor(`SceneManager._scene instanceof Scene_Map && SceneManager._scene.isStarted()`, 15000, "back on the map");
    check(!(await page.evaluate(ERROR_SHOWN)), "no load error after returning to the map");
    await post("/__test/icon-broken/0");

    // 9) Picked up with the remove tool.
    await page.evaluate(click("#ed-launcher"));
    check(await page.evaluate(click("#ed-remove")), "remove tool");
    await page.evaluate(tap(9, 1));
    await until(async () => !(await objects()).some((o) => o.x === 9 && o.y === 1), 10000, "painting picked up");
    await page.waitFor(`!(${PAINTING(9, 1)})`, 5000, "painting no longer drawn");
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
