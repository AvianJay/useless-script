// Furniture in a server space (ExploreRooms.js) against the real backend handlers:
// an admin places and picks up furniture -> it blocks the player -> it survives a relaunch ->
// the admin opens decorating to members -> a member places and picks up their own item but not
// someone else's -> a visitor of a public server cannot decorate.
//   SMOKE_SHOTS=<folder>   also save a screenshot of the furnished room
import path from "node:path";
import {
  startBackend, stopBackend, state, post, until, gameUrl, check,
  installFakeDiscordSdk, IN_WORLD, ACTIVITY_ORIGIN, GUILDS,
} from "../harness.mjs";

const MAP_SPACE = 2;
const SNAP = "ExploreRooms.snapshot()";
const SPRITES = "((SceneManager._scene._spriteset && SceneManager._scene._spriteset._exploreFurnitureSprites) || []).length";
const SHOWN = (id) => `(() => { const el = document.getElementById('${id}'); return !!el && getComputedStyle(el).display !== 'none'; })()`;
const click = (selector) => `(() => { const el = document.querySelector('${selector}'); if (!el) return false; el.click(); return true; })()`;
const pick = (item) => click(`#ed-grid [data-item="${item}"]`);
const tap = (x, y) => `ExploreRooms.tapCell(${x}, ${y}); 0`;
const session = (st, guild) => st.sessions.find((s) => s.user_id === "4242" && s.guild_id === guild);
const objectsIn = async (guild) => (await state()).objects[guild];
// Sorted: the server handles socket events concurrently, so taps sent back to back may be stored
// (and numbered) in a different order than they were sent.
const summary = (objects) => objects.map((o) => `${o.item_id}@${o.x},${o.y}`).sort().join(" ");

