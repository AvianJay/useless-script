// Growing together (ExploreRooms.js + Explore.py): the time everyone spends in a server space adds up
// and unlocks more furniture. The decor panel shows the progress; locked items are greyed out, cannot
// be picked, and the server refuses them even when the client is bypassed -> a second player
// ("peer", a Socket.IO client in the mock backend) joins and one timer minute counts both players,
// crossing the first threshold: both players are told and the item can be placed -> after enough
// time everything is unlocked and the top tier is placed -> relaunching shows the stored total ->
// a member who cannot decorate gets a read-only growth card in the same dock spot, updated live.
// The timer is driven by /__test/growth/tick instead of the real once-a-minute loop.
//   SMOKE_SHOTS=<folder>   also save screenshots of the panel with locks, of unlocked furniture
//                          and of the growth card
import path from "node:path";
import {
  startBackend, stopBackend, state, post, until, gameUrl, check,
  installFakeDiscordSdk, IN_WORLD, ACTIVITY_ORIGIN, GUILDS, ORIGIN,
} from "../harness.mjs";

const HOME = GUILDS.home;
const ME = "4242";
const SNAP = "ExploreRooms.snapshot()";
const HINT = "((SceneManager._scene._hintBarSprite || {})._text || '')";
const ALL_UNLOCKED = 168 * 60;
const click = (selector) => `(() => { const el = document.querySelector('${selector}'); if (!el) return false; el.click(); return true; })()`;
const pick = (item) => click(`#ed-grid [data-item="${item}"]`);
const tab = (index) => `(() => { const button = document.querySelectorAll('#ed-tabs button')[${index}]; button.click(); return button.textContent; })()`;
const tap = (x, y) => `ExploreRooms.tapCell(${x}, ${y}); 0`;
const LOCKED = "[...document.querySelectorAll('#ed-grid [data-locked]')].map((el) => el.dataset.item)";
const PROGRESS = `({
  shown: document.getElementById('ed-growth').style.display,
  text: document.getElementById('ed-growth-text').textContent,
  next: document.getElementById('ed-growth-next').textContent,
  bar: document.getElementById('ed-growth-bar').style.width,
})`;
const SHOWN = (id) => `(() => { const el = document.getElementById('${id}'); return !!el && getComputedStyle(el).display !== 'none'; })()`;
const VIEWER = `({
  open: ${SNAP}.growthOpen,
  text: document.getElementById('eg-growth-text').textContent,
  next: document.getElementById('eg-growth-next').textContent,
  bar: document.getElementById('eg-growth-bar').style.width,
  items: [...document.querySelectorAll('#eg-grid [data-item]')].map((el) => el.dataset.item),
  locked: [...document.querySelectorAll('#eg-grid [data-locked]')].map((el) => el.dataset.item),
})`;
const objectsIn = async () => (await state()).objects[HOME].map((o) => o.item_id);
const peerEvents = async () => (await fetch(`${ORIGIN}/__test/peer/events`)).json();

