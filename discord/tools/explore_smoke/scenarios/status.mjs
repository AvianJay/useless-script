// Status text (ExploreStatus.js) and the bot's status message, with two players: the browser and a
// second Socket.IO client inside the mock backend ("peer").
// Status message posted while the space is empty -> the browser joins and the message lists it ->
// an unchanged round does not edit -> pick a status in the chat panel, drawn above the head ->
// custom text is filtered by the chat's banned words -> the status comes back after the server
// drops the connection -> the peer sees it, sits down and picks its own -> the message shows both,
// seated first, plus the song Yee plays -> a player who hid from the visitor list is only counted ->
// clearing the status -> a voice channel @everyone cannot see hides the song -> deleting the message
// in Discord turns it off.
//   SMOKE_SHOTS=<folder>   also save a screenshot of both status labels with the picker open
import path from "node:path";
import {
  startBackend, stopBackend, state, post, until, sleep, gameUrl, check,
  installFakeDiscordSdk, IN_WORLD, ACTIVITY_ORIGIN, GUILDS, ORIGIN,
} from "../harness.mjs";

const HOME = GUILDS.home;
const ME = "4242";
const PEER = "5151";
const SNAP = "ExploreRooms.snapshot()";
const STATUS = "ExploreStatus.snapshot()";
const click = (selector) => `(() => { const el = document.querySelector('${selector}'); if (!el) return false; el.click(); return true; })()`;
const peerEvents = async () => (await fetch(`${ORIGIN}/__test/peer/events`)).json();
const postJson = async (route, body) => {
  const response = await fetch(`${ORIGIN}${route}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  if (!response.ok) throw new Error(`${route} failed with ${response.status}`);
  return response.json();
};
const serverStatus = async (uid) => (((await state()).players[HOME] || {})[uid] || {}).status || null;
const statusLog = async () => (await state()).status_log;
const lastEmbed = async () => {
  const log = (await statusLog()).filter((entry) => entry[0] !== "delete");
  return log.length ? log[log.length - 1][2] : null;
};
const REMOTE = `$gameMap.events().find((e) => e && e._eventData && e._eventData.uniqueId === 'explore_remote_player:${PEER}')`;
// The status label drawn on a character's sprite: { text, visible, y } or null.
const LABEL = (expr) => `(() => {
  const character = ${expr};
  const sprite = character && SceneManager._scene._spriteset._characterSprites.find((s) => s._character === character);
  const label = sprite && sprite._exploreStatusLabel;
  return label ? { text: label._exploreText, visible: label.visible, y: label.y } : null;
})()`;
const MY_LABEL = LABEL("$gamePlayer");
const PEER_LABEL = LABEL(REMOTE);
const TYPE = (text) => `(() => {
  const input = document.getElementById('es-text');
  input.value = ${JSON.stringify(text)};
  input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
  return true;
})()`;

export default async (page) => {
  const out = {};
  try {
    const boot = await startBackend();

    // 1) The admin turns the status message on while nobody is inside.
    check((await post("/__test/status-message/post")).ok, "the status message is posted");
    let embed = await lastEmbed();
    out.empty = embed;
    check(embed.title === "Smoke Home 的探索空間", "titled with the server name");
    check(embed.description.includes("現在沒有人在裡面"), "an empty space says so");
    check(embed.fields.some((f) => f.name === "👣 最近 7 天" && f.value === "0 位來過"), "no visitors yet");
    check(!embed.fields.some((f) => f.name === "🎵 正在播放"), "no song while nothing plays");

    // 2) The browser enters the home space; the next round lists it, an unchanged round does not edit.
    await installFakeDiscordSdk(page);
    await page.navigate(gameUrl(boot.build, `instance_id=smoke&frame_id=smoke&platform=desktop&guild_id=${HOME}`, ACTIVITY_ORIGIN));
    await page.waitFor(IN_WORLD, 90000, "left the wait room");
    await until(async () => (await state()).sessions.find((s) => s.user_id === ME && s.guild_id === HOME), 20000, "joined the room");
    await page.waitFor(`$gameMap.mapId() === 2 && ${SNAP}.catalogLoaded && ${SNAP}.guildId === '${HOME}'`, 15000, "space furniture loaded");
    await post("/__test/status-message/tick");
    embed = await lastEmbed();
    out.joined = embed.description;
    check(embed.description.includes("現在有 1 位在裡面") && embed.description.includes("🚶 **smoke**"), "the message lists the player");
    const edits = (await statusLog()).length;
    await post("/__test/status-message/tick");
    check((await statusLog()).length === edits, "an unchanged round does not edit the message");

    // 3) Pick a status in the chat panel: confirmed by the server, drawn above the player's head.
    await page.evaluate(click("#explore-chat-toggle"));
    await page.waitFor("!!document.getElementById('es-row')", 5000, "the status picker is in the chat panel");
    out.presetChips = await page.evaluate("[...document.querySelectorAll('#es-presets button')].map((b) => b.dataset.preset)");
    check(out.presetChips.join() === "focus,work,music,game,eat,chat,away", "seven presets");
    await page.evaluate(click(`#es-presets [data-preset="focus"]`));
    await until(async () => (await serverStatus(ME) || {}).preset === "focus", 5000, "the server has the status");
    await page.waitFor(`${STATUS}.statuses['${ME}'] && ${STATUS}.statuses['${ME}'].preset === 'focus'`, 5000, "confirmed in the game");
    out.myLabel = await page.waitFor(`(() => { const l = ${MY_LABEL}; return l && l.visible && l.text === '📚 專心中'; })()`, 5000, "drawn above my head");
    check((await page.evaluate("document.getElementById('es-current').textContent")) === "📚 專心中", "the picker shows the current status");

    // 4) Custom text goes through the chat's banned-word filter; the game shows the filtered text.
    await post(`/__test/banned-word/${encodeURIComponent("壞話")}`);
    await page.evaluate(TYPE("說壞話了"));
    await until(async () => (await serverStatus(ME) || {}).text === "說**了", 5000, "custom text stored, filtered");
    out.customStatus = await serverStatus(ME);
    check(out.customStatus.preset === "focus", "custom text keeps the picked preset's icon");
    await page.waitFor(`(() => { const l = ${MY_LABEL}; return l && l.text === '📚 說**了'; })()`, 5000, "the filtered text is drawn");

    // 5) The server drops the connection (expired login); the client comes back and resends its status.
    const oldSid = (await state()).sessions.find((s) => s.user_id === ME).sid;
    const errorsBeforeDrop = page.errors.length;
    await post("/__test/forget-tokens");
    await post("/__test/revalidate");
    await until(async () => {
      const s = (await state()).sessions.find((x) => x.user_id === ME && x.guild_id === HOME);
      return s && s.sid !== oldSid;
    }, 20000, "reconnected");
    await until(async () => (await serverStatus(ME) || {}).text === "說**了", 8000, "the status is back after reconnecting");
    // The server says "Session expired" before dropping the connection; the client logs it as a socket error.
    const dropErrors = page.errors.splice(errorsBeforeDrop);
    check(dropErrors.every((e) => e.includes("Socket error")), "the only page error is the session-expired notice");

    // 6) The peer (an ordinary member) joins beside a chair: it sees the status, sits and picks its own.
    await post("/__test/place-object/chair_wood/3/7");
    await post("/__test/peer/start/3/8");
    await until(async () => (await peerEvents()).some((e) => e[0] === "room_state"), 10000, "peer got the room state");
    const roomState = (await peerEvents()).find((e) => e[0] === "room_state")[1];
    const meInRoom = roomState.players.find((p) => p.user_id === ME);
    check(meInRoom && meInRoom.status && meInRoom.status.text === "說**了", "the room state carries the status");
    check(roomState.players.every((p) => !("member" in p)), "membership is not sent to other players");
    await post("/__test/peer/sit/3/7");
    await until(async () => ((await state()).players[HOME][PEER] || {}).seat, 5000, "peer seated");
    await postJson("/__test/peer/status", { preset: "music" });
    const peerStatusAt = Date.now();
    await page.waitFor(`${STATUS}.statuses['${PEER}'] && ${STATUS}.statuses['${PEER}'].preset === 'music'`, 5000, "the peer's status arrived");
    await page.waitFor(`(() => { const l = ${PEER_LABEL}; return l && l.visible && l.text === '🎧 聽音樂'; })()`, 5000, "drawn above the peer");
    out.peerLabel = await page.evaluate(PEER_LABEL);
    check(out.peerLabel.y < -60, "above the peer's name label");
    if (process.env.SMOKE_SHOTS) {
      await page.screenshot(path.join(process.env.SMOKE_SHOTS, "status-labels.png"));
    }

    // 7) The message shows both (seated first) and the song, since @everyone can see the voice channel.
    await postJson("/__test/music", { title: "Smoke Song", author: "Smoke Band" });
    await post("/__test/status-message/tick");
    embed = await lastEmbed();
    out.both = embed;
    const lines = embed.description.split("\n");
    check(lines[0] === "現在有 2 位在裡面", "two people inside");
    check(lines[1] === "🪑 **peer** · 🎧 聽音樂", "the seated peer comes first, with its status");
    check(lines[2] === "🚶 **smoke** · 📚 說\\*\\*了", "the walking player, custom text escaped for Markdown");
    check(embed.fields.some((f) => f.name === "🎵 正在播放" && f.value === "Smoke Song — Smoke Band"), "the song is shown");
    check(embed.fields.some((f) => f.name === "👣 最近 7 天" && f.value === "2 位來過"), "two visitors this week");

    // 8) Hidden from the visitor list: still counted, but no name.
    const hidden = await page.evaluate(`DiscordExploreBridge.request('/api/explore/visits/hidden', { method: 'POST', body: JSON.stringify({ hidden: true }) }).then((d) => d.hidden)`);
    check(hidden === true, "the player hides from the visitor list");
    await post("/__test/status-message/tick");
    embed = await lastEmbed();
    out.hidden = embed.description;
    check(!embed.description.includes("smoke") && embed.description.includes("還有 1 位"), "a hidden player is only counted");

    // 9) Clearing the status: the label goes away for everyone.
    await page.evaluate(click("#es-clear"));
    await until(async () => (await peerEvents()).some((e) => e[0] === "user_status" && e[1].user_id === ME && e[1].status === null), 5000, "the peer saw the status cleared");
    await page.waitFor(`(() => { const l = ${MY_LABEL}; return !l || !l.visible; })()`, 5000, "no label above my head");
    check((await serverStatus(ME)) === null, "the server forgot the status");

    // 10) A voice channel @everyone cannot see: no song in the message.
    await postJson("/__test/music", { title: "Secret Song", author: "Smoke Band", visible: false });
    await post("/__test/status-message/tick");
    embed = await lastEmbed();
    check(!embed.fields.some((f) => f.name === "🎵 正在播放"), "the song stays hidden");

    // 11) Someone deletes the message in Discord: the next edit fails with 404 and the bot stops.
    await post("/__test/status-message/delete-in-discord");
    // The server takes one status a second per player and drops the rest (the game queues its own);
    // this test client does not queue, so it waits out the second itself.
    out.peerStatusGapMs = Date.now() - peerStatusAt;
    if (out.peerStatusGapMs < 1100) await sleep(1100 - out.peerStatusGapMs);
    await postJson("/__test/peer/status", { preset: "eat" });
    await until(async () => (await serverStatus(PEER) || {}).preset === "eat", 5000, `peer changed its status (${out.peerStatusGapMs} ms after its last one)`);
    await post("/__test/status-message/tick");
    check((await state()).status_message === null, "a deleted message turns the status message off");
    const afterOff = (await statusLog()).length;
    await post("/__test/status-message/tick");
    check((await statusLog()).length === afterOff, "nothing is edited once it is off");
    out.log = (await statusLog()).map((entry) => entry.slice(0, 2));

    await post("/__test/peer/stop");
    return out;
  } finally {
    stopBackend();
  }
};
