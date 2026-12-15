// The story guide (ExploreGuide.js): the goal box in the top-left, "!" over whoever you should talk to next,
// "▼" over the exit when they are on another map, and arrows at the screen edge for marks that are off screen.
// Walks the chapter 1 and chapter 2 states by setting switches and variables (dev mode, no server sync of
// the quest switches) and checks what is marked on each map. Also: the two village doors that had drifted
// into the black area are back on their houses and stay locked, and the innkeeper points the way.
//
//   SMOKE_SHOTS=<folder>   also save screenshots of the inn, the village and the meadow with the guide
import path from "node:path";
import { startBackend, stopBackend, gameUrl, check, pressOk, IN_WORLD, ON_MAP } from "../harness.mjs";

const MAP = { meadow: 10, village: 11, inn: 12, studio: 15 };
const ENTRY = { 10: [14, 27], 11: [13, 27], 12: [5, 11], 15: [6, 9] };
const SW = { intro: 4, rat: 11, delivery: 12, cabbage: 13, bossReady: 14, boss: 15, band: 21, temple: 22, number: 23, laugh: 24, cats: 25, ready: 27 };
const V = { rat: 13, delivery: 14, cabbage: 15, clues: 16, main: 18, band: 19, merit: 21, cats: 23 };
// The events the guide marks, by the name they have on the map (the plugin refers to them by number).
const NAMES = {
  chief: "村長(鼠患)", courier: "快遞員(送信)", cabbageFarmer: "菜農(高麗菜)", boss: "boss", ratBarrel: "木桶(老鼠)",
  wang: "老王", stall: "老王的攤子", board: "C2:board", littleCourier: "C2:courier", guitarist: "C2:guitarist",
  vocalist: "C2:vocalist", bassist: "C2:bassist", drummer: "C2:drummer", laughFarmer: "C2:farmer", abbot: "C2:monk",
  scholar: "C2:scholar", tentDoor: "C2:tent_door", craftsman: "C2:craftsman",
};

const settled = `${ON_MAP} && !$gamePlayer.isTransferring() && !$gameMap.isEventRunning()`;
const G = "ExploreGuide.state()";

async function setState(page, switches = {}, variables = {}) {
  const js = [
    ...Object.entries(switches).map(([id, value]) => `$gameSwitches.setValue(${id}, ${value});`),
    ...Object.entries(variables).map(([id, value]) => `$gameVariables.setValue(${id}, ${value});`),
  ].join(" ");
  await page.evaluate(`${js} 0`);
}

async function go(page, map, at = ENTRY[map]) {
  await page.evaluate(`$gamePlayer.reserveTransfer(${map}, ${at[0]}, ${at[1]}, 2, 0); 0`);
  await page.waitFor(`$gameMap.mapId() === ${map} && ${settled}`, 30000, `map ${map}`);
  // The map name shows in the top-left first; the goal box waits for it to fade.
  await page.waitFor(`!$gameMap.displayName() || SceneManager._scene._mapNameWindow.contentsOpacity === 0`, 10000, "map name fades");
}

async function guide(page) {
  await page.sleep(250);
  return page.evaluate(G);
}

