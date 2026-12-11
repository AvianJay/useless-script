// The door plate and recent visitors in a server space (ExploreRooms.js). Earlier visits are seeded
// (two members, one visitor from another server, one older than a week) -> entering the home space
// as a member hints who came by -> the plate by the door shows the server's icon and name -> the OK
// key on the plate opens its card: members newest first, not yourself, nothing older than a week,
// outside visitors only counted -> the second player arrives and shows as "here" -> ticking "don't
// list me" deletes your visits and stops new ones; unticking records again -> in a public space you
// are not a member of, the card shows no names and your visit is stored without your name.
//   SMOKE_SHOTS=<folder>   also save screenshots of the plate and of the card
import path from "node:path";
import {
  startBackend, stopBackend, state, post, until, gameUrl, check, pressOk,
  installFakeDiscordSdk, IN_WORLD, ACTIVITY_ORIGIN, GUILDS, ORIGIN,
} from "../harness.mjs";

const HOME = GUILDS.home;
const PUBLIC = GUILDS.public;
const ME = "4242";
const SNAP = "ExploreRooms.snapshot()";
const DOOR = `${SNAP}.door`;
const click = (selector) => `(() => { const el = document.querySelector('${selector}'); if (!el) return false; el.click(); return true; })()`;
const PLATE = `(() => {
  const sprite = SceneManager._scene._spriteset._exploreDoorPlate;
  return sprite ? { visible: sprite.visible, key: sprite._key, iconReady: !!(sprite._icon && sprite._icon.isReady()) } : null;
})()`;
const CARD = `(() => ({
  name: document.getElementById('ex-name').textContent,
  kind: document.getElementById('ex-kind').textContent,
  icon: document.getElementById('ex-icon').style.display === 'block',
  rows: [...document.querySelectorAll('#ex-list [data-visitor]')].map((row) => ({
    id: row.dataset.visitor, name: row.firstChild.textContent, when: row.querySelector('.ex-when').textContent,
  })),
  note: document.getElementById('ex-note').textContent,
  hidden: document.getElementById('ex-hide').checked,
}))()`;
// Record every hint, including the ones shown while the space loads (HintBar is created by a plugin).
const RECORD_HINTS = `(() => {
  const hints = window.__hints = [];
  let real;
  Object.defineProperty(window, "HintBar", {
    configurable: true,
    get() { return real; },
    set(value) {
      real = value && { ...value, show(text) { hints.push(String(text)); return value.show(text); } };
    },
  });
})();`;

