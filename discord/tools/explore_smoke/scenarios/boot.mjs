// Dev-mode boot (no Discord, no socket): the game reaches the lobby without a click, the
// Effekseer runtime is loaded afterwards, and a stock animation still renders its effect.
// Set SMOKE_SHOTS=<dir> to keep screenshots.
import path from "node:path";
import { startBackend, stopBackend, gameUrl, check, ON_MAP, IN_WORLD } from "../harness.mjs";

export default async (page) => {
  const shots = process.env.SMOKE_SHOTS;
  const shot = (name) => (shots ? page.screenshot(path.join(shots, `${name}.png`)) : null);
  try {
    const backend = await startBackend();
    await page.navigate(gameUrl(backend.build));

    await page.waitFor(`typeof $gameMap !== 'undefined' && $gameMap && $gameMap.mapId() === 3 && ${ON_MAP}`, 60000, "wait room");
    const wasmBeforeWorld = page.requests.some((r) => r.url.includes("effekseer.wasm"));
    const effekseerAtBoot = await page.evaluate("!!Graphics.effekseer");
    await page.waitFor(IN_WORLD, 60000, "reach the world without clicking");
    const controllableMs = await page.evaluate("Math.round(performance.now())");
    const marks = await page.evaluate("ExploreTelemetry.snapshot()");
    const landed = await page.evaluate("({ map: $gameMap.mapId(), pos: [$gamePlayer.x, $gamePlayer.y], canMove: $gamePlayer.canMove() })");
    await shot("1-arrived");

    await page.waitFor("!!Graphics.effekseer", 30000, "deferred Effekseer context");
    await page.evaluate("$gameTemp.requestAnimation([$gamePlayer], 3)");
    await page.waitFor("Object.values(EffectManager._cache).some(e => e && e.isLoaded)", 20000, "effect loaded");
    await page.waitFor("SceneManager._scene._spriteset._animationSprites.some(s => s._handle && s._handle.exists)", 10000, "effect playing");
    await page.sleep(250);
    await shot("2-animation");
    await page.waitFor("SceneManager._scene._spriteset._animationSprites.length === 0", 20000, "animation finished");
    await page.sleep(300);
    await shot("3-after-animation");

    const before = await page.evaluate("[$gamePlayer.x, $gamePlayer.y]");
    await page.evaluate("$gamePlayer.moveStraight(2); 0");
    await page.waitFor("!$gamePlayer.isMoving()", 5000, "step finished");
    const after = await page.evaluate("[$gamePlayer.x, $gamePlayer.y]");

    check(!wasmBeforeWorld && !effekseerAtBoot, "Effekseer must not be loaded before the world is reached");
    check(landed.map === 1 && landed.canMove, "land in the lobby and be able to move");
    check(after[1] === before[1] + 1, "the player can walk after the late Effekseer init");
    return {
      marks, controllableMs, landed,
      gateToReadyMs: marks.ready - marks.gate,
      authToControllableMs: controllableMs - marks.auth,
      moved: { before, after },
    };
  } finally {
    stopBackend();
  }
};
