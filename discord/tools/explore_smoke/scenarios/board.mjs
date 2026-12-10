// The guestbook in a server space (ExploreRooms.js). An admin places it and opens it with the OK key
// -> types a note and posts it with Enter (copied to the bridged Discord channel) -> a second note
// right away is refused by the cooldown -> Esc closes it without opening the menu -> the second
// player ("peer", a Socket.IO client in the mock backend) leaves a note and the browser shows the
// "new" balloon -> tapping the guestbook opens it -> the admin deletes the peer's note with two
// clicks (and its Discord copy goes too) -> notes outlive the guestbook -> relaunched as a plain
// member, only their own note can be deleted.
//   SMOKE_SHOTS=<folder>   also save screenshots of the balloon and of the open guestbook
import path from "node:path";
import {
  startBackend, stopBackend, state, post, until, gameUrl, check, pressOk,
  installFakeDiscordSdk, IN_WORLD, ACTIVITY_ORIGIN, GUILDS, ORIGIN,
} from "../harness.mjs";

const HOME = GUILDS.home;
const ME = "4242";
const SNAP = "ExploreRooms.snapshot()";
const BOARD = `${SNAP}.board`;
const click = (selector) => `(() => { const el = document.querySelector('${selector}'); if (!el) return false; el.click(); return true; })()`;
const pick = (item) => click(`#ed-grid [data-item="${item}"]`);
const tap = (x, y) => `ExploreRooms.tapCell(${x}, ${y}); 0`;
const notesIn = async () => (await state()).notes[HOME];
const peerEvents = async () => (await fetch(`${ORIGIN}/__test/peer/events`)).json();
const CARDS = `[...document.querySelectorAll('#eb-list [data-note]')].map((card) => ({
  id: Number(card.dataset.note), text: card.lastChild.textContent, removable: !!card.querySelector('.eb-remove'),
}))`;
const BADGE = `(() => {
  const sprite = SceneManager._scene._spriteset._exploreFurnitureSprites.find((s) => s._badge);
  return sprite ? sprite._badge.visible : null;
})()`;
const SHOWN = "document.getElementById('explore-board-shell') && document.getElementById('explore-board-shell').style.display === 'block'";

async function walkTo(page, x, y) {
  await page.evaluate(`$gameTemp.setDestination(${x}, ${y}); 0`);
  await page.waitFor(`$gamePlayer.x === ${x} && $gamePlayer.y === ${y} && !$gamePlayer.isMoving()`, 15000, `walked to ${x},${y}`);
}

async function pressKey(page, key, keyCode) {
  const event = { key, code: key, windowsVirtualKeyCode: keyCode, nativeVirtualKeyCode: keyCode };
  await page.send("Input.dispatchKeyEvent", { type: "keyDown", ...event });
  await page.sleep(80);
  await page.send("Input.dispatchKeyEvent", { type: "keyUp", ...event });
}

/** Focus the note box, type like a keyboard would, then press Enter. */
async function typeNote(page, text) {
  await page.evaluate("document.getElementById('eb-input').focus(); 0");
  await page.send("Input.insertText", { text });
  await pressOk(page);
}

async function openByOk(page) {
  await walkTo(page, 5, 8);
  await page.evaluate("$gamePlayer.setDirection(8); 0");
  await pressOk(page);
  await page.waitFor(`${BOARD}.open && ${SHOWN}`, 10000, "guestbook opened with the OK key");
}

