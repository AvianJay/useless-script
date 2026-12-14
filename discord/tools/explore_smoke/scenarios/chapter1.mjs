// Chapter 1 (the Pipe World village) can be played to the end with real input: every quest has
// something to do, progress survives a relaunch, and beating the boss gives the metal pipe.
//
//   SMOKE_SHOTS=<folder>   also save screenshots of the village, the rat's recital and the ending
import path from "node:path";
import {
  startBackend, stopBackend, state, until, gameUrl, check, installFakeDiscordSdk, pressOk, post,
  IN_WORLD, ON_MAP,
} from "../harness.mjs";

const VILLAGE = 11;
const PIPE = "souvenir_metal_pipe";
const V = { rat: 13, mail: 14, cabbage: 15, clues: 16 };
const SW = { rat: 11, mail: 12, cabbage: 13, bossReady: 14, bossDone: 15 };
const V_CH2_MAIN = 18; // chapter 2 story progress: the teaser after the boss sets it to 1
// event id -> where to stand and which way to face to talk to it
const SPOTS = {
  chief: { id: 19, at: [16, 16], dir: 2 },
  rat: { id: 23, at: [25, 6], dir: 8 },
  courier: { id: 20, at: [17, 21], dir: 8 },
  stall: { id: 25, at: [21, 23], dir: 6 },
  wang: { id: 24, at: [2, 23], dir: 4 },
  farmer: { id: 21, at: [7, 24], dir: 8 },
  hole: { id: 26, at: [9, 12], dir: 4 },
  door: { id: 18, at: [6, 23], dir: 8 },
  bowls: { id: 27, at: [8, 23], dir: 8 },
  boss: { id: 22, at: [12, 22], dir: 8 },
};

const onMap = (id) => `$gameMap.mapId() === ${id} && ${ON_MAP} && !$gamePlayer.isTransferring()`;
const variable = (id) => `$gameVariables.value(${id})`;
const quests = "DiscordExploreBridge.request('/api/explore/quests').then(d => d.completed)";
const savedVariable = (id) => `DiscordExploreBridge.request('/api/explore/me/save-data').then(d => (d.variables || {})['${id}'])`;

/** Tiles the player can walk to from the village entrance (events with normal priority block). */
const REACHABLE = `(() => {
  const seen = new Set(['13,27']); const queue = [[13, 27]];
  while (queue.length) {
    const [x, y] = queue.shift();
    for (const d of [2, 4, 6, 8]) {
      const nx = $gameMap.roundXWithDirection(x, d), ny = $gameMap.roundYWithDirection(y, d);
      if (!$gameMap.isValid(nx, ny) || seen.has(nx + ',' + ny)) continue;
      if (!$gameMap.isPassable(x, y, d) || !$gameMap.isPassable(nx, ny, 10 - d)) continue;
      if ($gameMap.eventsXyNt(nx, ny).some((e) => e.isNormalPriority())) continue;
      seen.add(nx + ',' + ny); queue.push([nx, ny]);
    }
  }
  return [...seen];
})()`;

async function enterVillage(page) {
  await page.evaluate(`$gamePlayer.reserveTransfer(${VILLAGE}, 13, 27, 8, 0); 0`);
  // also wait for the fade-in: the map ignores the action button until the scene is no longer busy
  await page.waitFor(`${onMap(VILLAGE)} && !$gameMap.isEventRunning() && !SceneManager._scene.isBusy()`, 30000, "village");
}

/**
 * Stand next to an event, face it and press Enter; then keep confirming messages and answer each
 * choice window with the next index from `answers` until the event is over.
 */
