// Souvenirs (ExploreRooms.js + Explore.py): personal decorations earned by doing things, not bought.
// In the home space as an admin, the Souvenirs tab lists all three, locked, each saying how to get it ->
// the mascot grows a level while the player is there: the cherry pie pops up at the top -> it is placed
// in the room, once per person (the tile turns into "placed", a second try is refused by the server) ->
// facing it says what it is -> petting mascots in three spaces gives the hoodie bear -> visiting the
// public server as a guest gives the signpost; there (no decorating rights) the growth card shows the
// collection, 3 of 3 -> back home after a relaunch, the pie is still there and all three are known.
//   SMOKE_SHOTS=<folder>   also save screenshots of the toast, the tab and the growth card
import path from "node:path";
import {
  startBackend, stopBackend, state, post, until, sleep, gameUrl, check, pressOk,
  installFakeDiscordSdk, IN_WORLD, ACTIVITY_ORIGIN, GUILDS,
} from "../harness.mjs";

const HOME = GUILDS.home;
const PUBLIC = GUILDS.public;
const PRIVATE = GUILDS.private;
const ME = "4242";
const PIE = "souvenir_cherry_pie";
const BEAR = "souvenir_hoodie_bear";
const SIGNPOST = "souvenir_signpost";
const SNAP = "ExploreRooms.snapshot()";
const HINT = "((SceneManager._scene._hintBarSprite || {})._text || '')";
const click = (selector) => `(() => { const el = document.querySelector('${selector}'); if (!el) return false; el.click(); return true; })()`;
const tiles = (grid) => `[...document.querySelectorAll('#${grid} [data-souvenir]')].map((el) => [el.dataset.item, el.dataset.souvenir])`;
const TOAST = `(() => {
  const el = document.getElementById('explore-souvenir-toast');
  return el ? { item: el.dataset.item, text: el.textContent, opacity: el.style.opacity } : null;
})()`;
const session = (st, guild) => st.sessions.find((s) => s.user_id === ME && s.guild_id === guild);
const souvenirMetrics = async () => Object.fromEntries(
  (await state()).metrics.filter((row) => row[0] === "souvenir").map((row) => [`${row[1]}:${row[2]}`, row[3]]),
);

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

