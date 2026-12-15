// Chapter 2 (the remix premiere on the Great Meadow) can be played to the end with real input, starting
// right after chapter 1: the opening in the village, the courier to the meadow, meeting the remixer in the
// tent, the five samples (the band that keeps breaking up, the wooden fish, the number puzzles, laughing the
// grass back, the three cats), the premiere with its danmaku and credits, and the laptop souvenir. Along
// the way: line cards and the album in the chat bar, press F at the tombstone, the soft wall into the
// backrooms, the Konami code at the statue, progress surviving a relaunch, and the English text.
//
//   SMOKE_SHOTS=<folder>   also save screenshots of the meadow, the premiere and the line-card album
import path from "node:path";
import {
  startBackend, stopBackend, state, until, gameUrl, check, installFakeDiscordSdk, pressOk, holdKey, post,
  IN_WORLD, ON_MAP,
} from "../harness.mjs";

const MAP = { meadow: 10, village: 11, inn: 12, studio: 15, backrooms: 16 };
// Where you arrive on each map: every spot you talk from has to be reachable on foot from here.
const ENTRY = { 10: [14, 27], 11: [13, 27], 12: [5, 11], 15: [6, 9], 16: [12, 16] };
const LAPTOP = "souvenir_remix_laptop";
const CHAPTER_1 = ["vill_rat", "vill_delivery", "vill_cabbage", "vill_boss"];
const SAMPLES = ["ch2_band", "ch2_temple", "ch2_number", "ch2_laugh", "ch2_cats"];
const V = { main: 18, band: 19, cards: 20, merit: 21, number: 22, cats: 23, laugh: 24, misc: 25, remix: 27 };
const SW = { band: 21, temple: 22, number: 23, laugh: 24, cats: 25, finale: 26, ready: 27 };

const variable = (id) => `$gameVariables.value(${id})`;
const sw = (id) => `$gameSwitches.value(${id})`;
const remix = (key) => `ExploreRemix.snapshot().${key}`;
const busy = `($gameMap.isEventRunning() || $gamePlayer.isTransferring() || !(${ON_MAP}) || SceneManager._scene.isBusy())`;
const quests = "DiscordExploreBridge.request('/api/explore/quests').then(d => d.completed)";
const savedVariable = (id) => `DiscordExploreBridge.request('/api/explore/me/save-data').then(d => (d.variables || {})['${id}'])`;
const metric = (st, name, dim) => st.metrics.filter(([m, d]) => m === name && d === dim).reduce((sum, row) => sum + row[3], 0);