const ids = (g) => g.marks.map((mark) => mark.id).sort((a, b) => a - b);
const has = (g, ...wanted) => wanted.every((id) => g.marks.some((mark) => mark.id === id));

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
    const backend = await startBackend();
    await page.navigate(gameUrl(backend.build));
    await page.waitFor(IN_WORLD, 90000, "reach the world");

    // The plugin's event numbers still point at the right events.
    const targets = await page.evaluate("ExploreGuide.targets().targets");
    out.wrongTargets = [];
    for (const key of Object.keys(targets)) {
      if (!NAMES[key]) out.wrongTargets.push(`${key}: not checked`);
    }
    for (const map of [MAP.meadow, MAP.village, MAP.inn, MAP.studio]) {
      await go(page, map);
      for (const [key, [targetMap, id]] of Object.entries(targets)) {
        if (targetMap !== map) continue;
        const name = await page.evaluate(`($gameMap.event(${id}) && $gameMap.event(${id}).event().name) || null`);
        if (name !== NAMES[key]) out.wrongTargets.push(`${key}: event ${id} on map ${map} is ${name}`);
      }
    }
    check(out.wrongTargets.length === 0, "the guide's event numbers match the maps: " + out.wrongTargets.join("; "));

    // Before the prologue is over there is no guide.
    await setState(page, { [SW.intro]: false });
    await go(page, MAP.inn);
    out.beforeIntro = await guide(page);
    check(out.beforeIntro.title === null && !out.beforeIntro.panelVisible && out.beforeIntro.marks.length === 0, "no guide before the prologue");

    // Chapter 1, just woke up in the inn: the goal box opens by itself and the inn door is marked.
    await setState(page, { [SW.intro]: true });
    out.inn = await guide(page);
    check(/幫村民解決麻煩（0／3）/.test(out.inn.title) && out.inn.panelVisible && out.inn.expanded, "chapter 1 goal shows, opened");
    check(out.inn.steps.length === 3 && out.inn.steps.every((s) => !s.done), "three village troubles listed");
    check(JSON.stringify(out.inn.marks.map((m) => [m.id, m.kind])) === JSON.stringify([[5, "exit"]]), "the inn's door is marked");
    const panelBox = await page.evaluate(`(() => { const r = document.getElementById('explore-guide').getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; })()`);
    check(panelBox[0] < 40 && panelBox[1] < 40 && panelBox[2] > 80, "the goal box sits in the top-left corner");
    await shot("guide-inn.png");
    // Clicking the box folds it and does not walk the player there.
    await clickElement(page, "#explore-guide");
    await page.sleep(200);
    out.folded = await page.evaluate(`({ expanded: ${G}.expanded, walking: $gameTemp.isDestinationValid() })`);
    check(!out.folded.expanded && !out.folded.walking, "clicking the goal box folds it without moving the player");
    await clickElement(page, "#explore-guide");
    await page.sleep(200);
    check(await page.evaluate(`${G}.expanded`), "clicking again opens it");
    // The innkeeper points the way, and says so when you wake up too.
    out.innkeeper = await page.evaluate(`({
      talk: $gameMap.event(6).list().filter(c => c.code === 401).map(c => c.parameters[0]).join(''),
      wake: $gameMap.event(8).event().pages[0].list.filter(c => c.code === 401).map(c => c.parameters[0]).join(''),
    })`);
    check(out.innkeeper.talk.includes("廣場") && out.innkeeper.wake.includes("出去走走"), "the innkeeper says where to go");
    // While someone is talking the marks are hidden.
    await page.evaluate("$gameMap.event(6).start(); 0");
    await page.waitFor("$gameMessage.isBusy()", 10000, "the innkeeper talks");
    await page.sleep(200);
    out.duringTalk = await page.evaluate(G);
    check(out.duringTalk.marks.length === 0, "no marks while an event runs");
    for (let i = 0; i < 10 && (await page.evaluate("$gameMap.isEventRunning()")); i++) {
      await pressOk(page);
      await page.sleep(400);
    }
    await page.waitFor(settled, 10000, "the innkeeper is done");

    // Out in the village: the three people with troubles are marked.
    await go(page, MAP.village, [23, 23]);
    out.village = await guide(page);
    check(has(out.village, 19, 20, 21) && out.village.marks.every((m) => m.kind === "talk"), "chief, courier and farmer are marked");
    await shot("guide-village.png");
    // From the top-right corner they are off screen: arrows point at them.
    await go(page, MAP.village, [25, 6]);
    out.corner = await guide(page);
    check(out.corner.arrows >= 1 && out.corner.marks.some((m) => !m.onScreen), "arrows point at marks off screen");
    // The two doors up here are on their houses again, and locked.
    out.doors = await page.evaluate("[13, 16].map(id => { const e = $gameMap.event(id); return [id, e.x, e.y, e.characterName()]; })");
    check(JSON.stringify(out.doors) === JSON.stringify([[13, 20, 14, "!Door1"], [16, 23, 4, "!Door1"]]), "the top doors are back on their houses");
    await shot("guide-village-doors.png");
    for (const id of [13, 16]) {
      await page.evaluate(`$gameMap.event(${id}).start(); 0`);
      await page.sleep(1500);
      const after = await page.evaluate("({ map: $gameMap.mapId(), moving: $gamePlayer.isTransferring(), running: $gameMap.isEventRunning() })");
      check(after.map === MAP.village && !after.moving && !after.running, `door ${id} stays locked`);
    }

    // Each step moves the mark to the next person.
    await go(page, MAP.village, [13, 27]);
    await setState(page, {}, { [V.rat]: 1 });
    out.rat1 = ids(await guide(page));
    check(out.rat1.includes(23) && !out.rat1.includes(19), "after taking the rat job the barrel is marked");
    await setState(page, {}, { [V.rat]: 2 });
    check(has(await guide(page), 19), "found the rat: back to the chief");
    await setState(page, { [SW.rat]: true });
    out.ratDone = await guide(page);
    check(/（1／3）/.test(out.ratDone.title) && out.ratDone.steps[0].done && !has(out.ratDone, 19, 23), "the rat job is done");
    await setState(page, {}, { [V.delivery]: 1 });
    check(has(await guide(page), 24, 25), "the letter: the stall and Old Wang are marked");
    await setState(page, {}, { [V.cabbage]: 1, [V.clues]: 3 });
    out.clues = await guide(page);
    check(!has(out.clues, 21) && /2／3/.test(out.clues.steps[2].text), "looking for clues: nothing marked, 2/3");
    await setState(page, {}, { [V.clues]: 7 });
    check(has(await guide(page), 21), "all clues: back to the farmer");
    await setState(page, { [SW.delivery]: true, [SW.cabbage]: true, [SW.bossReady]: true });
    out.boss = await guide(page);
    check(/大魔王/.test(out.boss.title) && ids(out.boss).join() === "22", "the demon lord is marked");

    // Chapter 2 starts in the village (its opening plays as you walk in); from the inn the door is marked.
    await go(page, MAP.inn);
    await setState(page, { [SW.boss]: true, [SW.bossReady]: false }, { [V.main]: 0 });
    out.ch2Start = await guide(page);
    check(/新消息/.test(out.ch2Start.title) && ids(out.ch2Start).join() === "5", "chapter 2: back to the village");
    await setState(page, {}, { [V.main]: 1 });
    await go(page, MAP.village);
    check(has(await guide(page), 29, 32), "the board and the little courier are marked");
    await setState(page, {}, { [V.main]: 2 });
    out.toMeadow = await guide(page);
    check(JSON.stringify(out.toMeadow.marks.map((m) => [m.id, m.kind])) === JSON.stringify([[32, "talk"]]), "the little courier takes you to the meadow");
    await go(page, MAP.meadow);
    out.tent = await guide(page);
    check(JSON.stringify(out.tent.marks.map((m) => [m.id, m.kind])) === JSON.stringify([[4, "exit"]]), "the tent door is marked");
    await go(page, MAP.studio);
    check(ids(await guide(page)).join() === "2", "the remixer is marked in the tent");

    // The five samples.
    await setState(page, {}, { [V.main]: 3, [V.band]: 0, [V.merit]: 50 });
    await go(page, MAP.meadow);
    out.meadow = await guide(page);
    check(/素材（0／5）/.test(out.meadow.title) && has(out.meadow, 8, 21, 23), "laugh farmer, abbot and prover are marked");
    check(out.meadow.steps.some((s) => /50／108/.test(s.text)), "the wooden fish shows the merit count");
    await shot("guide-meadow.png");
    await go(page, MAP.village);
    out.villageSamples = await guide(page);
    check(JSON.stringify(out.villageSamples.marks.map((m) => [m.id, m.kind])) === JSON.stringify([[12, "exit"], [32, "talk"]]), "from the village: the inn door and the little courier");
    for (const [band, map, id] of [[1, MAP.village, 37], [2, MAP.inn, 12], [3, MAP.village, 36], [4, MAP.inn, 9]]) {
      await setState(page, {}, { [V.band]: band });
      await go(page, map);
      check(has(await guide(page), id), `band step ${band}: event ${id} is marked`);
    }
    await setState(page, { [SW.band]: true, [SW.temple]: true, [SW.number]: true, [SW.laugh]: true, [SW.cats]: true });
    await go(page, MAP.meadow); // the ready switch is worked out when you enter a story map
    out.ready = await guide(page);
    check(/湊齊/.test(out.ready.title) && ids(out.ready).join() === "4", "all samples: back to the tent");

    // English.
    await page.evaluate("ExploreI18n.setLocale('en'); 0");
    await page.waitFor(`/^Chapter 2/.test(${G}.title || '')`, 10000, "the goal in English");
    out.english = (await page.evaluate(G)).title;
    await page.evaluate("ExploreI18n.setLocale('zh-TW'); 0");

    // After the premiere the guide goes away.
    await setState(page, {}, { [V.main]: 5 });
    out.done = await guide(page);
    check(out.done.title === null && !out.done.panelVisible && out.done.marks.length === 0, "no guide after chapter 2");
    check(await page.evaluate("document.getElementById('explore-guide').style.display") === "none", "the goal box is hidden");
    return out;
  } finally {
    stopBackend();
  }
};
