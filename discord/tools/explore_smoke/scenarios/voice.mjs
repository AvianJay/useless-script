// Voice board (ExploreRooms.js): who is in the server's voice channels, against the real backend
// handlers and the real on_voice_state_update listener (the voice channels are fakes), with a second
// player ("peer"). Nothing is sent before a board is put up -> putting one up sends each player only
// the channels they can see in Discord ("Staff" is for Manage Server only, so the peer doesn't get
// it) -> the board lights up with the count -> the card lists everyone, marks who is also in the room
// and who is muted -> joining and leaving voice update it at once -> the admin turns it off from the
// card and no names are sent any more, then turns it back on -> a relaunch gets the board straight
// away -> after the board is taken down, voice changes send nothing. A click on the board opens the
// card from across the room (the cells under a wall board can be blocked; found in the live test).
//   SMOKE_SHOTS=<folder>   also save a screenshot of the board and its card
import path from "node:path";
import {
  startBackend, stopBackend, state, post, until, gameUrl, check, clickCell,
  installFakeDiscordSdk, IN_WORLD, ACTIVITY_ORIGIN, GUILDS, ORIGIN,
} from "../harness.mjs";

const HOME = GUILDS.home;
const PEER = "5151";
const ME = "4242";
const LOUNGE = 9301;
const STAFF = 9302;
const SNAP = "ExploreRooms.snapshot()";
const click = (selector) => `(() => { const el = document.querySelector('${selector}'); if (!el) return false; el.click(); return true; })()`;
const tap = (x, y) => `ExploreRooms.tapCell(${x}, ${y}); 0`;
const objects = async () => (await state()).objects[HOME];
const peerEvents = async () => (await fetch(`${ORIGIN}/__test/peer/events`)).json();
const peerVoice = async () => (await peerEvents()).filter(([name]) => name === "space_voice").map(([, data]) => data);
// The board sprite at (x, y): the colour of its "someone is in voice" light.
const LIGHT = (x, y) => `(() => {
  const sprites = (SceneManager._scene._spriteset && SceneManager._scene._spriteset._exploreFurnitureSprites) || [];
  const sprite = sprites.find((s) => s._object && s._object.x === ${x} && s._object.y === ${y});
  return sprite && sprite.bitmap ? sprite.bitmap.getPixel(15, 15) : null;
})()`;
const GREEN = "#43d17a";
// The tags after a name in the card ("在這裡", 🔇); null when the person is not listed.
const rowTags = (userId) => `((el) => (el ? el.textContent : null))(document.querySelector('[data-voice-member="${userId}"] .ev-tags'))`;