export default async (page) => {
  const out = {};
  try {
    const boot = await startBackend();
    await post("/__test/growth/59");
    await installFakeDiscordSdk(page);
    const launch = async () => {
      await page.navigate(gameUrl(boot.build, `instance_id=smoke&frame_id=smoke&platform=desktop&guild_id=${HOME}`, ACTIVITY_ORIGIN));
      await page.waitFor(IN_WORLD, 90000, "left the wait room");
      await until(async () => (await state()).sessions.find((s) => s.user_id === ME && s.guild_id === HOME), 20000, "joined the room");
      await page.waitFor(`$gameMap.mapId() === 2 && ${SNAP}.catalogLoaded && ${SNAP}.guildId === '${HOME}'`, 15000, "space loaded");
    };
    await launch();
    out.loaded = await page.evaluate(`${SNAP}.growth`);
    check(out.loaded && out.loaded.minutes === 59, "the space's total comes with the space data");

    // 1) The panel shows the progress; locked items are greyed out and cannot be picked.
    await page.evaluate(click("#ed-launcher"));
    out.tab = await page.evaluate(tab(1));
    out.progress = await page.evaluate(PROGRESS);
    check(out.progress.shown === "block", "the progress row is shown");
    check(out.progress.text.includes("0.9"), "59 minutes reads as 0.9 hours");
    check(out.progress.next.includes("水果籃") && out.progress.next.includes("0.1"), "the next unlock and the time left are shown");
    out.locked = await page.evaluate(LOCKED);
    check(out.locked.length === 9 && out.locked[0] === "fruit_basket", "the nine unlockable decor items are locked");
    await page.evaluate(pick("fruit_basket"));
    out.lockedPick = await page.evaluate(`({ tool: ${SNAP}.tool, hint: ${HINT} })`);
    check(out.lockedPick.tool === null && out.lockedPick.hint.includes("1 小時"), "a locked item cannot be picked; tapping it explains why");
    if (process.env.SMOKE_SHOTS) {
      await page.sleep(300);
      await page.screenshot(path.join(process.env.SMOKE_SHOTS, "growth-locked.png"));
    }

    // 2) The server refuses locked furniture even when the client is bypassed.
    await page.evaluate("DiscordExploreBridge.emit('object_place', { item_id: 'fruit_basket', x: 5, y: 9 }); 0");
    await page.waitFor(`${HINT} === '這件家具還沒解鎖'`, 5000, "the server's refusal is shown");
    check(!(await objectsIn()).includes("fruit_basket"), "the server keeps locked furniture out");

    // 3) A second player joins; one timer minute counts both and crosses the 1-hour mark.
    await post("/__test/peer/start/9/9");
    await until(async () => (await peerEvents()).some(([name]) => name === "room_state"), 10000, "peer joined");
    out.tick = await post("/__test/growth/tick");
    check(out.tick.growth === 61, "each active player adds a minute");
    await page.waitFor(`${SNAP}.growth.minutes === 61`, 5000, "the browser got the new total");
    out.unlockHint = await page.evaluate(HINT);
    check(out.unlockHint.includes("水果籃"), "the player is told what was unlocked");
    await until(async () => (await peerEvents()).some(([name]) => name === "space_growth"), 5000, "peer got the growth event");
    out.peerGrowth = (await peerEvents()).filter(([name]) => name === "space_growth").map(([, data]) => data);
    check(out.peerGrowth.length === 1 && JSON.stringify(out.peerGrowth[0].unlocked) === '["fruit_basket"]', "the other player is told too");
    out.lockedAfter = await page.evaluate(LOCKED);
    check(out.lockedAfter.length === 8 && !out.lockedAfter.includes("fruit_basket"), "the basket is unlocked in the panel");

    // 4) Now it can be picked and placed.
    await page.evaluate(pick("fruit_basket"));
    await page.evaluate(tap(5, 9));
    await until(async () => (await objectsIn()).includes("fruit_basket"), 10000, "basket placed");

    // 5) After enough time everything is unlocked; the top tier and the layered feast table go in.
    await post(`/__test/growth/${ALL_UNLOCKED - 1}`);
    await post("/__test/growth/tick");
    await page.waitFor(`${SNAP}.growth.minutes === ${ALL_UNLOCKED + 1}`, 5000, "the browser got the big total");
    out.topHint = await page.evaluate(HINT);
    check(out.topHint.includes("紀念碑"), "the top tier unlock is announced");
    out.progressAll = await page.evaluate(PROGRESS);
    check(out.progressAll.next === "所有家具都解鎖了" && out.progressAll.bar === "100%", "the progress row says everything is unlocked");
    check((await page.evaluate(LOCKED)).length === 0, "no locks left");
    await page.evaluate(pick("monument"));
    await page.evaluate(tap(8, 7));
    await page.evaluate(tab(0));
    await page.evaluate(pick("feast_table"));
    await page.evaluate(tap(3, 8));
    await until(async () => {
      const items = await objectsIn();
      return items.includes("monument") && items.includes("feast_table");
    }, 10000, "monument and feast table placed");
    await page.evaluate(click("#ed-launcher"));
    out.feastLayers = await page.evaluate("SceneManager._scene._spriteset._exploreFurnitureSprites.find((s) => s._item.id === 'feast_table')._layerSprites.length");
    check(out.feastLayers === 2, "the feast table is drawn with its two dishes");
    if (process.env.SMOKE_SHOTS) {
      await page.sleep(500);
      await page.screenshot(path.join(process.env.SMOKE_SHOTS, "growth-unlocked.png"));
    }

    // 6) Relaunch: the total is stored with the space.
    await post("/__test/peer/stop");
    await launch();
    out.relaunch = await page.evaluate(`${SNAP}.growth`);
    check(out.relaunch && out.relaunch.minutes === ALL_UNLOCKED + 1, "the total survives a relaunch");

    // 7) A member who cannot decorate (member decorating is off by default) sees the progress too:
    //    a read-only growth card where the decorate button would be, updated live by the timer.
    await post("/__test/set-admin/0");
    await post("/__test/growth/119");
    await launch();
    await page.waitFor(`${SNAP}.decor && !${SNAP}.decor.can_decorate && ${SNAP}.growth.minutes === 119`, 5000, "member view loaded");
    await page.waitFor(SHOWN("explore-growth-shell"), 5000, "growth button shown to a member who cannot decorate");
    check(!(await page.evaluate(SHOWN("explore-decor-shell"))), "no decorate button for them");
    out.viewerDock = await page.evaluate("document.getElementById('explore-growth-shell').style.bottom");
    check(out.viewerDock.startsWith("calc("), "the growth button takes a dock slot");
    await page.evaluate(click("#eg-launcher"));
    out.viewer = await page.evaluate(VIEWER);
    check(out.viewer.open && out.viewer.text.includes("1.9"), "the card shows the hours spent");
    check(out.viewer.next.includes("禮物堆") && out.viewer.next.includes("0.1"), "the card shows the next unlock and the time left");
    check(out.viewer.items.length === 10 && out.viewer.items[0] === "fruit_basket", "every unlockable item is listed by threshold");
    check(out.viewer.locked.length === 9 && !out.viewer.locked.includes("fruit_basket"), "unlocked and locked items are told apart");
    await page.evaluate(click('#eg-grid [data-item="gift_pile"]'));
    out.viewerTap = await page.evaluate(`({ tool: ${SNAP}.tool, panelOpen: ${SNAP}.panelOpen, hint: ${HINT} })`);
    check(out.viewerTap.tool === null && !out.viewerTap.panelOpen && out.viewerTap.hint.includes("2 小時"), "tapping an item only explains it");
    await post("/__test/peer/start/9/9");
    await until(async () => (await peerEvents()).some(([name]) => name === "room_state"), 10000, "peer joined again");
    out.viewerTick = await post("/__test/growth/tick");
    check(out.viewerTick.growth === 121, "both players still count");
    await page.waitFor(`${SNAP}.growth.minutes === 121`, 5000, "the member got the new total");
    out.viewerAfter = await page.evaluate(VIEWER);
    out.viewerHint = await page.evaluate(HINT);
    check(out.viewerAfter.open && out.viewerAfter.locked.length === 8 && out.viewerAfter.next.includes("沙漏"), "the open card updates live");
    check(out.viewerHint.includes("禮物堆"), "the member is told what was unlocked");
    if (process.env.SMOKE_SHOTS) {
      await page.sleep(500);
      await page.screenshot(path.join(process.env.SMOKE_SHOTS, "growth-viewer.png"));
    }
    return out;
  } finally {
    await post("/__test/peer/stop").catch(() => null);
    stopBackend();
  }
};