async function seed(body) {
  const response = await fetch(`${ORIGIN}/__test/visit`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  if (!response.ok) throw new Error(`/__test/visit failed with ${response.status}`);
}

async function walkTo(page, x, y) {
  await page.evaluate(`$gameTemp.setDestination(${x}, ${y}); 0`);
  await page.waitFor(`$gamePlayer.x === ${x} && $gamePlayer.y === ${y} && !$gamePlayer.isMoving()`, 15000, `walked to ${x},${y}`);
}

/** Stand above the plate's first cell (12, 11), face it and press OK. */
async function openCard(page) {
  await walkTo(page, 12, 10);
  await page.evaluate("$gamePlayer.setDirection(2); 0");
  await pressOk(page);
  await page.waitFor(`${DOOR}.open && !${DOOR}.loading`, 10000, "door card opened with the OK key");
  return page.evaluate(CARD);
}

async function closeCard(page) {
  await page.evaluate(click("#ex-close"));
  await page.waitFor(`!${DOOR}.open`, 5000, "card closed");
}

const myVisits = async () => (await state()).visits.filter(([, userId]) => userId === ME);

export default async (page) => {
  const out = {};
  try {
    const boot = await startBackend();
    await seed({ user_id: 5151, name: "peer", hours_ago: 2 });
    await seed({ user_id: 777, name: "neighbour", hours_ago: 30 });
    await seed({ user_id: 888, name: "stranger", member: false, hours_ago: 5 });
    await seed({ user_id: 999, name: "long-ago", hours_ago: 24 * 8 });
    await installFakeDiscordSdk(page);
    await page.send("Page.addScriptToEvaluateOnNewDocument", { source: RECORD_HINTS });
    const launch = async (guildId) => {
      await page.navigate(gameUrl(boot.build, `instance_id=smoke&frame_id=smoke&platform=desktop&guild_id=${guildId}`, ACTIVITY_ORIGIN));
      await page.waitFor(IN_WORLD, 90000, "left the wait room");
      await until(async () => (await state()).sessions.find((s) => s.user_id === ME && s.guild_id === guildId), 20000, "joined the room");
      await page.waitFor(`$gameMap.mapId() === 2 && ${SNAP}.catalogLoaded && ${SNAP}.guildId === '${guildId}'`, 15000, "space loaded");
    };
    await launch(HOME);

    // 1) Entering hints who came by recently (members only, newest first).
    out.hints = await page.evaluate("window.__hints.filter((h) => h.includes('👣'))");
    check(out.hints.some((h) => h.includes("peer") && h.includes("neighbour") && !h.includes("stranger") && !h.includes("long-ago")), "entering hints the recent members");

    // 2) The plate by the door: the server's name and its icon.
    await page.waitFor(`(${PLATE}) && (${PLATE}).visible && (${PLATE}).iconReady`, 10000, "plate drawn with the icon");
    out.plate = { ...(await page.evaluate(PLATE)), tiles: await page.evaluate(`${DOOR}.tiles`) };
    check(out.plate.key.startsWith("Smoke Home|"), "the plate shows the server's name");
    check(await page.evaluate("ExploreRooms.doorPlateAt(12, 11) && !ExploreRooms.doorPlateAt(11, 11)"), "the plate is right of the doorway");
    if (process.env.SMOKE_SHOTS) {
      await page.sleep(1500); // the map fades in after the transfer
      await page.screenshot(path.join(process.env.SMOKE_SHOTS, "visitors-plate.png"));
    }

    // 3) Its card: the two members newest first; not me, not the week-old visit; the outsider only counted.
    out.card = await openCard(page);
    check(out.card.name === "Smoke Home" && out.card.icon, "card header: name and icon");
    check(JSON.stringify(out.card.rows.map((r) => r.name)) === JSON.stringify(["peer", "neighbour"]), "members newest first, without me or week-old visits");
    check(out.card.note.includes("1"), "the visitor from another server is only counted");
    check(!out.card.hidden, "listed by default");
    check((await myVisits()).length === 1, "my own visit was recorded when I came in");
    await closeCard(page);

    // 4) The second player arrives: shown as here now.
    await post("/__test/peer/start/14/9");
    await page.waitFor("$gameMap.events().some((e) => e._eventData && String(e._eventData.uniqueId).endsWith(':5151'))", 10000, "peer drawn");
    out.withPeer = await openCard(page);
    const peerRow = out.withPeer.rows.find((r) => r.id === "5151");
    check(peerRow && peerRow.when === "在這裡", "a member who is in the room is shown as here");
    if (process.env.SMOKE_SHOTS) await page.screenshot(path.join(process.env.SMOKE_SHOTS, "visitors-card.png"));

    // 5) "Don't list me": my visits are deleted and new ones are not recorded; unticking records again.
    await page.evaluate(click("#ex-hide"));
    await page.waitFor(`${DOOR}.visits.hidden && !${DOOR}.saving`, 10000, "hidden saved");
    check((await myVisits()).length === 0 && (await state()).visits_hidden, "my visits are deleted");
    await closeCard(page);
    await post("/__test/peer/stop");
    await launch(HOME);
    check((await myVisits()).length === 0, "hidden: coming back is not recorded");
    out.hiddenCard = await openCard(page);
    check(out.hiddenCard.hidden, "the card remembers the choice");
    await page.evaluate(click("#ex-hide"));
    await page.waitFor(`!${DOOR}.visits.hidden && !${DOOR}.saving`, 10000, "unhidden saved");
    await closeCard(page);
    await launch(HOME);
    check((await myVisits()).length === 1, "listed again after unticking");

    // 6) A public space I am not a member of: no names on its card; my visit is kept without my name.
    await launch(PUBLIC);
    await page.waitFor(`${DOOR}.server && ${DOOR}.server.name === 'Smoke Public'`, 10000, "public space plate");
    out.publicCard = await openCard(page);
    check(out.publicCard.rows.length === 0 && out.publicCard.note.includes("訪客"), "visitors see no names");
    const publicVisit = (await myVisits()).find(([key]) => key === `guild:${PUBLIC}`);
    check(publicVisit && publicVisit[2] === null && publicVisit[3] === 0, "my visit there is stored without my name");
    out.publicVisit = publicVisit;
    return out;
  } finally {
    await post("/__test/peer/stop").catch(() => null);
    stopBackend();
  }
};
