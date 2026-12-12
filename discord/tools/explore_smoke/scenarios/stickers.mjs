// Sticker posters (ExploreRooms.js): the server's own stickers put up on the wall, against the real
// backend handlers and routes (only the CDN fetch is faked: each sticker is a full-size 320x320 file
// that goes through the real shrinking), with a second player ("peer").
// The admin picks the poster in the decorate panel -> the picker lists only the stickers the game
// can draw, as shrunk images, from the same request as the emoji list -> the floor is refused ->
// putting one up draws the first frame of the animated sticker, bigger than an emoji painting, and
// the peer is told which sticker -> the server refuses stickers a poster may not use -> touching the
// poster hints its name -> a GIF sticker shows its first frame, and a sticker deleted in Discord
// leaves the poster with a question mark -> the poster moves along the wall with its sticker -> it
// is taken down again.
//   SMOKE_SHOTS=<folder>   also save a screenshot of the posters next to an emoji painting
import path from "node:path";
import {
  startBackend, stopBackend, state, post, until, gameUrl, check, apiCount,
  installFakeDiscordSdk, IN_WORLD, ACTIVITY_ORIGIN, GUILDS, ORIGIN,
} from "../harness.mjs";

const HOME = GUILDS.home;
const PEER = "5151";
const SNAP = "ExploreRooms.snapshot()";
const HINT = "((SceneManager._scene._hintBarSprite || {})._text || '')";
const LISTS = `GET /api/explore/space/${HOME}/emojis`;
const click = (selector) => `(() => { const el = document.querySelector('${selector}'); if (!el) return false; el.click(); return true; })()`;
const tap = (x, y) => `ExploreRooms.tapCell(${x}, ${y}); 0`;
const objects = async () => (await state()).objects[HOME];
const peerEvents = async () => (await fetch(`${ORIGIN}/__test/peer/events`)).json();
// The poster sprite at (x, y): the sticker image's state, the colour in the middle, and the colour at
// (9, 30), which is inside a poster's sticker but on the wooden border of an emoji painting's frame.
const POSTER = (x, y) => `(() => {
  const sprites = (SceneManager._scene._spriteset && SceneManager._scene._spriteset._exploreFurnitureSprites) || [];
  const sprite = sprites.find((s) => s._object && s._object.x === ${x} && s._object.y === ${y});
  if (!sprite || !sprite.bitmap) return null;
  const image = sprite._artImage;
  return {
    z: sprite.z,
    ready: !!(image && image.isReady()),
    error: !!(image && image.isError()),
    width: image && image.isReady() ? image.width : 0,
    centre: sprite.bitmap.getPixel(24, 23),
    edge: sprite.bitmap.getPixel(9, 30),
  };
})()`;
// Colours of the fake stickers (mock_backend.py); animated ones have a black second frame.
const BLUE = [0, 150, 230]; // smoke_dance (APNG)
const MAGENTA = [200, 0, 160]; // smoke_party (GIF)
const ORANGE = [255, 140, 0]; // smoke_cat (PNG)
const near = (hex, rgb, tolerance = 8) => {
  const parts = [1, 3, 5].map((i) => parseInt(String(hex).slice(i, i + 2), 16));
  return parts.every((value, i) => Math.abs(value - rgb[i]) <= tolerance);
};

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
    const openDecor = async () => {
      check(await page.evaluate(click("#ed-launcher")), "opened the decorate panel");
      check(await page.evaluate(click("#ed-tabs button:nth-child(2)")), "decor tab");
    };

    await launch();
    await post("/__test/peer/start/15/6");
    await until(async () => ((await state()).players[HOME] || {})[PEER], 10000, "the peer joined");

    // 1) The picker lists the stickers the game can draw (not Lottie, not unavailable), by name,
    //    as images the server shrank from 320 to 96 pixels.
    await openDecor();
    check(await page.evaluate(click('#ed-grid [data-item="sticker_poster"]')), "picked the poster");
    await page.waitFor(`${SNAP}.artPicker.count !== null && !${SNAP}.artPicker.loading`, 10000, "sticker list loaded");
    out.picker = await page.evaluate(`({
      snap: ${SNAP}.artPicker,
      tool: ${SNAP}.tool,
      ids: [...document.querySelectorAll('#ed-grid [data-sticker]')].map((b) => b.dataset.sticker),
      emojiButtons: document.querySelectorAll('#ed-grid [data-emoji]').length,
    })`);
    check(out.picker.snap.open && out.picker.snap.kind === "sticker" && out.picker.tool === null, "the picker opens before anything can be placed");
    check(out.picker.ids.join(",") === "7001,7002,7003" && out.picker.emojiButtons === 0, `only stickers the game can draw, by name (got ${out.picker.ids})`);
    await page.waitFor("[...document.querySelectorAll('#ed-grid [data-sticker] img')].every((img) => img.complete && img.naturalWidth === 96)", 10000, "shrunk sticker images shown");

    // The emoji painting's picker uses the same answer: no second request.
    check(await page.evaluate(click("#ed-art-back")), "back to the furniture");
    check(await page.evaluate(click('#ed-grid [data-item="emoji_frame"]')), "picked the emoji painting");
    await page.waitFor(`${SNAP}.artPicker.kind === 'emoji' && document.querySelectorAll('#ed-grid [data-emoji]').length === 3`, 5000, "emoji list shown");
    out.listRequests = apiCount(await state(), LISTS);
    check(out.listRequests === 1, `one request for both lists (got ${out.listRequests})`);
    check(await page.evaluate(click("#ed-art-back")), "back again");
    check(await page.evaluate(click('#ed-grid [data-item="sticker_poster"]')), "picked the poster again");

    check(await page.evaluate(click('#ed-grid [data-sticker="7002"]')), "picked smoke_dance");
    out.tool = await page.evaluate(`({ tool: ${SNAP}.tool, picker: ${SNAP}.artPicker.open, status: document.getElementById('ed-tool').textContent,
      thumb: (document.querySelector('#ed-grid [data-item="sticker_poster"] img') || {}).src || '' })`);
    check(out.tool.tool && out.tool.tool.art && out.tool.tool.art.id === "7002" && !out.tool.picker, "the poster tool carries the sticker");
    check(out.tool.thumb.endsWith(`/api/explore/icon/sticker/${HOME}/7002`), "the panel thumbnail shows the chosen sticker");
    check(out.tool.status.includes("smoke_dance"), `the panel says which sticker (got ${out.tool.status})`);

    // 2) The floor is refused before anything is sent.
    await page.evaluate(tap(3, 5));
    out.floorHint = await page.evaluate(HINT);
    check(out.floorHint.includes("牆面"), `tapping the floor explains why (got ${out.floorHint})`);
    await page.sleep(500);
    check((await objects()).length === 0, "nothing stored for the floor");

    // 3) Put up on the wall: stored with the sticker (no emoji), drawn under the characters with the
    //    animated sticker's first frame filling the poster, and the peer is told which sticker.
    await page.evaluate(tap(9, 1));
    const stored = await until(async () => {
      const list = await objects();
      return list.length === 1 && list[0];
    }, 10000, "poster stored");
    out.stored = stored.value;
    check(out.stored.item_id === "sticker_poster" && out.stored.x === 9 && out.stored.y === 1, "stored where tapped");
    check(JSON.stringify(out.stored.sticker) === JSON.stringify({ id: "7002", name: "smoke_dance" }) && !out.stored.emoji, "stored with its sticker");
    await page.waitFor(`(${POSTER(9, 1)}) && (${POSTER(9, 1)}).ready`, 10000, "poster drawn");
    out.drawn = await page.evaluate(POSTER(9, 1));
    check(out.drawn.z === 1 && out.drawn.width === 96, `drawn below the characters from the shrunk image (got ${JSON.stringify(out.drawn)})`);
    check(near(out.drawn.centre, BLUE), `the first frame of the animated sticker (got ${out.drawn.centre})`);
    check(near(out.drawn.edge, BLUE), `the sticker fills the poster, bigger than an emoji painting (got ${out.drawn.edge})`);
    const peerSaw = await until(async () => (await peerEvents()).find(([name, data]) => name === "object_placed" && data.object && data.object.sticker), 10000, "the peer was told");
    out.peer = peerSaw.value[1].object.sticker;
    check(out.peer.id === "7002" && out.peer.name === "smoke_dance", "the peer got the sticker with the poster");

    // 4) The server only takes stickers a poster may use (Lottie, unavailable, an emoji's id, unknown).
    const before = (await state()).sticker_fetches.length;
    for (const stickerId of ["7004", "7005", "6001", "123"]) {
      await page.evaluate(`DiscordExploreBridge.emit('object_place', { item_id: 'sticker_poster', x: 10, y: 1, sticker_id: '${stickerId}' }); 0`);
    }
    await page.waitFor(`${HINT}.includes('貼圖')`, 5000, "refusal hinted");
    await page.sleep(500);
    check((await objects()).length === 1, "the server refuses stickers a poster may not use");
    out.refusedIcons = await Promise.all(["7004", "7005"].map(async (id) => (await fetch(`${ORIGIN}/api/explore/icon/sticker/${HOME}/${id}`)).status));
    check(out.refusedIcons.every((status) => status === 404) && (await state()).sticker_fetches.length === before, "their images are not served either");

    // 5) Touching the poster hints which sticker it is.
    await page.evaluate("ExploreRooms.closePanel(); $gamePlayer.locate(9, 2); $gamePlayer.setDirection(8); $gamePlayer.triggerTouchActionD2(9, 1); 0");
    out.lookHint = await page.evaluate(HINT);
    check(out.lookHint.includes("smoke_dance"), `touching it names the sticker (got ${out.lookHint})`);

    // 6) Someone else's posters: a GIF sticker shows its first frame; a sticker deleted in Discord
    //    leaves the poster with a "?", and it still knows the name.
    await post("/__test/place-object/sticker_poster/10/1?sticker=7003");
    await post("/__test/place-object/sticker_poster/11/1?sticker=7001");
    await post("/__test/place-object/emoji_frame/7/1?emoji=6001"); // an emoji painting to compare with
    await post("/__test/sticker/delete/7001");
    await launch();
    const drawn = (x, y, key) => `((p) => !!p && p.${key})(${POSTER(x, y)})`;
    await page.waitFor(`${drawn(9, 1, "ready")} && ${drawn(10, 1, "ready")} && ${drawn(11, 1, "error")}`, 15000, "posters drawn after a relaunch");
    out.gif = await page.evaluate(POSTER(10, 1));
    check(near(out.gif.centre, MAGENTA), `the GIF sticker's first frame (got ${out.gif.centre})`);
    out.deleted = await page.evaluate(POSTER(11, 1));
    check(!near(out.deleted.centre, ORANGE, 40), `a deleted sticker is not drawn (got ${out.deleted.centre})`);
    await page.evaluate("$gamePlayer.locate(11, 2); $gamePlayer.setDirection(8); $gamePlayer.triggerTouchActionD2(11, 1); 0");
    out.deletedHint = await page.evaluate(HINT);
    check(out.deletedHint.includes("smoke_cat"), `the poster still knows the sticker's name (got ${out.deletedHint})`);
    await openDecor();
    await page.evaluate(click('#ed-grid [data-item="sticker_poster"]'));
    await page.waitFor(`${SNAP}.artPicker.kind === 'sticker' && ${SNAP}.artPicker.count === 2`, 10000, "the deleted sticker left the picker");
    check(await page.evaluate(click("#ed-art-back")), "closed the picker");

    // 7) Moved along the wall with the move tool: it keeps its sticker.
    check(await page.evaluate(click("#ed-move")), "move tool");
    await page.evaluate(tap(9, 1));
    await page.waitFor(`${SNAP}.tool && ${SNAP}.tool.objectId != null && ${SNAP}.tool.art && ${SNAP}.tool.art.id === '7002'`, 5000, "picked up the poster");
    await page.evaluate(tap(5, 1));
    const moved = await until(async () => (await objects()).find((o) => o.item_id === "sticker_poster" && o.x === 5 && o.y === 1), 10000, "poster moved");
    check(moved.value.sticker && moved.value.sticker.id === "7002", "the poster kept its sticker");
    await page.waitFor(`(${POSTER(5, 1)}) && (${POSTER(5, 1)}).ready`, 10000, "moved poster drawn");
    check(near((await page.evaluate(POSTER(5, 1))).centre, BLUE), "the moved poster still shows its sticker");
    await page.evaluate("ExploreRooms.closePanel(); 0");

    if (process.env.SMOKE_SHOTS) {
      await page.evaluate("$gamePlayer.locate(8, 4); 0");
      await page.sleep(800);
      await page.screenshot(path.join(process.env.SMOKE_SHOTS, "stickers.png"));
    }

    // 8) Taken down with the remove tool.
    await page.evaluate(click("#ed-launcher"));
    check(await page.evaluate(click("#ed-remove")), "remove tool");
    await page.evaluate(tap(5, 1));
    await until(async () => !(await objects()).some((o) => o.x === 5 && o.y === 1), 10000, "poster taken down");
    await page.waitFor(`!(${POSTER(5, 1)})`, 5000, "poster no longer drawn");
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