/** Tiles the player can walk to from (sx, sy) on the current map (events with normal priority block). */
const reachableFrom = ([sx, sy]) => `(() => {
  const seen = new Set(['${sx},${sy}']); const queue = [[${sx}, ${sy}]];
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

/** A tile next to the event (or across a counter) that you can walk to, and which way to face from there. */
async function spotFor(page, name) {
  const mapId = await page.evaluate("$gameMap.mapId()");
  const reachable = new Set(await page.evaluate(reachableFrom(ENTRY[mapId])));
  const found = await page.evaluate(`(() => {
    const e = $gameMap.events().find((e) => e.event().name === ${JSON.stringify(name)});
    return e ? [e.eventId(), e.x, e.y] : null;
  })()`);
  if (!found) throw new Error(`no event ${name} on map ${mapId}`);
  const [id, x, y] = found;
  for (const [dx, dy, dir] of [[0, 1, 8], [-1, 0, 6], [1, 0, 4], [0, -1, 2]]) {
    if (reachable.has(`${x + dx},${y + dy}`)) return { id, name, at: [x + dx, y + dy], dir };
  }
  for (const [dx, dy, dir] of [[0, 2, 8], [-2, 0, 6], [2, 0, 4], [0, -2, 2]]) {
    const counter = await page.evaluate(`$gameMap.isCounter(${x + dx / 2}, ${y + dy / 2})`);
    if (counter && reachable.has(`${x + dx},${y + dy}`)) return { id, name, at: [x + dx, y + dy], dir };
  }
  throw new Error(`${name} cannot be reached on foot on map ${mapId}`);
}

/**
 * Keep the story going until nothing runs for a moment (autoruns after a transfer included): confirm
 * messages and answer each choice window with the next index from `pending`.
 */
async function drive(page, label, pending = [], asked = [], onTick = null) {
  const started = Date.now();
  let idle = 0;
  while (idle < 3) {
    if (Date.now() - started > 120000) throw new Error(`${label} did not finish`);
    if (onTick) await onTick();
    if (!(await page.evaluate(busy))) {
      idle++;
      await page.sleep(150);
      continue;
    }
    idle = 0;
    const choices = await page.evaluate(
      "(w => w && w.isOpen() && w.active ? $gameMessage.choices() : null)(SceneManager._scene._choiceListWindow)");
    if (choices) {
      if (!pending.length) throw new Error(`${label} asked an unexpected question: ${choices.join(" / ")}`);
      const pick = pending.shift();
      asked.push(`${choices[0]} -> ${choices[pick]}`);
      await page.evaluate(`SceneManager._scene._choiceListWindow.select(${pick}); 0`);
      await pressOk(page);
      await page.waitFor("!SceneManager._scene._choiceListWindow.active", 5000, `answer to ${label} taken`);
    } else if (await page.evaluate("$gameMessage.isBusy() && !$gameMessage.isChoice()")) {
      // a message followed by choices opens its choice window by itself: Enter pressed while the window
      // opens would pick the default answer, so only confirm messages without choices
      await pressOk(page);
    }
    await page.sleep(250);
  }
  check(pending.length === 0, `${label} asked fewer questions than expected`);
}

/** Stand next to an event, face it, press Enter and play the conversation through. */
async function talk(page, name, answers = [], asked = [], onTick = null) {
  const spot = await spotFor(page, name);
  await page.evaluate(`$gamePlayer.locate(${spot.at[0]}, ${spot.at[1]}); $gamePlayer.setDirection(${spot.dir}); 0`);
  await page.waitFor("$gamePlayer.canMove() && !SceneManager._scene.isBusy()", 5000, `ready to talk to ${name}`);
  await pressOk(page);
  await page.waitFor("$gameMap.isEventRunning()", 5000, `${name} starts`);
  await drive(page, name, [...answers], asked, onTick);
  return spot;
}

/** Stand on (x, y) and walk one step with an arrow key (through a door or onto an exit). */
async function step(page, [x, y], key, toMap) {
  const dir = { ArrowDown: 2, ArrowLeft: 4, ArrowRight: 6, ArrowUp: 8 }[key];
  await page.evaluate(`$gamePlayer.locate(${x}, ${y}); $gamePlayer.setDirection(${dir}); 0`);
  await page.waitFor("$gamePlayer.canMove() && !SceneManager._scene.isBusy()", 5000, `ready to walk from ${x},${y}`);
  await holdKey(page, key, 120);
  await page.waitFor(`$gameMap.mapId() === ${toMap}`, 15000, `arrive on map ${toMap}`);
  await drive(page, `arriving on map ${toMap}`);
}

async function tapKey(page, key, code, keyCode) {
  const event = { key, code, windowsVirtualKeyCode: keyCode, nativeVirtualKeyCode: keyCode };
  await page.send("Input.dispatchKeyEvent", { type: "keyDown", ...event });
  await page.sleep(60);
  await page.send("Input.dispatchKeyEvent", { type: "keyUp", ...event });
}

async function clickElement(page, selector) {
  const at = await page.evaluate(`(() => {
    const r = document.querySelector(${JSON.stringify(selector)}).getBoundingClientRect();
    return [r.left + r.width / 2, r.top + r.height / 2];
  })()`);
  for (const type of ["mousePressed", "mouseReleased"]) {
    await page.send("Input.dispatchMouseEvent", { type, x: at[0], y: at[1], button: "left", clickCount: 1 });
  }
}

export default async (page) => {
  const out = {};
  const shot = async (name) => {
    if (process.env.SMOKE_SHOTS) await page.screenshot(path.join(process.env.SMOKE_SHOTS, name));
  };
  try {
    const boot = await startBackend();
    await post(`/__test/quests-done/${CHAPTER_1.join(",")}`);
    const url = gameUrl(boot.build, "instance_id=smoke&frame_id=smoke&platform=desktop");
    await installFakeDiscordSdk(page);
    await page.navigate(url);
    await page.waitFor(IN_WORLD, 90000, "reach the world");

    // 1) The village after chapter 1: the sounds are mixed up, a poster appears, the courier runs you out.
    await page.evaluate(`$gamePlayer.reserveTransfer(${MAP.village}, 13, 27, 8, 0); 0`);
    await page.waitFor(`$gameMap.mapId() === ${MAP.village}`, 30000, "village");
    await page.waitFor(sw(15), 15000, "chapter 1 counts as finished");
    check(!(await page.evaluate(sw(SW.ready))), "the premiere is not ready yet");
    await page.waitFor("$gameMap.isEventRunning()", 10000, "the opening starts");
    await drive(page, "the opening");
    check(await page.evaluate(variable(V.main)) === 1, "the opening plays once after chapter 1");
    const reachable = new Set(await page.evaluate(reachableFrom(ENTRY[MAP.village])));
    out.villageUnreachable = [];
    for (const name of ["C2:board", "C2:courier", "C2:bear", "C2:bucket", "C2:qin", "C2:guitarist", "C2:vocalist", "C2:uncle", "C2:statue", "C2:cat3"]) {
      try { await spotFor(page, name); } catch { out.villageUnreachable.push(name); }
    }
    check(out.villageUnreachable.length === 0 && reachable.size > 100, "every chapter 2 villager is reachable: " + out.villageUnreachable.join(", "));
    await talk(page, "C2:board");
    await talk(page, "C2:ka1");
    check(await page.evaluate(`ExploreRemix.hasCard("ka")`), "the villagers saving their spot give a card");
    // The bear only takes off its head for the ice water.
    out.bear = [];
    await talk(page, "C2:bear", [1], out.bear);
    check(!(await page.evaluate(`ExploreRemix.hasCard("nobody_inside")`)), "the bear keeps its head on without water");
    await talk(page, "C2:bucket", [0]);
    await talk(page, "C2:bear");
    check(await page.evaluate(`ExploreRemix.hasCard("nobody_inside")`), "the ice water makes the person inside talk");
    await talk(page, "C2:courier", [0]);
    await page.waitFor(`$gameMap.mapId() === ${MAP.meadow}`, 15000, "the courier runs you to the meadow");
    await drive(page, "the meadow intro");
    check(await page.evaluate(variable(V.main)) === 2, "arriving on the meadow moves the story on");
    out.meadowUnreachable = [];
    for (const name of ["C2:tent_door", "C2:farmer", "C2:monk", "C2:woodfish", "C2:scholar", "C2:senpai", "C2:tea", "C2:sisyphus", "C2:tomb", "C2:shanhai", "C2:mushroom", "C2:truck", "C2:flag", "C2:cat1", "C2:cat2", "C2:softwall"]) {
      try { await spotFor(page, name); } catch { out.meadowUnreachable.push(name); }
    }
    check(out.meadowUnreachable.length === 0, "every meadow spot is reachable: " + out.meadowUnreachable.join(", "));
    await shot("chapter2-meadow.png");

    // 2) The remixer in the tent asks you to ask the owners of five samples.
    await step(page, [14, 7], "ArrowUp", MAP.studio);
    await talk(page, "C2:craftsman", [0, 0, 0]);
    check(await page.evaluate(variable(V.main)) === 3, "meeting the remixer starts the five samples");
    await step(page, [6, 9], "ArrowDown", MAP.meadow);

    // 3) Laughter: jokes, a fake laugh and laughing in the chat grow the grass back; other words do not.
    await talk(page, "C2:farmer", [0]);
    await talk(page, "C2:farmer", [1]);
    check(await page.evaluate(variable(V.laugh)) === 2, "a joke and a fake laugh grow two tufts");
    await page.evaluate("DiscordExploreBridge.sendChat('see you tomorrow'); 0");
    await page.sleep(1600);
    check(await page.evaluate(variable(V.laugh)) === 2, "a chat message without laughing grows nothing");
    await page.evaluate("DiscordExploreBridge.sendChat('www'); 0");
    await page.waitFor(`${variable(V.laugh)} === 3`, 10000, "laughing in the chat grows a tuft");
    out.grassTiles = await page.evaluate("$gameMap.events().filter((e) => e.event().name === 'C2:grass' && e.tileId() !== e.event().pages[0].image.tileId).length");
    check(out.grassTiles === 3, "three tufts are green on the map");
    await talk(page, "C2:farmer", [0]);
    await talk(page, "C2:farmer", [0]);
    await talk(page, "C2:farmer");
    check(await page.evaluate(sw(SW.laugh)), "five tufts finish the laughter sample");

    // 4) The wooden fish: a rushed tap costs merit; 108 calm taps bring the sound back.
    const fish = await spotFor(page, "C2:woodfish");
    await page.evaluate(`$gamePlayer.locate(${fish.at[0]}, ${fish.at[1]}); $gamePlayer.setDirection(${fish.dir}); 0`);
    await page.waitFor("$gamePlayer.canMove()", 5000, "ready to tap");
    // tap, and tap again as soon as the fish can be tapped (well within the 0.3 s it wants between taps)
    const tapOnce = async () => {
      const before = await page.evaluate(variable(V.merit));
      await page.waitFor("!$gameMap.isEventRunning() && $gamePlayer.canMove()", 5000, "ready to tap");
      await page.sleep(40); // let the game see the last Enter come up, or the next press is not a new press
      await pressOk(page);
      await page.waitFor(`${variable(V.merit)} !== ${before}`, 5000, "the tap lands");
      return (await page.evaluate(variable(V.merit))) - before;
    };
    out.rushed = [];
    while (out.rushed.length < 3 && !out.rushed.includes(-1)) {
      await page.sleep(400);
      out.rushed.push(await tapOnce(), await tapOnce());
    }
    check(out.rushed[0] === 1 && out.rushed.includes(-1), "a calm tap adds merit and a rushed one costs merit");
    out.taps = 0;
    while (await page.evaluate(`${variable(V.merit)} < 108`)) {
      if (out.taps++ > 130) throw new Error("the wooden fish never filled up");
      const before = await page.evaluate(variable(V.merit));
      await page.sleep(330);
      await page.waitFor("$gamePlayer.canMove()", 5000, "ready to tap again");
      await pressOk(page);
      await page.waitFor(`${variable(V.merit)} !== ${before}`, 5000, "the tap lands");
      check(await page.evaluate(variable(V.merit)) === before + 1, "a calm tap adds merit");
      await page.sleep(100);
      if (await page.evaluate("$gameMap.isEventRunning()")) await drive(page, "the wooden fish");
    }
    check(await page.evaluate(`ExploreRemix.hasCard("merit")`), "the 108th tap brings the sound back");
    await talk(page, "C2:monk");
    check(await page.evaluate(sw(SW.temple)), "the abbot lends the wooden fish");

    // 5) The number prover and the 24-year-old senpai: a wrong answer stops; three right answers in a row; black tea & roar.
    await talk(page, "C2:senpai", [0, 3]);
    check(await page.evaluate(`ExploreRemix.hasCard("student24")`), "meeting the 24-year-old student gives his card");
    await talk(page, "C2:tea", [0]);
    await talk(page, "C2:tea", [1]);
    check(await page.evaluate(`ExploreRemix.hasCard("black_tea") && ExploreRemix.hasCard("stinky")`), "drinking and sniffing the black tea give cards");
    out.number = [];
    await talk(page, "C2:scholar", [0, 0], out.number);
    check(await page.evaluate(variable(V.number)) === 0 && !(await page.evaluate(sw(SW.number))), "a wrong answer does not count");
    await talk(page, "C2:scholar", [1, 1, 2, 0], out.number);
    check(await page.evaluate(sw(SW.number)), "three proofs finish the number sample");
    await talk(page, "C2:senpai", [1, 3]);
    check(await page.evaluate(`ExploreRemix.hasCard("yarimasune") && ExploreRemix.hasCard("ahhh")`), "the senpai lends his roar after the proofs");
    await talk(page, "C2:shanhai", [4, 5]);

    // 6) The boulder pusher gives a pebble; two of the three cats live on the meadow.
    await talk(page, "C2:sisyphus", [0]);
    check(await page.evaluate(`(${variable(V.misc)} & 1) !== 0`), "helping push gives the hardworking stone");
    await talk(page, "C2:cat1");
    await talk(page, "C2:cat2");
    check(await page.evaluate(variable(V.cats)) === 3, "two cats remember their voices");

    // 7) Press F: the first time counts you, the F key on the tombstone again does not.
    await talk(page, "C2:tomb", [0]);
    await page.waitFor(`${remix("respects")} === 1`, 10000, "the first respects are counted");
    await page.waitFor(`!$gameMap.isEventRunning()`, 5000, "the tombstone is quiet");
    await tapKey(page, "f", "KeyF", 70);
    await until(async () => metric(await state(), "respects", "again") === 1, 10000, "pressing F again");
    const afterF = await state();
    out.respects = { first: metric(afterF, "respects", "first"), again: metric(afterF, "respects", "again") };
    check(out.respects.first === 1 && await page.evaluate(remix("respects")) === 1, "one person counted once");

    // 8) The soft wall: bump into it five times and you clip into the backrooms; the EXIT brings you back.
    await page.evaluate("$gamePlayer.locate(2, 13); $gamePlayer.setDirection(4); 0");
    const bumpWall = async () => {
      await page.waitFor("$gamePlayer.canMove() && !SceneManager._scene.isBusy()", 5000, "ready to bump");
      await holdKey(page, "ArrowLeft", 50);
      await page.sleep(400);
      if (await page.evaluate("$gameMap.isEventRunning()")) await drive(page, "the soft wall");
    };
    for (let i = 0; i < 4; i++) await bumpWall();
    out.bumps = await page.evaluate(remix("bumps"));
    check(out.bumps === 4 && await page.evaluate(`$gameMap.mapId() === ${MAP.meadow}`), "four bumps are not enough");
    await bumpWall();
    await page.waitFor(`$gameMap.mapId() === ${MAP.backrooms}`, 15000, "clip into the backrooms");
    await drive(page, "the backrooms intro");
    out.backrooms = [];
    await talk(page, "C2:old_npc", [1], out.backrooms);
    await talk(page, "C2:lorem");
    await talk(page, "C2:draft_note");
    await talk(page, "C2:exit_door", [0]);
    await page.waitFor(`$gameMap.mapId() === ${MAP.meadow}`, 15000, "the EXIT goes back to the meadow");
    check(await page.evaluate(`ExploreRemix.hasCard("noclip") && ExploreRemix.hasCard("lorem")`), "the backrooms give their cards");

    // 9) Back to the village: the last cat, then the band (vocalist, drummer, guitarist, then the show).
    await step(page, [14, 28], "ArrowDown", MAP.village);
    await talk(page, "C2:cat3");
    check(await page.evaluate(sw(SW.cats)), "three cats finish the cat sample");
    await step(page, [23, 23], "ArrowUp", MAP.inn);
    await talk(page, "C2:inn_tea");
    await talk(page, "C2:bassist", [0, 0]);
    check(await page.evaluate(variable(V.band)) === 1, "the bassist asks you to bring the band back");
    await step(page, [5, 11], "ArrowDown", MAP.village);
    await talk(page, "C2:vocalist", [0, 0]);
    check(await page.evaluate(variable(V.band)) === 2, "the stone brings the vocalist back");
    await step(page, [23, 23], "ArrowUp", MAP.inn);
    await talk(page, "C2:drummer", [0]);
    check(await page.evaluate(variable(V.band)) === 3, "the drummer goes back for the vocalist");
    await step(page, [5, 11], "ArrowDown", MAP.village);
    await talk(page, "C2:guitarist");
    check(await page.evaluate(variable(V.band)) === 4, "the guitarist goes back last");
    await step(page, [23, 23], "ArrowUp", MAP.inn);
    out.band = [];
    await talk(page, "C2:bassist", [1, 0], out.band); // "that song" breaks the band up and asks again
    check(out.band.length === 2 && out.band[0].split(" -> ")[0] === out.band[1].split(" -> ")[0], "that song breaks the band up and you choose again");
    check(await page.evaluate(sw(SW.band)), "the new song finishes the band sample");
    await page.waitFor(sw(SW.ready), 10000, "all five samples make the premiere ready");

    // 10) The premiere: pick a sample for each part; danmaku, credits, then the laptop souvenir.
    await step(page, [5, 11], "ArrowDown", MAP.village);
    await talk(page, "C2:courier", [0]);
    await page.waitFor(`$gameMap.mapId() === ${MAP.meadow}`, 15000, "back to the meadow");
    await drive(page, "back on the meadow");
    await step(page, [14, 7], "ArrowUp", MAP.studio);
    await page.evaluate(`(() => {
      window.__souvenirCards = [];
      new MutationObserver(() => {
        const card = ExploreRooms.snapshot().souvenirToast;
        if (card && window.__souvenirCards[window.__souvenirCards.length - 1] !== card) window.__souvenirCards.push(card);
      }).observe(document.body, { subtree: true, childList: true, attributes: true, characterData: true });
    })(); 0`);
    out.premiere = [];
    let premiereShot = false;
    await talk(page, "C2:craftsman", [3, 1, 2, 4], out.premiere, async () => {
      if (!premiereShot && await page.evaluate(`${remix("danmakuShown")} >= 9`)) {
        premiereShot = true;
        await shot("chapter2-premiere.png");
      }
    });
    out.slots = await page.evaluate(remix("lastPremiere"));
    out.danmaku = await page.evaluate(remix("danmakuShown"));
    check(out.premiere.length === 4 && out.slots && out.slots.slots.join() === "laugh,temple,number,cats", "your four picks are what plays");
    check(out.danmaku >= 20, "the crowd comments during the premiere");
    check(await page.evaluate(`${variable(V.main)} === 5 && ${sw(SW.finale)}`), "the premiere ends the chapter");
    await page.waitFor(`window.__souvenirCards.includes('${LAPTOP}')`, 15000, "the laptop card shows up");
    out.completed = await page.evaluate(quests);
    check([...SAMPLES, "ch2_finale"].every((q) => out.completed.includes(q)), "all six chapter 2 quests are done on the backend");
    const st = await state();
    out.souvenirs = st.souvenirs;
    check(st.souvenirs.includes(LAPTOP), "the backend gave the laptop");

    // 11) The Konami code at the statue gives a card and does not open the menu on B.
    await page.evaluate(`$gamePlayer.reserveTransfer(${MAP.village}, 13, 25, 8, 0); 0`);
    await page.waitFor(`$gameMap.mapId() === ${MAP.village}`, 15000, "village again");
    await drive(page, "back in the village");
    for (const key of ["ArrowUp", "ArrowUp", "ArrowDown", "ArrowDown", "ArrowLeft", "ArrowRight", "ArrowLeft", "ArrowRight"]) {
      await holdKey(page, key, 50);
      await page.sleep(300);
    }
    check(await page.evaluate(remix("konamiArmed")), "eight arrows arm the code");
    await tapKey(page, "Escape", "Escape", 27);
    await page.sleep(300);
    check(await page.evaluate("SceneManager._scene instanceof Scene_Map && !SceneManager.isSceneChanging()"), "B does not open the menu");
    await pressOk(page);
    await page.waitFor("$gameMap.isEventRunning()", 5000, "A finishes the code");
    await drive(page, "the Konami code");
    check(await page.evaluate(`ExploreRemix.hasCard("konami")`), "the statue gives the Konami card");

    // 12) The album in the chat bar: owned cards are lit; clicking one says it in the chat.
    out.cards = await page.evaluate("ExploreRemix.cardCount()");
    await page.evaluate("document.getElementById('ec-remix-cards').click(); 0");
    await page.waitFor("document.getElementById('explore-remix-album') !== null", 5000, "the album opens");
    out.lit = await page.evaluate("document.querySelectorAll('#explore-remix-album button[data-card]:not([disabled])').length");
    check(out.lit === out.cards && out.cards >= 20, "the album lights every card you own");
    await shot("chapter2-album.png");
    await clickElement(page, '#explore-remix-album button[data-card="grass"]');
    await page.waitFor("document.getElementById('explore-remix-album') === null", 5000, "the album closes after a pick");
    await page.waitFor("document.getElementById('ec-messages').textContent.includes('🎴「草。」')", 10000, "the card is said in the chat");

    // 13) Everything survives a relaunch.
    await until(() => page.evaluate(savedVariable(V.main)).then((v) => v === 5), 15000, "the ending is saved");
    const cardBits = await page.evaluate(variable(V.cards));
    await until(() => page.evaluate(savedVariable(V.cards)).then((v) => v === cardBits), 15000, "the line cards are saved");
    await page.navigate(url);
    await page.waitFor(IN_WORLD, 90000, "reach the world again");
    await page.waitFor(`${variable(V.main)} === 5`, 15000, "the ending is restored");
    out.cardsAfterRelaunch = await page.evaluate("ExploreRemix.cardCount()");
    // quest switches come from the backend when you step onto a story map
    await page.evaluate(`$gamePlayer.reserveTransfer(${MAP.meadow}, 14, 27, 8, 0); 0`);
    await page.waitFor(`$gameMap.mapId() === ${MAP.meadow}`, 15000, "meadow after the relaunch");
    await page.waitFor(`${sw(SW.finale)} && ${sw(SW.laugh)}`, 15000, "finished quests stay finished on the meadow");
    await drive(page, "the meadow after the relaunch");
    out.pipeAfter = [];
    await talk(page, "C2:pipe", [], out.pipeAfter);
    check(out.cardsAfterRelaunch === out.cards, "line cards are restored");
    check(await page.evaluate(`${variable(V.remix)} > 0`), "the premiere edit is restored for replays");

    // 14) The new lines follow the player's language.
    await post("/__test/set-locale/en");
    await page.navigate(url);
    await page.waitFor(IN_WORLD, 90000, "reach the world in English");
    await page.evaluate(`$gamePlayer.reserveTransfer(${MAP.meadow}, 14, 27, 8, 0); 0`);
    await page.waitFor(`$gameMap.mapId() === ${MAP.meadow} && ${sw(SW.finale)}`, 15000, "meadow in English");
    await drive(page, "the meadow in English");
    const sign = await spotFor(page, "C2:venue_sign");
    await page.evaluate(`$gamePlayer.locate(${sign.at[0]}, ${sign.at[1]}); $gamePlayer.setDirection(${sign.dir}); 0`);
    await page.waitFor("$gamePlayer.canMove() && !SceneManager._scene.isBusy()", 5000, "ready to read the venue sign");
    await pressOk(page);
    await page.waitFor("$gameMessage.hasText()", 5000, "the venue sign");
    out.english = await page.evaluate("$gameMessage.allText()");
    check(out.english.startsWith("\"Premiere Venue\""), "the venue sign is translated");
    await drive(page, "the venue sign");
    await page.evaluate("document.getElementById('ec-remix-cards').click(); 0");
    await page.waitFor("document.getElementById('explore-remix-album') !== null", 5000, "the album opens in English");
    out.albumTitle = await page.evaluate("document.querySelector('#explore-remix-album div div').textContent");
    check(out.albumTitle.startsWith("🎴 Line Cards ("), "the album is translated");
    await shot("chapter2-english.png");
    return out;
  } finally {
    stopBackend();
  }
};