export default async (page) => {
  const out = {};
  try {
    const boot = await startBackend();
    await installFakeDiscordSdk(page);
    const launch = async () => {
      await page.navigate(gameUrl(boot.build, `instance_id=smoke&frame_id=smoke&platform=desktop&guild_id=${HOME}`, ACTIVITY_ORIGIN));
      await page.waitFor(IN_WORLD, 90000, "left the wait room");
      await page.waitFor(`$gameMap.mapId() === 2 && ${SNAP}.catalogLoaded && ${SNAP}.guildId === '${HOME}'`, 20000, "space furniture loaded");
    };

    await launch();
    await post("/__test/peer/start/15/6");
    await until(async () => ((await state()).players[HOME] || {})[PEER], 10000, "the peer joined");
    // Someone who only uses Discord (muted), the peer, and a moderator in the staff-only channel.
    await post(`/__test/voice/join/${LOUNGE}/6201/listener?mute=1`);
    await post(`/__test/voice/join/${LOUNGE}/${PEER}/peer`);
    await post(`/__test/voice/join/${STAFF}/6202/mod`);
    await post(`/__test/voice/join/${LOUNGE}/6203/YeeBot?bot=1`);

    // 1) No board yet: nobody is told who is in voice.
    await page.sleep(500);
    out.before = { mine: await page.evaluate(`${SNAP}.voice.info`), peer: (await peerVoice()).length };
    check(out.before.mine === null && out.before.peer === 0, `nothing sent without a board (got ${JSON.stringify(out.before)})`);

    // 2) The admin puts a board up: each player gets only the channels they can see.
    check(await page.evaluate(click("#ed-launcher")), "opened the decorate panel");
    check(await page.evaluate(click("#ed-tabs button:nth-child(2)")), "decor tab");
    out.thumb = await page.evaluate(`(document.querySelector('#ed-grid [data-item="voice_board"]') || {}).innerHTML || ''`);
    check(out.thumb.includes("🔊") && !out.thumb.includes("tilesets"), `the board has its own thumbnail, no tile sheet (got ${out.thumb.slice(0, 120)})`);
    check(await page.evaluate(click('#ed-grid [data-item="voice_board"]')), "picked the voice board");
    await page.evaluate(tap(5, 1));
    await until(async () => (await objects()).some((o) => o.item_id === "voice_board" && o.x === 5 && o.y === 1), 10000, "board stored");
    await page.waitFor(`${SNAP}.voice.info && ${SNAP}.voice.info.total === 3`, 10000, "the admin got the board");
    out.mine = await page.evaluate(`${SNAP}.voice.info`);
    check(out.mine.channels.map((c) => c.name).join(",") === "Lounge,Staff", `the admin sees both channels (got ${out.mine.channels.map((c) => c.name)})`);
    check(!JSON.stringify(out.mine).includes("YeeBot"), "bots are not listed");
    const peerFirst = await until(async () => (await peerVoice()).slice(-1)[0], 10000, "the peer got the board");
    out.peer = peerFirst.value;
    check(out.peer.visible && out.peer.total === 2 && out.peer.channels.map((c) => c.name).join(",") === "Lounge",
      `the peer only sees the channel open to them (got ${JSON.stringify(out.peer.channels.map((c) => c.name))}, ${out.peer.total})`);
    await page.evaluate("ExploreRooms.closePanel(); 0");
    await page.waitFor(`${LIGHT(5, 1)} === '${GREEN}'`, 5000, "the board's light is on");

    // 2b) A real click on the board opens its card from across the room, without walking over: in the
    //     live test a board hung above map-editor tiles could never be reached and so never opened.
    await page.evaluate("$gamePlayer.locate(11, 8); 0");
    await clickCell(page, 5, 1);
    await page.waitFor(`${SNAP}.voice.open`, 5000, "card opened by a click from across the room");
    await page.sleep(600);
    out.clickFromAfar = await page.evaluate("[$gamePlayer.x, $gamePlayer.y, $gameTemp.isDestinationValid()]");
    check(out.clickFromAfar[0] === 11 && out.clickFromAfar[1] === 8 && !out.clickFromAfar[2],
      `the player stayed where they were (got ${JSON.stringify(out.clickFromAfar)})`);
    check(await page.evaluate(click("#ev-close")), "closed the card");
    await page.waitFor(`!${SNAP}.voice.open`, 5000, "card closed");

    // 3) The card lists everyone, marks who is also in the room, and who is muted.
    await page.evaluate("$gamePlayer.locate(5, 2); $gamePlayer.setDirection(8); $gamePlayer.triggerTouchActionD2(5, 1); 0");
    await page.waitFor(`${SNAP}.voice.open && !!document.querySelector('[data-voice-member="6202"]')`, 5000, "card open");
    out.card = await page.evaluate(`({ listener: ${rowTags("6201")}, peer: ${rowTags(PEER)}, mod: ${rowTags("6202")},
      channels: [...document.querySelectorAll('[data-voice-channel]')].map((el) => el.textContent),
      toggle: getComputedStyle(document.getElementById('ev-toggle-row')).display !== 'none' })`);
    check(out.card.peer && out.card.peer.includes("在這裡"), `the peer is marked as here (got ${out.card.peer})`);
    check(out.card.listener && !out.card.listener.includes("在這裡") && out.card.listener.includes("🔇"), `the Discord-only listener is muted and not here (got ${out.card.listener})`);
    check(out.card.mod === "" && out.card.channels.length === 2, `the staff channel is listed for the admin (got ${JSON.stringify(out.card)})`);
    check(out.card.toggle, "the admin sees the on/off switch");

    if (process.env.SMOKE_SHOTS) {
      await page.screenshot(path.join(process.env.SMOKE_SHOTS, "voice-card.png"));
    }

    // 4) Joining and leaving voice update the board at once (the real listener, no timer).
    await post(`/__test/voice/join/${LOUNGE}/${ME}/smoke`);
    await page.waitFor(`${SNAP}.voice.info.total === 4 && (${rowTags(ME)} || '').includes('在這裡')`, 5000, "I joined voice and the card shows it");
    await post("/__test/voice/leave/6201");
    await page.waitFor(`${SNAP}.voice.info.total === 3 && !document.querySelector('[data-voice-member="6201"]')`, 5000, "the listener left");
    await until(async () => { const last = (await peerVoice()).slice(-1)[0]; return last && last.total === 2 && last; }, 5000, "the peer saw the change");

    // 5) The admin turns it off from the card: no names are sent any more; then back on.
    const peerCount = (await peerVoice()).length;
    check(await page.evaluate(click("#ev-toggle")), "switched the board off");
    await page.waitFor(`${SNAP}.voice.info && ${SNAP}.voice.info.enabled === false && ${SNAP}.decor.voice_board === false`, 5000, "board off");
    const off = await until(async () => { const list = await peerVoice(); return list.length > peerCount && list.slice(-1)[0]; }, 5000, "the peer was told");
    out.off = off.value;
    check(Object.keys(out.off).sort().join(",") === "enabled,guild_id" && out.off.enabled === false && out.off.guild_id === HOME,
      `no names once it is off (got ${JSON.stringify(out.off)})`);
    check((await page.evaluate(LIGHT(5, 1))) !== GREEN, "the light is off");
    await post(`/__test/voice/join/${LOUNGE}/6204/newcomer`);
    await page.sleep(400);
    check(!JSON.stringify(await peerVoice()).includes("newcomer"), "voice changes while off send no names");
    await page.waitFor(`!${SNAP}.voice.saving`, 5000, "switch ready again");
    check(await page.evaluate(click("#ev-toggle")), "switched the board back on");
    await page.waitFor(`${SNAP}.voice.info.enabled && ${SNAP}.voice.info.total === 4`, 5000, "board back on with the newcomer");
    await page.evaluate("ExploreRooms.closeVoiceCard(); 0");

    // 6) A relaunch gets the board straight away (sent when joining the space).
    await launch();
    await page.waitFor(`${SNAP}.voice.info && ${SNAP}.voice.info.total === 4`, 10000, "board info after a relaunch");
    await page.waitFor(`${LIGHT(5, 1)} === '${GREEN}'`, 5000, "the light is on after a relaunch");

    // 7) Taken down: voice changes send nothing any more.
    check(await page.evaluate(click("#ed-launcher")), "decorate panel again");
    check(await page.evaluate(click("#ed-remove")), "remove tool");
    await page.evaluate(tap(5, 1));
    await until(async () => !(await objects()).some((o) => o.item_id === "voice_board"), 10000, "board taken down");
    const afterRemoval = (await peerVoice()).length;
    await post("/__test/voice/leave/6204");
    await post("/__test/voice/tick");
    await page.sleep(400);
    check((await peerVoice()).length === afterRemoval, "nothing is sent once the board is gone");
    return out;
  } finally {
    try {
      await post("/__test/peer/stop");
    } catch {
      // the backend may already be gone
    }
    stopBackend();
  }
};