export default async (page) => {
  const out = {};
  try {
    const boot = await startBackend();
    await post("/__test/bridge/1");
    await installFakeDiscordSdk(page);
    const launch = async () => {
      await page.navigate(gameUrl(boot.build, `instance_id=smoke&frame_id=smoke&platform=desktop&guild_id=${HOME}`, ACTIVITY_ORIGIN));
      await page.waitFor(IN_WORLD, 90000, "left the wait room");
      await until(async () => (await state()).sessions.find((s) => s.user_id === ME && s.guild_id === HOME), 20000, "joined the room");
      await page.waitFor(`$gameMap.mapId() === 2 && ${SNAP}.catalogLoaded && ${SNAP}.guildId === '${HOME}'`, 15000, "space loaded");
    };
    await launch();

    // The admin places the guestbook at (5..6, 7) through the panel.
    await page.evaluate(click("#ed-launcher"));
    await page.evaluate(pick("guestbook"));
    await page.evaluate(tap(5, 7));
    await until(async () => (await state()).objects[HOME].some((o) => o.item_id === "guestbook"), 10000, "guestbook stored");
    await page.evaluate(click("#ed-launcher")); // close the panel: taps move the player again
    out.layers = await page.evaluate("SceneManager._scene._spriteset._exploreFurnitureSprites.find((s) => s._item.id === 'guestbook')._layerSprites.length");
    check(out.layers === 2, "the guestbook is drawn with its book and quill layers");
    out.boardCells = await page.evaluate("[[5,7],[6,7],[4,7],[5,6]].map(([x, y]) => ExploreRooms.boardAt(x, y))");
    check(JSON.stringify(out.boardCells) === "[true,true,false,false]", "only the guestbook's footprint opens it");

    // 1) Open it with the OK key while facing it.
    await openByOk(page);
    out.opened = await page.evaluate(`({
      canMove: $gamePlayer.canMove(), rights: ${BOARD}.rights,
      compose: document.getElementById('eb-compose').style.display,
      sub: document.getElementById('eb-sub').textContent, list: document.getElementById('eb-list').textContent,
    })`);
    check(!out.opened.canMove, "the player does not walk while the guestbook is open");
    check(out.opened.rights.can_post && out.opened.rights.can_manage && out.opened.rights.bridged, "admin can post and manage; the bridge is announced");
    check(out.opened.compose === "block", "the note box is shown to members");

    // 2) Type and press Enter: stored, shown, the box is cleared, a copy goes to Discord.
    await typeNote(page, "Welcome home!");
    await until(async () => (await notesIn()).length === 1, 10000, "note stored");
    await page.waitFor(`${BOARD}.notes.length === 1 && document.getElementById('eb-input').value === '' && !${BOARD}.sending`, 10000, "note shown and the box cleared");
    out.myNote = (await notesIn())[0];
    out.stillOpen = await page.evaluate(`${BOARD}.open && $gamePlayer.x === 5 && $gamePlayer.y === 8`);
    check(out.stillOpen, "Enter in the note box does not reach the game");
    out.bridgeSend = (await state()).bridge.find(([kind]) => kind === "send");
    check(Boolean(out.bridgeSend) && out.bridgeSend[2] === `\u{1F4CC} **${out.myNote.name}**: Welcome home!`, "the note is copied to the bridged Discord channel");

    // 3) A second note right away is refused by the cooldown; the reason is shown in the panel.
    await typeNote(page, "again");
    await page.waitFor(`${BOARD}.status !== '' && !${BOARD}.sending`, 10000, "second note refused");
    out.cooldown = await page.evaluate("document.getElementById('eb-status').textContent");
    check((await notesIn()).length === 1, "the cooldown keeps the second note out");

    // 4) Esc closes it (focus is in the note box) and does not open the menu.
    await pressKey(page, "Escape", 27);
    await page.waitFor(`!${BOARD}.open && $gamePlayer.canMove()`, 5000, "closed with Esc");
    await page.sleep(600);
    out.sceneAfterEsc = await page.evaluate("SceneManager._scene.constructor.name");
    check(out.sceneAfterEsc === "Scene_Map", "Esc did not open the menu");

    // 5) The peer leaves a note: the browser hints and shows the "new" balloon.
    await post("/__test/peer/start/9/9");
    await until(async () => (await peerEvents()).some(([name]) => name === "room_state"), 10000, "peer joined");
    await post("/__test/peer/note/hello-from-peer");
    await page.waitFor(`${BOARD}.notes.length === 2 && ${BOARD}.unread`, 10000, "browser got the peer's note");
    await page.waitFor(`${BADGE} === true`, 5000, "the new-note balloon is shown");
    if (process.env.SMOKE_SHOTS) {
      await page.sleep(300);
      await page.screenshot(path.join(process.env.SMOKE_SHOTS, "board-badge.png"));
    }

    // 6) Tap the guestbook: the player walks next to it and it opens; the balloon goes away.
    await page.evaluate("$gameTemp.setDestination(6, 7); 0");
    await page.waitFor(`${BOARD}.open && ${SHOWN}`, 15000, "opened by tapping it");
    await page.waitFor(`!${BOARD}.unread && ${BADGE} === false`, 5000, "balloon cleared once read");
    out.cards = await page.evaluate(CARDS);
    check(out.cards.length === 2 && out.cards[0].text === "hello-from-peer" && out.cards.every((c) => c.removable), "newest first; the admin can delete every note");
    if (process.env.SMOKE_SHOTS) {
      await page.sleep(300);
      await page.screenshot(path.join(process.env.SMOKE_SHOTS, "board-panel.png"));
    }

    // 7) The admin deletes the peer's note: the first click only arms the button.
    const peerNote = out.cards[0].id;
    const removeButton = click(`#eb-list [data-note="${peerNote}"] .eb-remove`);
    await page.evaluate(removeButton);
    await page.sleep(400);
    check((await notesIn()).length === 2, "one click does not delete");
    await page.evaluate(removeButton);
    await until(async () => (await notesIn()).length === 1, 10000, "peer's note deleted");
    await page.waitFor(`${BOARD}.notes.length === 1`, 5000, "deleted note gone from the panel");
    await until(async () => (await peerEvents()).some(([name, data]) => name === "note_removed" && data.id === peerNote), 10000, "peer told about the deletion");
    const bridge = (await state()).bridge;
    const peerCopy = bridge.filter(([kind]) => kind === "send")[1];
    out.bridge = bridge;
    check(Boolean(peerCopy) && bridge.some(([kind, id]) => kind === "delete" && id === peerCopy[1]), "the note's Discord copy is deleted with it");

    // 8) Clicking the backdrop closes it.
    await page.evaluate(click("#eb-backdrop"));
    await page.waitFor(`!${BOARD}.open && !(${SHOWN})`, 5000, "closed by clicking outside");

    // 9) Picking up the guestbook keeps the notes.
    await page.evaluate(click("#ed-launcher"));
    await page.evaluate(click("#ed-remove"));
    await page.evaluate(tap(5, 7));
    await until(async () => !(await state()).objects[HOME].some((o) => o.item_id === "guestbook"), 10000, "guestbook picked up");
    await page.evaluate(click("#ed-launcher"));
    check((await notesIn()).length === 1, "notes outlive the guestbook");

    // 10) Relaunched as a plain member with the guestbook back and a neighbour's note.
    await post("/__test/peer/stop");
    await post("/__test/set-admin/0");
    await post("/__test/place-object/guestbook/5/7");
    await post("/__test/add-note/777/from-a-neighbour");
    await launch();
    await page.waitFor(`${BOARD}.notes.length === 2 && ${BOARD}.unread`, 10000, "relaunch shows the stored notes, one of them new");
    await openByOk(page);
    out.member = { rights: await page.evaluate(`${BOARD}.rights`), cards: await page.evaluate(CARDS) };
    check(out.member.rights.can_post && !out.member.rights.can_manage, "members can post but not manage");
    const mine = out.member.cards.find((c) => c.id === out.myNote.id);
    const theirs = out.member.cards.find((c) => c.text === "from-a-neighbour");
    check(mine && mine.removable && theirs && !theirs.removable, "members can delete only their own notes");
    return out;
  } finally {
    await post("/__test/peer/stop").catch(() => null);
    await post("/__test/set-admin/1").catch(() => null);
    stopBackend();
  }
};