export default async (page) => {
  const out = {};
  try {
    const boot = await startBackend();
    await installFakeDiscordSdk(page);
    const launch = async (guild) => {
      await page.navigate(gameUrl(boot.build, `instance_id=smoke&frame_id=smoke&platform=desktop&guild_id=${guild}`, ACTIVITY_ORIGIN));
      await page.waitFor(IN_WORLD, 90000, "left the wait room");
      await until(async () => session(await state(), guild), 20000, "joined the room");
      await page.waitFor(`$gameMap.mapId() === ${MAP_SPACE} && ${SNAP}.catalogLoaded && ${SNAP}.guildId === '${guild}'`, 15000, "space furniture loaded");
    };

    // 1) An admin (Manage Server) decorates.
    await launch(GUILDS.home);
    out.admin = { decor: await page.evaluate(`${SNAP}.decor`) };
    check(out.admin.decor.can_manage && out.admin.decor.can_decorate && !out.admin.decor.member_decor,
      "an admin may decorate; members may not by default");
    await page.waitFor(SHOWN("explore-decor-shell"), 10000, "decorate entry shown to an admin");
    check(await page.evaluate(click("#ed-launcher")), "opened the decorate panel");
    out.admin.listed = await page.evaluate("document.querySelectorAll('#ed-grid button').length");
    check(out.admin.listed > 0, "furniture listed in the panel");

    const placements = [["table_round", 3, 7], ["sofa", 8, 8], ["bookshelf", 13, 4], ["piano", 17, 5], ["bed_single", 20, 6]];
    for (const [item, x, y] of placements) {
      check(await page.evaluate(pick(item)), `picked ${item}`);
      await page.evaluate(tap(x, y));
    }
    const placed = await until(async () => {
      const objects = await objectsIn(GUILDS.home);
      return objects.length === placements.length && objects;
    }, 10000, "furniture stored");
    out.admin.stored = summary(placed.value);
    // The tap is the middle of the footprint's bottom row: the 4-wide sofa starts one cell left,
    // the 2-tall bed starts one row up.
    check(out.admin.stored === "bed_single@20,5 bookshelf@13,4 piano@16,5 sofa@7,8 table_round@3,7", `stored where tapped (got ${out.admin.stored})`);
    await page.waitFor(`${SPRITES} === ${placements.length}`, 5000, "furniture drawn");

    out.admin.collision = await page.evaluate("(() => { $gamePlayer.locate(3, 8); return { up: $gamePlayer.canPass(3, 8, 8), right: $gamePlayer.canPass(3, 8, 6) }; })()");
    check(!out.admin.collision.up && out.admin.collision.right, "furniture blocks the player");

    // Refused before anything is sent: the spawn point, an occupied cell, the player's own cell.
    await page.evaluate(pick("stool"));
    await page.evaluate(`${tap(11, 11)}; ${tap(3, 7)}; ${tap(3, 8)}`);
    await page.sleep(1000);
    check((await objectsIn(GUILDS.home)).length === placements.length, "spawn point, occupied cell and the player's cell are refused");

    if (process.env.SMOKE_SHOTS) {
      await page.evaluate("$gamePlayer.locate(11, 9); 0");
      await page.sleep(500);
      await page.screenshot(path.join(process.env.SMOKE_SHOTS, "rooms-admin.png"));
    }

    // Pick up the sofa by tapping its backrest (above the footprint).
    check(await page.evaluate(click("#ed-remove")), "remove tool");
    await page.evaluate(tap(9, 7));
    await until(async () => !(await objectsIn(GUILDS.home)).some((o) => o.item_id === "sofa"), 10000, "sofa picked up");
    await page.waitFor(`${SPRITES} === ${placements.length - 1}`, 5000, "sofa no longer drawn");

    // Open decorating to members from the panel.
    check(await page.evaluate("getComputedStyle(document.getElementById('ed-member-row')).display !== 'none'"), "admins see the member setting");
    await page.evaluate(click("#ed-member"));
    await until(async () => (await state()).member_decor[GUILDS.home], 10000, "member decorating saved");
    await page.waitFor(`${SNAP}.decor.member_decor === true`, 5000, "setting broadcast back to the room");

    // 2) A relaunch draws the stored furniture again.
    await launch(GUILDS.home);
    await page.waitFor(`${SPRITES} === ${placements.length - 1}`, 10000, "stored furniture drawn after a relaunch");
    out.relaunch = { objects: summary(await objectsIn(GUILDS.home)) };

    // 3) A member without Manage Server, after the admin opened decorating.
    await post("/__test/set-admin/0");
    await post("/__test/place-object/potted_plant/15/7"); // someone else's plant
    await launch(GUILDS.home);
    out.member = { decor: await page.evaluate(`${SNAP}.decor`) };
    check(!out.member.decor.can_manage && out.member.decor.can_decorate, "a member may decorate once an admin allows it");
    await page.waitFor(SHOWN("explore-decor-shell"), 10000, "decorate entry shown to a member");
    await page.evaluate(click("#ed-launcher"));
    check(await page.evaluate("getComputedStyle(document.getElementById('ed-member-row')).display === 'none'"), "members do not see the setting");
    out.member.count = await page.evaluate("document.getElementById('ed-count').textContent");
    await page.evaluate(click("#ed-tabs button:nth-child(2)"));
    check(await page.evaluate(pick("cactus")), "picked a decor item");
    await page.evaluate(tap(5, 9));
    await until(async () => (await objectsIn(GUILDS.home)).some((o) => o.item_id === "cactus" && o.placed_by === "4242"), 10000, "member's cactus stored");

    const plant = (await objectsIn(GUILDS.home)).find((o) => o.item_id === "potted_plant");
    await page.evaluate(click("#ed-remove"));
    await page.evaluate(tap(15, 7)); // refused by the client
    await page.evaluate(`DiscordExploreBridge.emit('object_remove', { id: ${plant.id} }); 0`); // and by the server
    await page.sleep(1000);
    check((await objectsIn(GUILDS.home)).some((o) => o.id === plant.id), "a member cannot pick up someone else's furniture");
    await page.evaluate(tap(5, 9));
    await until(async () => !(await objectsIn(GUILDS.home)).some((o) => o.item_id === "cactus"), 10000, "member picked up their own cactus");
    await post("/__test/set-admin/1");

    // 4) A visitor of a public server.
    await launch(GUILDS.public);
    out.visitor = { decor: await page.evaluate(`${SNAP}.decor`) };
    check(!out.visitor.decor.can_decorate && !out.visitor.decor.is_member, "visitors may not decorate");
    check(!(await page.evaluate(SHOWN("explore-decor-shell"))), "no decorate entry for a visitor");
    await page.evaluate("DiscordExploreBridge.emit('object_place', { item_id: 'stool', x: 3, y: 7 }); 0");
    await page.sleep(1000);
    check((await objectsIn(GUILDS.public)).length === 0, "the backend refuses a visitor's furniture");
    return out;
  } finally {
    stopBackend();
  }
};
