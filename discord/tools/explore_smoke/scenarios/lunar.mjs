// Lunar New Year (ExploreSeason.js + Explore.py): with the server's clock in the event, sky lanterns
// float up in the space and the hint about the event shows there (launched straight into a space,
// no lobby on the way) -> facing the peer and pressing OK greets them: a line over my head, my hint
// says 1 of 3, the peer hears about it -> pressing again right away is swallowed, a bit later the
// server says I just greeted them -> with two more people counted, the peer greeting back gives me the
// New Year banner -> the banner refuses the floor and hangs on the wall; facing it says what it is ->
// after the event the lanterns are gone.
//   SMOKE_SHOTS=<folder>   also save screenshots of the lanterns, the greeting and the banner
import path from "node:path";
import {
  startBackend, stopBackend, state, post, until, sleep, gameUrl, check, pressOk,
  installFakeDiscordSdk, IN_WORLD, ACTIVITY_ORIGIN, GUILDS, ORIGIN,
} from "../harness.mjs";

const HOME = GUILDS.home;
const ME = "4242";
const PEER = "5151";
const BANNER = "souvenir_new_year_banner";
const SEASON = "ExploreSeason.snapshot()";
const SNAP = "ExploreRooms.snapshot()";
const HINT = "((SceneManager._scene._hintBarSprite || {})._text || '')";
const LUNAR = Date.UTC(2027, 1, 10, 4) / 1000; // 2027-02-10 12:00 UTC+8
const AFTER = Date.UTC(2027, 1, 21, 4) / 1000; // 2027-02-21 12:00 UTC+8, the day after the Lantern Festival
const click = (selector) => `(() => { const el = document.querySelector('${selector}'); if (!el) return false; el.click(); return true; })()`;
const session = (st, guild, user = ME) => st.sessions.find((s) => s.user_id === user && s.guild_id === guild);
const peerEvents = async () => (await fetch(`${ORIGIN}/__test/peer/events`)).json();
const greetMetrics = async () => Object.fromEntries(
  (await state()).metrics.filter((row) => row[0] === "season_greet").map((row) => [`${row[1]}:${row[2]}`, row[3]]),
);
/** The chat-style line over someone's head (null when there is none). */
const BUBBLE = (who) => `(() => {
  const sprites = SceneManager._scene._spriteset._characterSprites;
  const sprite = sprites.find((s) => s._character && (${who === "me" ? "s._character === $gamePlayer" : `String(s._character._exploreUserId) === '${who}'`}));
  return sprite && sprite._exploreChatBubble ? true : null;
})()`;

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

    // The mascot stays out of the way: it could stand under me and take the OK key (a design choice).
    await fetch(`${ORIGIN}/__test/mascot`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ hidden: true }) });

    // 1) In the event: lanterns in the space, and the hint shows there even without the lobby.
    out.lunar = await (await fetch(`${ORIGIN}/__test/season-time/${LUNAR}`, { method: "POST" })).json();
    check(out.lunar.season && out.lunar.season.id === "lunar_new_year_2027" && out.lunar.season.greet === 3,
      `the server is in the Lunar New Year (got ${JSON.stringify(out.lunar)})`);
    await launch(HOME);
    await page.waitFor(`${SEASON}.loaded && ${SEASON}.weather === 'lanterns' && ${SEASON}.lanterns >= 5`, 15000, "lanterns in the space");
    out.spaceHint = await waitValue(page, `${HINT}.includes('農曆新年活動到') ? ${HINT} : null`, 10000, "the event hint in the space");
    check(out.spaceHint.includes("2/20") && out.spaceHint.includes("新春掛飾"), `last day and souvenir (got ${out.spaceHint})`);
    check(await page.evaluate("ExploreSeason.appliesTo(1) && ExploreSeason.appliesTo(2) && !ExploreSeason.appliesTo(4)"), "lobby and spaces, not story maps");
    await shot("lunar-lanterns.png");

    // 2) The peer stands right below me; facing them and pressing OK greets them.
    const me = (await state()).players[HOME][ME];
    await post(`/__test/peer/start/${me.x}/${me.y + 1}`);
    await until(async () => session(await state(), HOME, PEER), 10000, "peer in the home space");
    await page.waitFor(`$gameMap.eventsXy(${me.x}, ${me.y + 1}).some((e) => String(e._exploreUserId) === '${PEER}')`, 10000, "the peer is on screen");
    await page.evaluate(`$gamePlayer.locate(${me.x}, ${me.y}); $gamePlayer.setDirection(2); 0`);
    await sleep(300);
    const firstPress = Date.now();
    await pressOk(page);
    out.sent = await waitValue(page, `(() => { const g = ${SEASON}.lastGreeted; return g && !g.incoming ? g : null; })()`, 10000, "my greeting went out");
    check(out.sent.count === 1 && out.sent.need === 3 && out.sent.isNew, `1 of 3 (got ${JSON.stringify(out.sent)})`);
    out.sentHint = await waitValue(page, `${HINT}.includes('拜年了') ? ${HINT} : null`, 3000, "the hint says so");
    check(out.sentHint.includes("你向 peer 拜年了") && out.sentHint.includes("1／3"), `names the peer and the count (got ${out.sentHint})`);
    await page.waitFor(BUBBLE("me"), 3000, "a line over my head");
    out.phrase = await page.evaluate(`${SEASON}.lastGreet`);
    check(out.phrase.from === ME && out.phrase.to === PEER && ["新年快樂！", "恭喜發財！", "萬事如意！", "身體健康！"].includes(out.phrase.phrase),
      `the room saw it (got ${JSON.stringify(out.phrase)})`);
    await until(async () => (await peerEvents()).some(([name, data]) => name === "season_greeted" && data.to === PEER && data.count === 1), 5000, "the peer heard");
    out.peerSaw = (await peerEvents()).filter(([name]) => name === "season_greet").map(([, data]) => [data.from, data.to]);
    check(JSON.stringify(out.peerSaw) === JSON.stringify([[ME, PEER]]), `the peer saw one greeting (got ${JSON.stringify(out.peerSaw)})`);
    await shot("lunar-greet.png");

    // 3) Two quick presses (after the game's 2 s pause): only the first goes out, and the server says
    //    I just greeted them (30 s for the same person).
    await sleep(Math.max(0, firstPress + 2300 - Date.now()));
    await pressOk(page);
    await sleep(150);
    await pressOk(page);
    out.tooSoon = await waitValue(page, `${HINT}.includes('剛剛才向') ? ${HINT} : null`, 5000, "too soon for the same person");
    check(out.tooSoon.includes("peer"), `names the peer (got ${out.tooSoon})`);
    check((await page.evaluate(`${SEASON}.greetsSent`)) === 2, "the second quick press did not send anything");

    // 4) Two other people counted already; the peer greets back: three people -> the banner.
    await post(`/__test/greeting/${ME}/9001`);
    await post(`/__test/greeting/${ME}/9002`);
    await post(`/__test/peer/greet/${ME}`);
    out.got = await waitValue(page, `(() => { const g = ${SEASON}.lastGreeted; return g && g.incoming ? g : null; })()`, 10000, "the peer's greeting");
    check(out.got.name === "peer" && !out.got.isNew && out.got.count === 3, `from the peer, not a new pair (got ${JSON.stringify(out.got)})`);
    out.gotHint = await waitValue(page, `${HINT}.includes('向你拜年了') ? ${HINT} : null`, 3000, "the hint says the peer greeted me");
    check(!out.gotHint.includes("／"), `no count for a pair that already greeted (got ${out.gotHint})`);
    await page.waitFor(BUBBLE(PEER), 3000, "a line over the peer's head");
    await page.waitFor(`${SNAP}.souvenirs.includes('${BANNER}') && ${SNAP}.souvenirToast === '${BANNER}'`, 10000, "the banner arrived");
    check((await state()).souvenirs.includes(BANNER), "stored for the player");
    out.metrics = await greetMetrics();
    check(out.metrics["lunar_new_year_2027:first"] === 1 && out.metrics["lunar_new_year_2027:again"] === 1,
      `one first greeting, one again (got ${JSON.stringify(out.metrics)})`);
    await post("/__test/peer/stop");

    // 5) The banner goes on the wall, not the floor; facing it says what it is.
    check(await page.evaluate(click("#ed-launcher")), "opened the decorate panel");
    check(await page.evaluate(click("#ed-tabs button:nth-child(3)")), "the souvenir tab");
    await page.waitFor(`!!document.querySelector('#ed-grid [data-item="${BANNER}"][data-souvenir="owned"]')`, 5000, "the banner tile is unlocked");
    check(await page.evaluate(click(`#ed-grid [data-item="${BANNER}"]`)), "picked the banner");
    await page.evaluate("ExploreRooms.tapCell(5, 8); 0");
    out.floorHint = await waitValue(page, `${HINT}.includes('牆面') ? ${HINT} : null`, 3000, "the floor is refused");
    check(out.floorHint.includes("這個要掛在牆面上"), `says it goes on a wall (got ${out.floorHint})`);
    await page.evaluate("ExploreRooms.tapCell(9, 1); 0");
    await until(async () => (await state()).objects[HOME].some((o) => o.item_id === BANNER && o.x === 9 && o.y === 1), 10000, "the banner is on the wall");
    await page.evaluate("ExploreRooms.closePanel(); $gamePlayer.locate(9, 2); $gamePlayer.setDirection(8); 0");
    if (process.env.SMOKE_SHOTS) {
      // the screenshot should show the wall, not the toast in front of it
      await page.waitFor("(() => { const el = document.getElementById('explore-souvenir-toast'); return !el || el.style.opacity === '0'; })()", 20000, "the toast is gone");
    }
    await sleep(300);
    await pressOk(page);
    out.lookHint = await waitValue(page, `${HINT}.includes('你的紀念品') ? ${HINT} : null`, 3000, "looked at the banner");
    check(out.lookHint.includes("新春掛飾") && out.lookHint.includes("拜年"), `names the banner and how (got ${out.lookHint})`);
    await shot("lunar-banner.png");

    // 6) After the event the lanterns are gone (without a relaunch), and the banner stays.
    await post(`/__test/season-time/${AFTER}`);
    await page.evaluate("ExploreSeason.reload(); 0");
    await page.waitFor(`${SEASON}.season === null && ${SEASON}.weather === 'none' && !${SEASON}.applied && ${SEASON}.lanterns === 0`, 10000, "the lanterns are gone");
    check((await state()).objects[HOME].some((o) => o.item_id === BANNER), "the banner stays");
    return out;
  } finally {
    await post("/__test/season-time/0").catch(() => null);
    await post("/__test/peer/stop").catch(() => null);
    stopBackend();
  }
};
