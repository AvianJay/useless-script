// Story progress survives a relaunch: finishing the intro sets the "intro done" switch, it is
// saved to the backend without any save command, and the next session can skip the intro.
import {
  startBackend, stopBackend, post, until, gameUrl, check, installFakeDiscordSdk,
  advanceUntil, IN_WORLD, ON_MAP, walkToLobby,
} from "../harness.mjs";

const INTRO_DONE = 4;
const onMap = (id) => `$gameMap.mapId() === ${id} && ${ON_MAP} && !$gamePlayer.isTransferring()`;
const savedFlag = `DiscordExploreBridge.request('/api/explore/me/save-data').then(d => !!(d.switches && d.switches['${INTRO_DONE}']), () => null)`;
const portalPage = "$gameMap.event(2)._pageIndex";

export default async (page) => {
  const out = {};
  try {
    const boot = await startBackend();
    const url = gameUrl(boot.build, "instance_id=smoke&frame_id=smoke&platform=desktop");
    await installFakeDiscordSdk(page);

    // 1) New player: no flag, the portal offers the intro.
    await page.navigate(url);
    await page.waitFor(IN_WORLD, 90000, "reach the world");
    await walkToLobby(page); // 沒有伺服器的啟動（私訊）先落在自己的房間；傳送門在大廳
    await page.sleep(1000);
    out.newPlayer = { introDone: await page.evaluate(`$gameSwitches.value(${INTRO_DONE})`), portalPage: await page.evaluate(portalPage) };
    check(!out.newPlayer.introDone && out.newPlayer.portalPage === 0, "a new player starts without the flag");

    // 2) End of the intro: wake up in the inn (switch 3 is what the last cutscene map sets).
    await page.evaluate("$gameSwitches.setValue(3, true); $gamePlayer.reserveTransfer(12, 12, 4, 2, 0); 0");
    await page.waitFor(onMap(12), 30000, "inn");
    await advanceUntil(page, `!$gameMap.isEventRunning() && !$gameSwitches.value(3) && $gameSwitches.value(${INTRO_DONE})`, 90000, "wake-up scene finished");
    const saved = await until(() => page.evaluate(savedFlag), 15000, "flag saved to the backend without a save command");
    out.afterIntro = { savedAfterMs: saved.ms };

    // 3) Relaunch: the flag is back and the portal goes straight to the village.
    await page.navigate(url);
    await page.waitFor(IN_WORLD, 90000, "reach the world again");
    await walkToLobby(page);
    await page.waitFor(`$gameSwitches.value(${INTRO_DONE})`, 15000, "flag restored after relaunch");
    await page.waitFor(`${portalPage} === 1`, 5000, "portal switched to its second page");
    await page.evaluate("$gameMap.event(2).start(); 0");
    await advanceUntil(page, `${onMap(11)} && !$gameMap.isEventRunning()`, 60000, "portal leads to the village");
    await page.sleep(1500);
    out.relaunch = await page.evaluate("({ map: $gameMap.mapId(), pos: [$gamePlayer.x, $gamePlayer.y], tone: $gameScreen.tone(), canWalk: [2, 4, 6, 8].some(d => $gamePlayer.canPass($gamePlayer.x, $gamePlayer.y, d)) })");
    check(out.relaunch.pos[0] === 23 && out.relaunch.pos[1] === 23 && out.relaunch.canWalk, "arrive in front of the inn");
    check(out.relaunch.tone.every((v) => v === 0), "screen tint is back to normal");

    // 4) A player from before story saves existed (quest done, no save) gets the flag as well.
    await post("/__test/returning-player");
    const cleared = await page.evaluate("DiscordExploreBridge.request('/api/explore/me/save-data').then(d => d.has_save === false)");
    check(cleared, "the save record is gone before the relaunch");
    await page.navigate(url);
    await page.waitFor(IN_WORLD, 90000, "reach the world as a returning player");
    await page.waitFor(`$gameSwitches.value(${INTRO_DONE})`, 15000, "flag derived from completed quests");
    const backfilled = await until(() => page.evaluate(savedFlag), 15000, "derived flag saved");
    out.returningPlayer = { introDone: true, savedAfterMs: backfilled.ms };
    return out;
  } finally {
    stopBackend();
  }
};