export default async (page) => {
  const out = {};
  const shot = async (name) => {
    if (process.env.SMOKE_SHOTS) await page.screenshot(path.join(process.env.SMOKE_SHOTS, name));
  };
  try {
    const boot = await startBackend();
    await installFakeDiscordSdk(page);
    const launch = async (guild) => {
      await page.navigate(gameUrl(boot.build, `instance_id=smoke&frame_id=smoke&platform=desktop&guild_id=${guild}`, ACTIVITY_ORIGIN));
      await page.waitFor(IN_WORLD, 90000, "left the wait room");
      await until(async () => session(await state(), guild), 20000, "joined the room");
      await page.waitFor(`$gameMap.mapId() === 2 && ${SNAP}.catalogLoaded && ${SNAP}.guildId === '${guild}' && ${SNAP}.decor`, 15000, "space loaded");
    };

    // 1) Nothing yet: the Souvenirs tab lists all three, locked, and says how to get them.
    await launch(HOME);
    check((await state()).souvenirs.length === 0 && (await page.evaluate(`${SNAP}.souvenirs.length`)) === 0, "no souvenirs at first");
    check(await page.evaluate(click("#ed-launcher")), "opened the decorate panel");
    check(await page.evaluate(click("#ed-tabs button:nth-child(3)")), "the third tab");
    out.locked = await waitValue(page, `(() => { const t = ${tiles("ed-grid")}; return t.length ? t : null; })()`, 5000, "souvenir tiles");
    // The three from everyday things come first; seasonal ones (if any) follow, all locked too.
    check(
      JSON.stringify(out.locked.slice(0, 3)) === JSON.stringify([[SIGNPOST, "locked"], [BEAR, "locked"], [PIE, "locked"]])
        && out.locked.every(([, s]) => s === "locked"),
      `all locked (got ${JSON.stringify(out.locked)})`,
    );
    check(await page.evaluate("!!document.getElementById('ed-souvenir-note')"), "the tab explains souvenirs are personal");
    await page.evaluate(click(`#ed-grid [data-item="${PIE}"]`));
    out.lockedHint = await waitValue(page, `${HINT}.includes('還沒拿到') ? ${HINT} : null`, 3000, "the locked tile explains itself");
    check(out.lockedHint.includes("慶祝櫻桃派") && out.lockedHint.includes("吉祥物長大的時候剛好在場"), `name and how (got ${out.lockedHint})`);
    check(!(await page.evaluate(`${SNAP}.tool`)), "a locked souvenir is not picked up");

    // 2) The mascot grows a level while the player is in the room: the cherry pie.
    await post("/__test/growth/29");
    await post("/__test/growth/tick");
    await page.waitFor(`${SNAP}.souvenirs.includes('${PIE}')`, 10000, "the pie arrived");
    out.pieToast = await waitValue(page, `(() => { const t = ${TOAST}; return t && t.item === '${PIE}' && t.opacity === '1' ? t : null; })()`, 3000, "the toast");
    check(out.pieToast.text.includes("拿到紀念品「慶祝櫻桃派」"), `the toast names it (got ${out.pieToast.text})`);
    check(JSON.stringify((await state()).souvenirs) === JSON.stringify([PIE]), "stored for the player");
    await shot("souvenir-toast.png");
    await page.waitFor(`${tiles("ed-grid")}.some(([id, s]) => id === '${PIE}' && s === 'owned')`, 3000, "the tile is unlocked");

    // 3) Placed once per person: afterwards the tile says "placed" and the server refuses a second one.
    check(await page.evaluate(click(`#ed-grid [data-item="${PIE}"]`)), "picked the pie");
    check(await page.evaluate(`${SNAP}.tool && ${SNAP}.tool.itemId === '${PIE}'`), "holding the pie");
    await page.evaluate("ExploreRooms.tapCell(5, 8); 0");
    await until(async () => (await state()).objects[HOME].some((o) => o.item_id === PIE && o.x === 5 && o.y === 8), 10000, "the pie is in the room");
    await page.waitFor(`!${SNAP}.tool && ${tiles("ed-grid")}.some(([id, s]) => id === '${PIE}' && s === 'placed')`, 5000, "put down; the tile says placed");
    await shot("souvenir-tab.png");
    await page.evaluate(`DiscordExploreBridge.emit('object_place', { item_id: '${PIE}', x: 8, y: 8 }); 0`);
    out.secondHint = await waitValue(page, `${HINT}.includes('已經擺在這裡') ? ${HINT} : null`, 5000, "the server refused a second pie");
    check((await state()).objects[HOME].filter((o) => o.item_id === PIE).length === 1, "still one pie");

    // 4) Facing it says what it is and how it was earned.
    await page.evaluate("ExploreRooms.closePanel(); $gamePlayer.locate(5, 9); $gamePlayer.setDirection(8); 0");
    await sleep(300);
    await pressOk(page);
    out.lookHint = await waitValue(page, `${HINT}.includes('你的紀念品') ? ${HINT} : null`, 3000, "looked at the pie");
    check(out.lookHint.includes("慶祝櫻桃派"), `names the pie (got ${out.lookHint})`);

    // 5) Petting mascots in three different spaces: the hoodie bear.
    await post(`/__test/pet-elsewhere/${PUBLIC}`);
    await post(`/__test/pet-elsewhere/${PRIVATE}`);
    await page.evaluate("DiscordExploreBridge.emit('mascot_pet', {}); 0");
    await page.waitFor(`${SNAP}.souvenirs.includes('${BEAR}')`, 10000, "the bear arrived");
    // The pie's toast may still be up: the bear waits its turn.
    await page.waitFor(`${SNAP}.souvenirToast === '${BEAR}'`, 15000, "the bear's toast");

    // 6) Visiting the public server as a guest: the signpost. No decorating there, so the growth card
    //    shows the collection.
    await launch(PUBLIC);
    await page.waitFor(`${SNAP}.souvenirs.includes('${SIGNPOST}')`, 10000, "the signpost arrived");
    check(!(await page.evaluate(`${SNAP}.decor.can_decorate`)), "a guest cannot decorate");
    check(await page.evaluate(click("#eg-launcher")), "opened the growth card");
    out.shelfTitle = await waitValue(page, "(document.getElementById('eg-souvenir-title') || {}).textContent", 3000, "the collection title");
    check(out.shelfTitle.includes(`3 / ${out.locked.length}`), `three of all (got ${out.shelfTitle})`);
    out.shelf = await page.evaluate(tiles("eg-souvenirs"));
    const owned = out.shelf.filter(([, s]) => s === "owned").map(([id]) => id);
    check(out.shelf.length === out.locked.length && JSON.stringify(owned) === JSON.stringify([SIGNPOST, BEAR, PIE]), `the three owned (got ${JSON.stringify(out.shelf)})`);
    await page.evaluate(click(`#eg-souvenirs [data-item="${SIGNPOST}"]`));
    out.shelfHint = await waitValue(page, `${HINT}.includes('旅人路標') ? ${HINT} : null`, 3000, "the shelf explains");
    check(!(await page.evaluate(`${SNAP}.tool`)), "nothing to place as a guest");
    await shot("souvenir-shelf.png");

    // 7) Back home after a relaunch: the pie is still in the room and all three are known.
    await launch(HOME);
    out.home = await page.evaluate(`({ souvenirs: ${SNAP}.souvenirs, pies: ${SNAP}.objects.filter((o) => o.item_id === '${PIE}').length })`);
    check(out.home.pies === 1 && [SIGNPOST, BEAR, PIE].every((id) => out.home.souvenirs.includes(id)), `kept (got ${JSON.stringify(out.home)})`);

    // 8) Two souvenirs at once (fresh page, no toast up): one card at a time, in order.
    await page.evaluate(`ExploreRooms.onSouvenir({ item_id: '${PIE}' }); ExploreRooms.onSouvenir({ item_id: '${BEAR}' }); 0`);
    await page.waitFor(`${SNAP}.souvenirToast === '${PIE}'`, 3000, "the first card");
    await sleep(1500);
    check(await page.evaluate(`${SNAP}.souvenirToast === '${PIE}'`), "the second card waits");
    await page.waitFor(`${SNAP}.souvenirToast === '${BEAR}'`, 10000, "then the second card");
    out.metrics = await souvenirMetrics();
    check(
      out.metrics[`${PIE}:got`] === 1 && out.metrics[`${BEAR}:got`] === 1 && out.metrics[`${SIGNPOST}:got`] === 1
        && out.metrics[`${PIE}:placed`] === 1,
      `anonymous counts (got ${JSON.stringify(out.metrics)})`,
    );
    return out;
  } finally {
    stopBackend();
  }
};
