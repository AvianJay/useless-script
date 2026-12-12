// The space's mascot (ExploreMascot.js), with two players: the browser (an admin) and a second
// Socket.IO client inside the mock backend ("peer", an ordinary member).
// A lonely shiba runs over to greet the player -> clicking it opens the card without walking ->
// petting counts once (hearts for everyone), petting again is happy but not counted, double clicks
// are dropped -> the peer's pet shows up in today's list -> the peer cannot change the settings ->
// the admin renames it (banned words filtered) and turns it into a cat -> the space grows a level
// and so does the mascot -> Escape closes the card, the OK key opens it -> hiding it: only admins
// still see it (faded), nobody can pet it -> relaunched as a plain member it is gone, and the
// wandering targets are the same as before (every client works them out alone).
//   SMOKE_SHOTS=<folder>   also save a screenshot of the card
import path from "node:path";
import {
  startBackend, stopBackend, state, post, until, sleep, gameUrl, check, clickCell, pressOk,
  installFakeDiscordSdk, IN_WORLD, ACTIVITY_ORIGIN, GUILDS, ORIGIN,
} from "../harness.mjs";

const HOME = GUILDS.home;
const ME = "4242";
const PEER = "5151";
const SNAP = "ExploreRooms.snapshot()";
const MASCOT = "ExploreMascot.snapshot()";
const HINT = "((SceneManager._scene._hintBarSprite || {})._text || '')";
const click = (selector) => `(() => { const el = document.querySelector('${selector}'); if (!el) return false; el.click(); return true; })()`;
const text = (selector) => `((document.querySelector('${selector}') || {}).textContent || '')`;
const peerEvents = async () => (await fetch(`${ORIGIN}/__test/peer/events`)).json();
const postJson = async (route, body) => {
  const response = await fetch(`${ORIGIN}${route}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  if (!response.ok) throw new Error(`${route} failed with ${response.status}`);
  return response.json();
};
const serverMascot = async () => (await state()).mascot;
// 60 wandering targets from a fixed slot: every client must work out the same cells.
const TARGETS = "Array.from({ length: 60 }, (_, i) => ExploreMascot.targetForSlot(1000000 + i))";
const CARD = `({
  open: ${MASCOT}.card.open,
  shown: (document.getElementById('explore-mascot-shell') || { style: {} }).style.display,
  name: ${text("#em-name")},
  level: ${text("#em-level")},
  mood: ${text("#em-mood")},
  stats: ${text("#em-stats")},
  pet: ${text("#em-pet")},
  petDisabled: !!(document.getElementById('em-pet') || {}).disabled,
  status: ${text("#em-status")},
  note: ${text("#em-note")},
  petters: [...document.querySelectorAll('#em-list [data-petter]')].map((el) => [el.dataset.petter, el.textContent]),
  admin: (document.getElementById('em-admin') || { style: {} }).style.display,
})`;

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

async function pressEscape(page) {
  const key = { key: "Escape", code: "Escape", windowsVirtualKeyCode: 27, nativeVirtualKeyCode: 27 };
  await page.send("Input.dispatchKeyEvent", { type: "keyDown", ...key });
  await sleep(80);
  await page.send("Input.dispatchKeyEvent", { type: "keyUp", ...key });
}

/** Waits until the mascot stands still, then runs `action` on its cell; it wanders, so retry a few times. */
async function whileStill(page, action, opened, label) {
  for (let attempt = 0; attempt < 6; attempt++) {
    const at = await waitValue(page, `(() => { const m = ${MASCOT}; return m.placed && !m.moving && m.path === 0 ? m : null; })()`, 20000, `${label}: the mascot stands still`);
    await action(at);
    try {
      await page.waitFor(opened, 1500, label);
      return at;
    } catch {
      // it started walking between the snapshot and the click
    }
  }
  throw new Error(`${label}: did not happen in 6 tries, each while the mascot stood still`);
}

export default async (page) => {
  const out = {};
  try {
    const boot = await startBackend();
    // Petted three times, the last one four days ago: lonely. One minute short of Lv.2 (30 minutes).
    await postJson("/__test/mascot", { pets_total: 3, last_pet_hours_ago: 100 });
    await post("/__test/growth/29");
    await post("/__test/place-object/sofa/9/5"); // furniture the mascot must walk around
    await installFakeDiscordSdk(page);
    const launch = async () => {
      await page.navigate(gameUrl(boot.build, `instance_id=smoke&frame_id=smoke&platform=desktop&guild_id=${HOME}`, ACTIVITY_ORIGIN));
      await page.waitFor(IN_WORLD, 90000, "left the wait room");
      await until(async () => (await state()).sessions.find((s) => s.user_id === ME && s.guild_id === HOME), 20000, "joined the room");
      await page.waitFor(`$gameMap.mapId() === 2 && ${SNAP}.catalogLoaded && ${SNAP}.guildId === '${HOME}'`, 15000, "space loaded");
    };
    await launch();

    // 1) The mascot comes with the space data and is placed in the room.
    await page.waitFor(`${MASCOT}.placed && ${MASCOT}.visible`, 10000, "the mascot is placed");
    out.loaded = await page.evaluate(`${MASCOT}.data`);
    check(out.loaded.species === "shiba" && out.loaded.mood === "lonely" && out.loaded.level === 1, `a lonely Lv.1 shiba (got ${JSON.stringify(out.loaded)})`);
    check(out.loaded.petsTotal === 3 && out.loaded.canManage && !out.loaded.pettedByMe, "three pets so far, the admin may manage it");
    out.sprite = await waitValue(page, `(() => { const s = ${MASCOT}.sprite; return s && s.label ? s : null; })()`, 3000, "the sprite drew its label");
    check(out.sprite && out.sprite.visible && out.sprite.label === "小柴 Lv.1" && Math.abs(out.sprite.scale - 0.82) < 1e-6, `drawn small with its name (got ${JSON.stringify(out.sprite)})`);
    check(out.loaded.species === "shiba" && (await page.evaluate(`${MASCOT}.characterIndex`)) === 3, "the shiba from Nature.png");
    out.targets = await page.evaluate(TARGETS);
    const furniture = await page.evaluate(`(${JSON.stringify(out.targets)}).filter((c) => !c || ExploreRooms.objectAtCell(c.x, c.y) || !$gameMap.isValid(c.x, c.y)).length`);
    check(furniture === 0, "wandering targets are floor cells, never furniture");
    check(new Set(out.targets.map((c) => `${c.x},${c.y}`)).size > 10, "it wanders all over the room");
    check(out.targets.every((c) => c.y <= 10), "it stays inside, off the doorway row");

    // 2) Lonely: it runs over to the player with a "!" balloon.
    out.greetHint = await waitValue(page, `${HINT}.includes('好久沒見到人了') ? ${HINT} : null`, 5000, "the greeting hint");
    out.greet = await waitValue(page, `(() => { const m = ${MASCOT}; const d = Math.abs(m.x - $gamePlayer.x) + Math.abs(m.y - $gamePlayer.y); return !m.moving && d <= 1 ? { x: m.x, y: m.y, d, player: [$gamePlayer.x, $gamePlayer.y] } : null; })()`, 25000, "the mascot reached the player");
    check(out.greet.d === 1 && out.greet.y === out.greet.player[1] - 1, `it waits in front of the player, inside the room (got ${JSON.stringify(out.greet)})`);
    if (process.env.SMOKE_SHOTS) {
      await page.screenshot(path.join(process.env.SMOKE_SHOTS, "mascot-greet.png"));
    }

    // 3) Clicking it opens the card; the player does not walk there.
    const before = await page.evaluate("({ x: $gamePlayer.x, y: $gamePlayer.y })");
    await whileStill(page, (at) => clickCell(page, at.x, at.y), `${MASCOT}.card.open`, "clicking the mascot opens the card");
    await page.waitFor(`${MASCOT}.card.detail`, 5000, "today's list loaded");
    await sleep(400);
    const after = await page.evaluate("({ x: $gamePlayer.x, y: $gamePlayer.y, moving: $gamePlayer.isMoving(), destination: $gameTemp.isDestinationValid(), canMove: $gamePlayer.canMove() })");
    check(after.x === before.x && after.y === before.y && !after.moving && !after.destination, `the player stays put (before ${JSON.stringify(before)}, after ${JSON.stringify(after)})`);
    check(after.canMove === false, "the player cannot walk while the card is open");
    out.card = await page.evaluate(CARD);
    check(out.card.shown === "block" && out.card.name === "🐕 小柴" && out.card.level.startsWith("Lv.1"), `the card shows the name and level (got ${JSON.stringify(out.card)})`);
    check(out.card.mood === "🥺 好幾天沒人摸牠了，有點寂寞", "the lonely mood");
    check(out.card.stats === "被摸了 3 次 · 今天有 0 個人摸過牠", "the counts");
    check(out.card.note.includes("今天還沒有其他人摸過牠。") && out.card.note.includes("20 小時"), "nobody today, and the 20-hour rule");
    check(out.card.admin === "block" && out.card.pet === "🤚 摸摸牠", "admin settings and the pet button");

    // 4) Petting: counted once, hearts, the mood turns happy.
    await page.evaluate(click("#em-pet"));
    await until(async () => (await serverMascot()).pets_total === 4, 5000, "the server counted the pet");
    out.petted = await waitValue(page, `(() => { const m = ${MASCOT}; return m.data.petsTotal === 4 && m.data.pettedByMe ? m : null; })()`, 5000, "the game got the pet back");
    check(out.petted.balloon, "a heart balloon above the mascot");
    check(out.petted.data.mood === "happy" && out.petted.data.today === 1, "happy, one person today");
    out.card = await page.evaluate(CARD);
    check(out.card.status.includes("記住你了") && out.card.pet === "🤚 再摸一下", `the counted message (got ${JSON.stringify(out.card)})`);
    check(out.card.mood === "😊 今天有人摸過牠，心情很好", "the mood line changed");
    check(JSON.stringify((await state()).mascot_pets) === JSON.stringify([[ME, "smoke", 1]]), "stored with the server's name for the player");

    // 5) The peer joins; a double click is one pet, and a second pet today is happy but not counted.
    await post("/__test/peer/start/3/8");
    await until(async () => (await peerEvents()).some((e) => e[0] === "room_state"), 10000, "peer got the room state");
    await sleep(1700);
    await page.evaluate(`${click("#em-pet")} && ${click("#em-pet")}`);
    await page.waitFor(`${MASCOT}.card.status.includes('很開心')`, 5000, "the not-counted message");
    await sleep(1200);
    const minePets = (await peerEvents()).filter((e) => e[0] === "mascot_petted" && e[1].user_id === ME);
    check(minePets.length === 1 && minePets[0][1].counted === false, `the double click was one uncounted pet (got ${JSON.stringify(minePets)})`);
    check((await serverMascot()).pets_total === 4, "still four");

    // 6) The peer pets it: the card refreshes today's list.
    await post("/__test/peer/mascot-pet");
    const peerPetAt = Date.now();
    await page.waitFor(`${MASCOT}.data.today === 2`, 5000, "the peer's pet arrived");
    out.peerPet = await waitValue(page, `(() => { const c = ${CARD}; return c.petters.length ? c : null; })()`, 5000, "the list shows the peer");
    check(JSON.stringify(out.peerPet.petters) === JSON.stringify([[PEER, "peer"]]), `the peer is listed, not me (got ${JSON.stringify(out.peerPet.petters)})`);
    check(out.peerPet.stats === "被摸了 5 次 · 今天有 2 個人摸過牠", "five pets, two people today");

    // 7) The peer is not an admin: the settings are refused.
    await postJson("/__test/peer/mascot-settings", { name: "Rex" });
    await until(async () => (await peerEvents()).some((e) => e[0] === "mascot_error" && e[1].code === "forbidden"), 5000, "the peer is refused");
    check((await serverMascot()).name === null, "the name did not change");

    // 8) The admin renames it (the chat's banned words apply) and turns it into a cat.
    await post(`/__test/banned-word/${encodeURIComponent("壞話")}`);
    await page.evaluate("document.getElementById('em-name-input').value = '壞話王'; 0");
    await page.evaluate(click('#em-species [data-species="cat"]'));
    await page.evaluate(click("#em-save"));
    await until(async () => (await serverMascot()).species === "cat", 5000, "the server has the cat");
    out.renamed = await serverMascot();
    check(out.renamed.name === "**王", `the name is filtered (got ${out.renamed.name})`);
    await page.waitFor(`${MASCOT}.characterIndex === 1 && ${MASCOT}.sprite.label === '**王 Lv.1'`, 5000, "the game draws the renamed cat");
    out.card = await page.evaluate(CARD);
    check(out.card.status === "已儲存" && out.card.name === "🐈 **王", `saved (got ${JSON.stringify(out.card)})`);
    check((await page.evaluate("document.getElementById('em-name-input').value")) === "**王", "the name box shows the stored name");
    check((await peerEvents()).some((e) => e[0] === "mascot_state" && e[1].mascot.species === "cat"), "the peer was told");
    if (process.env.SMOKE_SHOTS) {
      await page.screenshot(path.join(process.env.SMOKE_SHOTS, "mascot-card.png"));
    }

    // 9) The space reaches half an hour together: the mascot grows to Lv.2.
    const grown = await post("/__test/growth/tick");
    check(grown.growth >= 30, `half an hour together (got ${grown.growth})`);
    await page.waitFor(`${MASCOT}.data.level === 2`, 5000, "the mascot grew");
    out.grownHint = await page.evaluate(HINT);
    check(out.grownHint.includes("長大了！現在是 Lv.2"), `the level-up hint (got ${out.grownHint})`);
    // The sprite catches up on its next frame.
    out.grownSprite = await waitValue(page, `(() => { const s = ${MASCOT}.sprite; return s && s.label === '**王 Lv.2' ? s : null; })()`, 3000, "the label shows Lv.2");
    check(Math.abs(out.grownSprite.scale - 0.84) < 1e-6, `a bit bigger (got ${JSON.stringify(out.grownSprite)})`);
    check((await page.evaluate(text("#em-level"))).startsWith("Lv.2"), "the open card shows Lv.2");
    // A level-up in the same round as a furniture unlock leaves the hint bar to the furniture.
    await page.evaluate("DiscordExploreBridge.hint('「水果籃」解鎖了'); 0");
    await page.waitFor(`${HINT} === '「水果籃」解鎖了'`, 3000, "a stand-in furniture hint is shown");
    const hintBefore = await page.evaluate(HINT);
    await page.evaluate(`ExploreMascot.onGrowth({ guild_id: '${HOME}', minutes: 3 * 60, unlocked: ['fruit_basket'] }); 0`);
    await page.waitFor(`${MASCOT}.data.level === 3`, 3000, "level 3 from a growth event with an unlock");
    check((await page.evaluate(HINT)) === hintBefore, `no mascot hint over the unlock (got ${await page.evaluate(HINT)})`);

    // 10) Escape closes the card; the OK key in front of the mascot opens it again.
    await pressEscape(page);
    await page.waitFor(`!${MASCOT}.card.open && $gamePlayer.canMove()`, 3000, "Escape closes the card");
    await whileStill(page, async (at) => {
      // Stand below it (the mascot walks through players, so any cell next to it will do) and face up.
      await page.evaluate(`$gamePlayer.locate(${at.x}, ${at.y + 1}); $gamePlayer.setDirection(8); 0`);
      await pressOk(page);
    }, `${MASCOT}.card.open`, "the OK key opens the card");
    check(await page.evaluate(`${MASCOT}.card.open`), "opened with the OK key");

    // 11) Hidden: admins still see it (faded); nobody can pet it.
    await page.evaluate("document.getElementById('em-hidden').checked = true; 0");
    await page.evaluate(click("#em-save"));
    await until(async () => (await serverMascot()).hidden, 5000, "the server hid it");
    out.hidden = await waitValue(page, `(() => { const m = ${MASCOT}; return m.data.hidden && m.sprite && m.sprite.label.includes('（藏起來了）') ? m : null; })()`, 5000, "the game knows it is hidden");
    check(out.hidden.visible && out.hidden.sprite.visible && out.hidden.sprite.opacity === 120, `the admin still sees it, faded (got ${JSON.stringify(out.hidden.sprite)})`);
    check(out.hidden.sprite.label.includes("（藏起來了）"), "labelled as hidden");
    check((await page.evaluate(CARD)).petDisabled, "the pet button is off");
    // The server takes one pet every 1.5 seconds per player and drops the rest; this test client
    // does not wait on its own, and the steps since its last pet can take less than that.
    out.peerPetGapMs = Date.now() - peerPetAt;
    if (out.peerPetGapMs < 1700) await sleep(1700 - out.peerPetGapMs);
    await post("/__test/peer/mascot-pet");
    await until(async () => (await peerEvents()).some((e) => e[0] === "mascot_error" && e[1].code === "mascot_hidden"), 5000, "the peer cannot pet it");
    check((await serverMascot()).today === 2, "nothing was recorded");
    await page.evaluate(click("#em-close"));
    await page.waitFor(`!${MASCOT}.card.open`, 3000, "the close button closes the card");

    // 12) Relaunched as a plain member: no mascot; the targets match the first launch.
    await post("/__test/peer/stop");
    await post("/__test/set-admin/0");
    await launch();
    await page.waitFor(`${MASCOT}.data && ${MASCOT}.data.hidden && !${MASCOT}.data.canManage`, 10000, "the mascot data as a member");
    await sleep(500);
    out.member = await page.evaluate(MASCOT);
    check(!out.member.visible && out.member.sprite && !out.member.sprite.visible, `a member does not see the hidden mascot (got ${JSON.stringify(out.member)})`);
    const targetsAgain = await page.evaluate(TARGETS);
    check(JSON.stringify(targetsAgain) === JSON.stringify(out.targets), "a fresh client works out the same wandering targets");
    return out;
  } finally {
    await post("/__test/peer/stop").catch(() => null);
    await post("/__test/set-admin/1").catch(() => null);
    stopBackend();
  }
};
