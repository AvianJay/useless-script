// The mascot plans its walk once per 12-second slot. Furniture placed on that route while it is on
// its way must not be walked over: it plans the slot's walk again around it (it can pass through
// players, so nothing else would stop it).
import {
  startBackend, stopBackend, state, until, sleep, gameUrl, check, installFakeDiscordSdk,
  IN_WORLD, ACTIVITY_ORIGIN, GUILDS, ORIGIN,
} from "../harness.mjs";

const HOME = GUILDS.home;
const ME = "4242";
const SNAP = "ExploreRooms.snapshot()";
const MASCOT = "ExploreMascot.snapshot()";
const ITEM = "table_small"; // 1x1, no unlock
const click = (selector) => `(() => { const el = document.querySelector('${selector}'); if (!el) return false; el.click(); return true; })()`;

export default async (page) => {
  const out = { attempts: [] };
  try {
    const boot = await startBackend();
    // Petted an hour ago: not lonely, so it does not run over to greet and just wanders.
    await fetch(`${ORIGIN}/__test/mascot`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pets_total: 1, last_pet_hours_ago: 1 }),
    });
    await installFakeDiscordSdk(page);
    await page.navigate(gameUrl(boot.build, `instance_id=smoke&frame_id=smoke&platform=desktop&guild_id=${HOME}`, ACTIVITY_ORIGIN));
    await page.waitFor(IN_WORLD, 90000, "left the wait room");
    await until(async () => (await state()).sessions.find((s) => s.user_id === ME && s.guild_id === HOME), 20000, "joined the room");
    await page.waitFor(`$gameMap.mapId() === 2 && ${SNAP}.catalogLoaded && ${MASCOT}.placed`, 15000, "space and mascot loaded");

    // Wait for a walk with at least four steps left, then put furniture on its third cell.
    let blocked = null;
    for (let attempt = 0; attempt < 8 && !blocked; attempt++) {
      const route = await until(() => page.evaluate(`(() => { const m = ${MASCOT}; return m.moving && m.pathCells.length >= 4 ? m.pathCells : null; })()`), 30000, "a long enough walk");
      const cell = route.value[2];
      await page.evaluate(click("#ed-launcher"));
      await page.evaluate(click(`#ed-grid [data-item="${ITEM}"]`));
      await page.evaluate(`ExploreRooms.tapCell(${cell.x}, ${cell.y}); 0`);
      await page.evaluate(click("#ed-launcher"));
      const placed = await until(() => page.evaluate(`Boolean(ExploreRooms.objectAtCell(${cell.x}, ${cell.y}))`), 5000, "the table shows up").catch(() => null);
      // Only counts if the table was there before the mascot got to it.
      const ahead = await page.evaluate(`${MASCOT}.pathCells.some((c) => c.x === ${cell.x} && c.y === ${cell.y})`);
      out.attempts.push({ cell, placed: Boolean(placed), ahead });
      if (placed && ahead) blocked = cell;
    }
    check(blocked, "furniture landed on the mascot's route before it got there");

    // Follow it until the route is walked (and a bit into the next slot): never on a furniture cell.
    const onFurniture = [];
    const started = Date.now();
    while (Date.now() - started < 14000) {
      const at = await page.evaluate(`(() => { const m = ${MASCOT}; return { x: m.x, y: m.y, furniture: Boolean(ExploreRooms.objectAtCell(m.x, m.y)) }; })()`);
      if (at.furniture) onFurniture.push(at);
      await sleep(60);
    }
    out.onFurniture = onFurniture;
    check(onFurniture.length === 0, `the mascot never steps on furniture (got ${JSON.stringify(onFurniture.slice(0, 3))})`);
    check(await page.evaluate(`Boolean(ExploreRooms.objectAtCell(${blocked.x}, ${blocked.y}))`), "the table is still there");
    out.end = await page.evaluate(`(({ x, y, moving }) => ({ x, y, moving }))(${MASCOT})`);
    return out;
  } finally {
    stopBackend();
  }
};
