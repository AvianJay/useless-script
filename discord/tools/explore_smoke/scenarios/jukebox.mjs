// The orchestrion in a server space (ExploreRooms.js): it plays along with what Yee plays in the
// server's voice channel. An admin places it -> with nothing playing it is quiet and its card says
// what it does -> Yee starts a song: the song's title floats above it, notes rise, the card shows
// the song, and the second player (a plain member, "peer") hears about it too -> pausing is shown ->
// a player in the same voice channel can open the in-game music player from the card -> hiding the
// voice channel from members silences it -> relaunching while a song plays shows it right away ->
// stopping the music silences it.
//   SMOKE_SHOTS=<folder>   also save screenshots of the playing orchestrion and of its card
import path from "node:path";
import {
  startBackend, stopBackend, state, post, until, gameUrl, check, pressOk,
  installFakeDiscordSdk, IN_WORLD, ACTIVITY_ORIGIN, GUILDS, ORIGIN,
} from "../harness.mjs";

const HOME = GUILDS.home;
const ME = "4242";
const SNAP = "ExploreRooms.snapshot()";
const SONG = `${SNAP}.jukebox.song`;
const click = (selector) => `(() => { const el = document.querySelector('${selector}'); if (!el) return false; el.click(); return true; })()`;
const pick = (item) => click(`#ed-grid [data-item="${item}"]`);
const tap = (x, y) => `ExploreRooms.tapCell(${x}, ${y}); 0`;
const peerEvents = async () => (await fetch(`${ORIGIN}/__test/peer/events`)).json();
const peerMusic = async () => (await peerEvents()).filter(([name]) => name === "space_music").map(([, data]) => data);
const ORGAN = "SceneManager._scene._spriteset._exploreFurnitureSprites.find((s) => s._item.id === 'orchestrion')";
const DRAWN = `(() => {
  const sprite = ${ORGAN};
  if (!sprite || !sprite._music) return null;
  return { label: sprite._music._label.visible, notes: sprite._music._notes.length };
})()`;
const CARD = `(() => ({
  shown: document.getElementById('explore-jukebox-shell').style.display === 'block',
  title: document.getElementById('ej-song-title').textContent,
  author: document.getElementById('ej-song-author').textContent,
  status: document.getElementById('ej-song-status').textContent,
  songShown: document.getElementById('ej-song').style.display !== 'none',
  about: document.getElementById('ej-about').textContent,
  buttons: [...document.querySelectorAll('#ej-actions button')].map((b) => b.textContent),
}))()`;
const PLAYER_OPEN = "document.getElementById('explore-music-overlay') && document.getElementById('explore-music-overlay').style.opacity === '1'";

