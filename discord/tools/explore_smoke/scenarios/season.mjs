// Seasons (ExploreSeason.js + Explore.py): with the server's clock in the winter event, it snows in
// the lobby and the lobby says once what the event is (story maps stay dry) -> launched straight into
// the space, it snows there too and the hint shows there once -> the peer comes in and one minute of
// growth with two people gives both the snowman ->
// after the event the snow stops (also without a relaunch) and the snowman is still there.
//   SMOKE_SHOTS=<folder>   also save screenshots of the snowy lobby and space
import path from "node:path";
import {
  startBackend, stopBackend, state, post, until, sleep, gameUrl, check,
  installFakeDiscordSdk, IN_WORLD, ACTIVITY_ORIGIN, GUILDS, ORIGIN, walkToLobby,
} from "../harness.mjs";

const HOME = GUILDS.home;
const ME = "4242";
const PEER = "5151";
const SNOWMAN = "souvenir_snowman";
const SEASON = "ExploreSeason.snapshot()";
const SNAP = "ExploreRooms.snapshot()";
const HINT = "((SceneManager._scene._hintBarSprite || {})._text || '')";
const WINTER = Date.UTC(2026, 11, 20, 4) / 1000; // 2026-12-20 12:00 UTC+8
const AFTER = Date.UTC(2027, 0, 10, 4) / 1000; // 2027-01-10 12:00 UTC+8
const session = (st, guild) => st.sessions.find((s) => s.user_id === ME && s.guild_id === guild);
const peerEvents = async () => (await fetch(`${ORIGIN}/__test/peer/events`)).json();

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
      const extra = guild ? `&guild_id=${guild}` : "";
      await page.navigate(gameUrl(boot.build, `instance_id=smoke&frame_id=smoke&platform=desktop${extra}`, ACTIVITY_ORIGIN));
      await page.waitFor(IN_WORLD, 90000, "left the wait room");
      if (!guild) await walkToLobby(page); // 沒有伺服器的啟動（私訊）先落在自己的房間
      await until(async () => session(await state(), guild || "world"), 20000, "joined the room");
    };

    // 1) Winter: snow in the lobby and one line about the event; story maps stay dry.
    out.winter = await (await fetch(`${ORIGIN}/__test/season-time/${WINTER}`, { method: "POST" })).json();
    check(out.winter.season && out.winter.season.id === "winter_2026", `the server is in winter (got ${JSON.stringify(out.winter)})`);
    await launch(null);
    await page.waitFor(`$gameMap.mapId() === 1 && ${SEASON}.loaded && ${SEASON}.weather === 'snow'`, 15000, "snow in the lobby");
    out.lobbyHint = await waitValue(page, `${HINT}.includes('冬季活動到') ? ${HINT} : null`, 10000, "the event hint");
    check(out.lobbyHint.includes("1/4") && out.lobbyHint.includes("雪人"), `last day and souvenir (got ${out.lobbyHint})`);
    check(await page.evaluate("ExploreSeason.appliesTo(2) && !ExploreSeason.appliesTo(4)"), "spaces get snow, story maps do not");
    await shot("season-lobby.png");

    // 2) Launched straight into the home space (most launches from a server land there): snow there
    //    too, and the hint still comes once, in the space.
    await launch(HOME);
    await page.waitFor(`$gameMap.mapId() === 2 && ${SNAP}.catalogLoaded && ${SEASON}.weather === 'snow'`, 15000, "snow in the space");
    out.spaceHint = await waitValue(page, `${HINT}.includes('冬季活動到') ? ${HINT} : null`, 10000, "the event hint in the space");
    check(await page.evaluate(`${SEASON}.hinted`), "hinted once");

    // 3) The peer comes in: one minute of growth with two people gives both the snowman.
    await post("/__test/peer/start/5/9");
    await until(async () => (await state()).sessions.some((s) => s.user_id === PEER && s.guild_id === HOME), 10000, "peer in the home space");
    await post("/__test/growth/tick");
    await page.waitFor(`${SNAP}.souvenirs.includes('${SNOWMAN}') && ${SNAP}.souvenirToast === '${SNOWMAN}'`, 10000, "the snowman arrived");
    check((await state()).souvenirs.includes(SNOWMAN), "stored for the player");
    out.peerGot = (await peerEvents()).filter(([name]) => name === "souvenir_got").map(([, data]) => data.item_id);
    check(JSON.stringify(out.peerGot) === JSON.stringify([SNOWMAN]), `the peer got one too (got ${JSON.stringify(out.peerGot)})`);
    await shot("season-space.png");
    await post("/__test/peer/stop");

    // 4) After the event: the next check stops the snow without a relaunch; after a relaunch there is
    //    no snow either, and the snowman stays.
    await post(`/__test/season-time/${AFTER}`);
    await page.evaluate("ExploreSeason.reload(); 0");
    await page.waitFor(`${SEASON}.season === null && ${SEASON}.weather === 'none' && !${SEASON}.applied`, 10000, "the snow stopped");
    await launch(HOME);
    await page.waitFor(`$gameMap.mapId() === 2 && ${SEASON}.loaded && ${SNAP}.decor`, 15000, "space loaded after the event");
    out.after = await page.evaluate(`({ season: ${SEASON}.season, weather: ${SEASON}.weather, souvenirs: ${SNAP}.souvenirs })`);
    check(out.after.season === null && out.after.weather === "none", `no event, no snow (got ${JSON.stringify(out.after)})`);
    check(out.after.souvenirs.includes(SNOWMAN), "the snowman stays");
    return out;
  } finally {
    await post("/__test/season-time/0").catch(() => null);
    await post("/__test/peer/stop").catch(() => null);
    stopBackend();
  }
};
