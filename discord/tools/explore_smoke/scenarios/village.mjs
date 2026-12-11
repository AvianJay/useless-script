// Story village (map 11): the two dead-end doors stay locked and the south exit returns to a
// valid, walkable tile in the lobby.
import { startBackend, stopBackend, gameUrl, check, ON_MAP, IN_WORLD } from "../harness.mjs";

const onMap = (id) => `$gameMap.mapId() === ${id} && ${ON_MAP} && !$gamePlayer.isTransferring()`;

export default async (page) => {
  try {
    const backend = await startBackend();
    await page.navigate(gameUrl(backend.build));
    await page.waitFor(IN_WORLD, 90000, "reach the world");

    await page.evaluate("$gamePlayer.reserveTransfer(11, 13, 27, 2, 0); 0");
    await page.waitFor(onMap(11), 30000, "village");
    await page.evaluate("$gameMap.event(17).start(); 0");
    await page.sleep(1500);
    await page.evaluate("$gameMap.event(18).start(); 0");
    await page.sleep(1500);
    const afterDoors = await page.evaluate("({ map: $gameMap.mapId(), eventRunning: $gameMap.isEventRunning() })");

    await page.evaluate("$gamePlayer.moveStraight(2); 0");
    await page.waitFor(onMap(1), 30000, "back to the lobby");
    const exit = await page.evaluate("({ pos: [$gamePlayer.x, $gamePlayer.y], valid: $gameMap.isValid($gamePlayer.x, $gamePlayer.y), canWalk: [2, 4, 6, 8].some(d => $gamePlayer.canPass($gamePlayer.x, $gamePlayer.y, d)) })");

    check(afterDoors.map === 11 && !afterDoors.eventRunning, "locked doors must not move the player");
    check(exit.valid && exit.canWalk, "the village exit must land on a walkable lobby tile");
    return { afterDoors, exit };
  } finally {
    stopBackend();
  }
};
