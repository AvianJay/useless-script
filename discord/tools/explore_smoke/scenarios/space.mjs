// Server spaces against the real backend handlers and the fake guilds in mock_backend.py:
// launch into a server -> join its room -> admin edits a tile -> the tile survives a relaunch ->
// a public server can be visited but not edited -> a private server sends the player to the lobby.
import {
  startBackend, stopBackend, state, until, gameUrl, check,
  installFakeDiscordSdk, IN_WORLD, ACTIVITY_ORIGIN, GUILDS,
} from "../harness.mjs";

const MAP_LOBBY = 1;
const MAP_SPACE = 2;
const TILE = { x: 5, y: 5 };
const session = (st, guild) => st.sessions.find((s) => s.user_id === "4242" && s.guild_id === guild);
const request = (route) => `DiscordExploreBridge.request('${route}').then(d => ({ ok: true, data: d }), e => ({ ok: false, status: e.status }))`;
const EDITOR_SHOWN = "(() => { const el = document.getElementById('explore-editor-shell'); return !!el && getComputedStyle(el).display !== 'none'; })()";
const landed = "({ map: $gameMap.mapId(), pos: [$gamePlayer.x, $gamePlayer.y] })";
// Click the second cell of the palette's first tab, the way a pointer would.
const PICK_TILE = `(() => {
  const canvas = document.getElementById('ee-palette');
  const rect = canvas.getBoundingClientRect();
  canvas.dispatchEvent(new MouseEvent('click', { clientX: rect.left + 34 + 5, clientY: rect.top + 5, bubbles: true }));
  return Number(document.getElementById('ee-tile').textContent);
})()`;

export default async (page) => {
  const out = {};
  try {
    const boot = await startBackend();
    await installFakeDiscordSdk(page);
    const launch = async (guild) => {
      await page.navigate(gameUrl(boot.build, `instance_id=smoke&frame_id=smoke&platform=desktop&guild_id=${guild}`, ACTIVITY_ORIGIN));
      await page.waitFor(IN_WORLD, 90000, "left the wait room");
    };

    // 1) Launched from a server the player belongs to: lands in that server's space and joins its room.
    await launch(GUILDS.home);
    out.home = { landed: await page.evaluate(landed) };
    check(out.home.landed.map === MAP_SPACE, "launching from a server opens its space");
    await until(async () => session(await state(), GUILDS.home), 20000, "joined the server's room");
    out.home.server = (await page.evaluate(request(`/api/explore/server/${GUILDS.home}`))).data;
    check(out.home.server.name === "Smoke Home" && out.home.server.is_member && out.home.server.can_edit, "server info for a member with Manage Server");

    // 2) The editor entry is offered to an admin; a placed tile is stored by the backend.
    await page.waitFor(EDITOR_SHOWN, 10000, "editor entry shown to an admin");
    await page.evaluate("document.getElementById('ee-launcher').click(); 0");
    await page.waitFor("document.getElementById('ee-palette').width > 0", 10000, "palette drawn");
    out.home.pickedTile = await page.evaluate(PICK_TILE);
    check(out.home.pickedTile > 0, "a tile can be picked from the palette");
    await page.evaluate(`SceneManager._scene.placeTile(${TILE.x}, ${TILE.y}); 0`);
    const stored = await until(async () => (await state()).tiles[GUILDS.home].find((t) => t.x === TILE.x && t.y === TILE.y), 10000, "tile stored");
    out.home.storedTile = stored.value;
    check(Number(stored.value.tile_id) === out.home.pickedTile, "the backend stored the placed tile");

    // 3) Relaunch: the stored tile is applied to the map again.
    await launch(GUILDS.home);
    await page.waitFor(`$gameMap.tileId(${TILE.x}, ${TILE.y}, ${stored.value.z}) === ${out.home.pickedTile}`, 15000, "stored tile applied after a relaunch");
    out.home.tileAfterRelaunch = out.home.pickedTile;

    // 4) A public server the player has not joined: may visit, may not edit.
    await launch(GUILDS.public);
    out.public = { landed: await page.evaluate(landed) };
    await until(async () => session(await state(), GUILDS.public), 20000, "joined the public server's room");
    out.public.server = (await page.evaluate(request(`/api/explore/server/${GUILDS.public}`))).data;
    check(out.public.landed.map === MAP_SPACE && !out.public.server.is_member && !out.public.server.can_edit, "a visitor can enter a public space");
    check(!(await page.evaluate(EDITOR_SHOWN)), "no editor entry for a visitor");
    const errorsBefore = page.errors.length;
    await page.evaluate(`SceneManager._scene.placeTile(${TILE.x}, ${TILE.y}); 0`);
    await page.sleep(1500);
    out.public.tilesStored = (await state()).tiles[GUILDS.public].length;
    out.public.refusals = page.errors.splice(errorsBefore).length; // the "Edit permission denied" socket error
    check(out.public.tilesStored === 0 && out.public.refusals === 1, "the backend refuses a visitor's edit");

    // 5) A private server the player has not joined: sent back to the lobby instead of an empty map.
    const beforePrivate = page.errors.length;
    await page.navigate(gameUrl(boot.build, `instance_id=smoke&frame_id=smoke&platform=desktop&guild_id=${GUILDS.private}`, ACTIVITY_ORIGIN));
    await page.waitFor(`${IN_WORLD} && $gameMap.mapId() === ${MAP_LOBBY}`, 90000, "sent to the lobby");
    await until(async () => session(await state(), "world"), 20000, "joined the lobby instead");
    out.private = {
      landed: await page.evaluate(landed),
      space: await page.evaluate(request(`/api/explore/space/${GUILDS.private}`)),
      inPrivateRoom: !!session(await state(), GUILDS.private),
    };
    // Expected noise: the refused join and the 403/404 fetches for the space the player may not see.
    out.private.refusalErrors = page.errors.splice(beforePrivate).length;
    check(!out.private.inPrivateRoom && out.private.space.status === 403, "a private space stays closed to non-members");
    return out;
  } finally {
    stopBackend();
  }
};