async function talk(page, spot, answers = [], asked = []) {
  const pending = [...answers];
  const [x, y] = spot.at;
  await page.evaluate(`$gamePlayer.locate(${x}, ${y}); $gamePlayer.setDirection(${spot.dir}); 0`);
  await page.waitFor("$gamePlayer.canMove() && !SceneManager._scene.isBusy()", 5000, `ready to talk to event ${spot.id}`);
  await pressOk(page);
  await page.waitFor("$gameMap.isEventRunning()", 5000, `event ${spot.id} starts`);
  const started = Date.now();
  while (await page.evaluate("$gameMap.isEventRunning()")) {
    if (Date.now() - started > 60000) throw new Error(`event ${spot.id} did not finish`);
    const choices = await page.evaluate(
      "(w => w && w.isOpen() && w.active ? $gameMessage.choices() : null)(SceneManager._scene._choiceListWindow)");
    if (choices) {
      if (!pending.length) throw new Error(`event ${spot.id} asked an unexpected question: ${choices.join(" / ")}`);
      const pick = pending.shift();
      asked.push(`${choices[0]} -> ${choices[pick]}`);
      await page.evaluate(`SceneManager._scene._choiceListWindow.select(${pick}); 0`);
      await pressOk(page);
      await page.waitFor("!SceneManager._scene._choiceListWindow.active", 5000, `answer to event ${spot.id} taken`);
    } else if (await page.evaluate("$gameMessage.isBusy() && !$gameMessage.isChoice()")) {
      // a message followed by choices opens its choice window by itself: Enter pressed while the window
      // opens would pick the default answer, so only confirm messages without choices
      await pressOk(page);
    }
    await page.sleep(250);
  }
  check(pending.length === 0, `event ${spot.id} asked fewer questions than expected`);
}