/** What Yee plays in the home server's voice channel ({} stops it), then one round of the timer. */
async function music(body) {
  const response = await fetch(`${ORIGIN}/__test/music`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  if (!response.ok) throw new Error(`/__test/music failed with ${response.status}`);
  await post("/__test/music/tick");
}

async function walkTo(page, x, y) {
  await page.evaluate(`$gameTemp.setDestination(${x}, ${y}); 0`);
  await page.waitFor(`$gamePlayer.x === ${x} && $gamePlayer.y === ${y} && !$gamePlayer.isMoving()`, 15000, `walked to ${x},${y}`);
}

async function openByOk(page) {
  await walkTo(page, 9, 7);
  for (let attempt = 0; attempt < 3; attempt++) {
    await page.evaluate("$gamePlayer.setDirection(8); 0");
    await pressOk(page);
    await page.waitFor(`${SNAP}.jukebox.open || ExploreMascot.snapshot().card.open`, 10000, "card opened with the OK key");
    if (await page.evaluate(`${SNAP}.jukebox.open`)) return page.evaluate(CARD);
    // The mascot wanders the room and can pass through the player; standing on the player's cell it
    // takes the OK key (its own card opens). Close that and try again once it has moved on.
    await page.evaluate("ExploreMascot.closeCard(); 0");
    await page.waitFor("(m => m.x !== $gamePlayer.x || m.y !== $gamePlayer.y)(ExploreMascot.snapshot())", 15000, "the mascot moved on");
  }
  throw new Error("the OK key kept opening the mascot's card");
}

async function closeCard(page) {
  await page.evaluate(click("#ej-close"));
  await page.waitFor(`!${SNAP}.jukebox.open`, 5000, "card closed");
}

export default async (page) => {
  const out = {};
  try {
    const boot = await startBackend();
    await installFakeDiscordSdk(page);
    const launch = async () => {
      await page.navigate(gameUrl(boot.build, `instance_id=smoke&frame_id=smoke&platform=desktop&guild_id=${HOME}`, ACTIVITY_ORIGIN));
      await page.waitFor(IN_WORLD, 90000, "left the wait room");
      await until(async () => (await state()).sessions.find((s) => s.user_id === ME && s.guild_id === HOME), 20000, "joined the room");
      await page.waitFor(`$gameMap.mapId() === 2 && ${SNAP}.catalogLoaded && ${SNAP}.guildId === '${HOME}'`, 15000, "space loaded");
    };
    await launch();

    // 1) The admin places the orchestrion at (8..10, 6) through the panel.
    await page.evaluate(click("#ed-launcher"));
    await page.evaluate(pick("orchestrion"));
    await page.evaluate(tap(9, 6));
    await until(async () => (await state()).objects[HOME].some((o) => o.item_id === "orchestrion"), 10000, "orchestrion stored");
    await page.evaluate(click("#ed-launcher")); // close the panel: taps move the player again
    await page.waitFor(`Boolean(${ORGAN} && ${ORGAN}._music)`, 5000, "orchestrion drawn");

    // 2) Nothing is playing: no title, no notes; the card explains what it does.
    out.quiet = await page.evaluate(DRAWN);
    check(out.quiet.label === false && out.quiet.notes === 0, "quiet while nothing plays");
    out.quietCard = await openByOk(page);
    check(!out.quietCard.songShown && out.quietCard.about.includes("Yee") && out.quietCard.buttons.length === 0, "the card says what the orchestrion does");
    await closeCard(page);

    // 3) Yee plays a song. The second player is an ordinary member who can see the voice channel.
    await post("/__test/peer/start/14/9");
    await until(async () => (await peerEvents()).some(([name]) => name === "room_state"), 10000, "peer joined");
    await music({ title: "Yee Song", author: "Dino", url: "https://example.com/yee" });
    await page.waitFor(`${SONG} && ${SONG}.title === 'Yee Song'`, 10000, "browser got the song");
    await page.waitFor(`(${DRAWN}).label && (${DRAWN}).notes > 0`, 10000, "title and notes drawn");
    out.playing = await page.evaluate(DRAWN);
    const peerSong = await until(async () => (await peerMusic()).find((m) => m.playing && m.title === "Yee Song"), 10000, "peer got the song");
    check(!("current" in peerSong.value), "no playback position is sent");
    if (process.env.SMOKE_SHOTS) {
      await page.sleep(800);
      await page.screenshot(path.join(process.env.SMOKE_SHOTS, "jukebox-playing.png"));
    }

    // 4) Its card shows the song; this player is not in the voice channel, so no player button.
    out.card = await openByOk(page);
    check(out.card.songShown && out.card.title === "Yee Song" && out.card.author === "Dino", "the card shows the song");
    check(out.card.about.includes("加入") && out.card.buttons.length === 1, "outside the voice channel: only the link button");
    if (process.env.SMOKE_SHOTS) await page.screenshot(path.join(process.env.SMOKE_SHOTS, "jukebox-card.png"));
    // Esc closes it without opening the menu.
    await page.send("Input.dispatchKeyEvent", { type: "keyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27, nativeVirtualKeyCode: 27 });
    await page.send("Input.dispatchKeyEvent", { type: "keyUp", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27, nativeVirtualKeyCode: 27 });
    await page.waitFor(`!${SNAP}.jukebox.open`, 5000, "Esc closed the card");
    await page.sleep(500);
    check(!(await page.evaluate("SceneManager._scene instanceof Scene_Menu")), "Esc did not open the menu");

    // 5) Paused: shown on the card, and no new notes.
    await music({ title: "Yee Song", author: "Dino", url: "https://example.com/yee", paused: true });
    await page.waitFor(`${SONG} && ${SONG}.paused`, 10000, "browser got the pause");
    await page.waitFor(`(${DRAWN}).notes === 0`, 5000, "notes stop while paused");
    out.pausedCard = await openByOk(page);
    check(out.pausedCard.status.includes("⏸"), "the card says it is paused");
    await closeCard(page);

    // 6) In the same voice channel as Yee: the card opens the in-game music player.
    await music({ title: "Yee Song", author: "Dino", url: "https://example.com/yee", listening: true });
    await page.waitFor("ExploreRooms && window.DiscordExploreBridge.canOpenMusicPlayer(ExploreRooms.snapshot().guildId)", 15000, "music player available");
    out.listenerCard = await openByOk(page);
    check(out.listenerCard.buttons.length === 2, "in the voice channel: player and link buttons");
    await page.evaluate(click("#ej-actions button"));
    await page.waitFor(`${PLAYER_OPEN} && !${SNAP}.jukebox.open`, 5000, "the music player opened from the card");
    await page.evaluate(click("#explore-music-toggle")); // close the player again

    // 7) The voice channel is hidden from members: the orchestrion goes quiet for both players.
    const peerBefore = (await peerMusic()).length;
    await music({ title: "Yee Song", author: "Dino", visible: false });
    await page.waitFor(`${SONG} === null && (${DRAWN}).label === false`, 10000, "quiet when the channel is hidden");
    await until(async () => {
      const events = await peerMusic();
      return events.length > peerBefore && events[events.length - 1].playing === false;
    }, 10000, "peer told to go quiet");

    // 8) Relaunch while a song plays: it shows right away (sent on join, not on the next timer round).
    await music({ title: "Second Song", author: "Dino" });
    await launch();
    await page.waitFor(`${SONG} && ${SONG}.title === 'Second Song'`, 10000, "relaunch shows the song without waiting for the timer");
    await page.waitFor(`Boolean(${ORGAN} && (${DRAWN}).label)`, 10000, "title drawn after relaunch");

    // 9) Yee stops: quiet again.
    await music({});
    await page.waitFor(`${SONG} === null && (${DRAWN}).label === false`, 10000, "quiet after the music stops");
    out.after = await page.evaluate(DRAWN);
    return out;
  } finally {
    await post("/__test/peer/stop").catch(() => null);
    await fetch(`${ORIGIN}/__test/music`, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" }).catch(() => null);
    stopBackend();
  }
};