export default async (page) => {
  const out = {};
  const shot = async (name) => {
    if (process.env.SMOKE_SHOTS) await page.screenshot(path.join(process.env.SMOKE_SHOTS, name));
  };
  try {
    const boot = await startBackend();
    const url = gameUrl(boot.build, "instance_id=smoke&frame_id=smoke&platform=desktop");
    await installFakeDiscordSdk(page);
    await page.navigate(url);
    await page.waitFor(IN_WORLD, 90000, "reach the world");
    await enterVillage(page);

    // Every quest character, clue and sign can be reached on foot from the village entrance.
    const reachable = new Set(await page.evaluate(REACHABLE));
    out.unreachable = Object.entries(SPOTS).filter(([, spot]) => !reachable.has(spot.at.join(","))).map(([name]) => name);
    check(out.unreachable.length === 0, "every quest spot is reachable: " + out.unreachable.join(", "));
    await shot("chapter1-village.png");

    // 1) The rat: the chief sends you to the barrel; only applause at the pause convinces it.
    await talk(page, SPOTS.chief);
    check(await page.evaluate(variable(V.rat)) === 1, "the chief hands out the rat quest");
    out.rat = [];
    await talk(page, SPOTS.rat, [1, 0], out.rat); // "keep waiting" makes it start over; then applaud
    check(out.rat.length === 2 && out.rat[0] === out.rat[1].replace(/-> .*/, "-> 繼續等"), "waiting makes the rat start over");
    check(await page.evaluate(variable(V.rat)) === 2, "the rat agrees after the applause");
    await talk(page, SPOTS.chief);
    check(await page.evaluate(`$gameSwitches.value(${SW.rat})`), "reporting back completes the rat quest");

    // 2) The letter: Old Wang is not at his stall; the note sends you to the river.
    await talk(page, SPOTS.courier);
    check(await page.evaluate(variable(V.mail)) === 1, "the courier hands over the letter");

    // Progress survives a relaunch (saved to the backend, no save command).
    await until(() => page.evaluate(savedVariable(V.mail)).then((v) => v === 1), 15000, "letter progress saved");
    await page.navigate(url);
    await page.waitFor(IN_WORLD, 90000, "reach the world again");
    await page.waitFor(`${variable(V.mail)} === 1 && ${variable(V.rat)} === 2`, 15000, "quest progress restored");
    await enterVillage(page);
    out.relaunch = { mail: await page.evaluate(variable(V.mail)), ratDone: await page.evaluate(`$gameSwitches.value(${SW.rat})`) };
    check(out.relaunch.ratDone, "finished quests stay finished");

    await talk(page, SPOTS.stall);
    await talk(page, SPOTS.wang);
    check(await page.evaluate(variable(V.mail)) === 2, "Old Wang gets the letter");
    await talk(page, SPOTS.courier);
    check(await page.evaluate(`$gameSwitches.value(${SW.mail})`), "reporting back completes the delivery");

    // 3) The cabbages: three clues, then name the culprit.
    await talk(page, SPOTS.farmer);
    check(await page.evaluate(variable(V.cabbage)) === 1, "the farmer asks for help");
    await talk(page, SPOTS.farmer); // no clues yet: just a reminder, no question
    await talk(page, SPOTS.hole);
    await talk(page, SPOTS.hole); // the same clue twice does not count twice
    await talk(page, SPOTS.door);
    check(await page.evaluate(variable(V.clues)) === 3, "two clues found");
    await talk(page, SPOTS.bowls);
    check(await page.evaluate(variable(V.clues)) === 7, "all three clues found");
    await talk(page, SPOTS.farmer, [0]); // the scarecrow: wrong, nothing happens
    check(!(await page.evaluate(`$gameSwitches.value(${SW.cabbage})`)), "a wrong guess does not solve the case");
    await talk(page, SPOTS.farmer, [2]);
    check(await page.evaluate(`$gameSwitches.value(${SW.cabbage})`), "naming the farmer solves the case");

    // 4) The boss wakes up once the three are done; three rounds, then the pipe is yours.
    await page.waitFor(`$gameSwitches.value(${SW.bossReady}) && $gameMap.event(${SPOTS.boss.id})._pageIndex === 1`, 10000, "the boss appears");
    // The card only stays for 6 s and the ending still has lines to read, so note every card shown.
    await page.evaluate(`(() => {
      window.__souvenirCards = [];
      new MutationObserver(() => {
        const card = ExploreRooms.snapshot().souvenirToast;
        if (card && window.__souvenirCards[window.__souvenirCards.length - 1] !== card) window.__souvenirCards.push(card);
      }).observe(document.body, { subtree: true, childList: true, attributes: true, characterData: true });
    })(); 0`);
    out.boss = [];
    await talk(page, SPOTS.boss, [1, 0, 0, 2, 0], out.boss); // a wrong answer repeats the round
    check(out.boss[0].split(" -> ")[0] === out.boss[1].split(" -> ")[0], "a wrong answer repeats the round");
    check(await page.evaluate(`$gameSwitches.value(${SW.bossDone})`), "the boss goes back to sleep");
    await shot("chapter1-souvenir.png");
    await page.waitFor(`window.__souvenirCards.includes('${PIPE}')`, 15000, "the metal pipe card shows up");
    out.cards = await page.evaluate("window.__souvenirCards");
    check(out.cards.length === 1, "one card, once");

    // Beating the boss rolls straight into the chapter 2 teaser in the village: read it through and let
    // it save, or the relaunch below plays it again on the way into the village.
    await until(async () => {
      if (await page.evaluate("$gameMessage.isBusy() && !$gameMessage.isChoice()")) await pressOk(page);
      return page.evaluate(`${variable(V_CH2_MAIN)} === 1 && !$gameMap.isEventRunning()`);
    }, 30000, "the chapter 2 teaser plays");
    await until(() => page.evaluate(savedVariable(V_CH2_MAIN)).then((v) => v === 1), 15000, "the teaser is saved");

    out.completed = await page.evaluate(quests);
    check(["vill_boss", "vill_cabbage", "vill_delivery", "vill_rat"].every((q) => out.completed.includes(q)), "all four quests are done on the backend");
    const st = await state();
    out.souvenirs = st.souvenirs;
    check(st.souvenirs.includes(PIPE), "the backend gave the metal pipe");

    // The new lines follow the player's language.
    await post("/__test/set-locale/en");
    await page.navigate(url);
    await page.waitFor(IN_WORLD, 90000, "reach the world in English");
    await enterVillage(page);
    const [x, y] = SPOTS.stall.at;
    await page.evaluate(`$gamePlayer.locate(${x}, ${y}); $gamePlayer.setDirection(${SPOTS.stall.dir}); 0`);
    await page.waitFor("$gamePlayer.canMove() && !SceneManager._scene.isBusy()", 5000, "ready to read the stall note");
    await pressOk(page);
    await page.waitFor("$gameMessage.hasText()", 5000, "the stall note");
    out.english = await page.evaluate("$gameMessage.allText()");
    check(out.english.startsWith("\"Old Wang's Fruit Stall\""), "the stall note is translated");
    await shot("chapter1-english.png");
    return out;
  } finally {
    stopBackend();
  }
};
