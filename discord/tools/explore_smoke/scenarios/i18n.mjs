// The game follows the player's Yee Bot language: engine terms, story text, plugin UI and API answers.
//
//   SMOKE_SHOTS=<folder>   also save a screenshot of the portal dialogue in each language
import path from "node:path";
import {
  startBackend, stopBackend, post, gameUrl, check, installFakeDiscordSdk, IN_WORLD, ACTIVITY_ORIGIN,
} from "../harness.mjs";

const PORTAL_EVENT = 2; // the lobby portal: a three-line question with two choices
const EXPECTED = {
  "zh-TW": { level: "等級", send: "送出", question: "要前往管子世界嗎？", choices: ["好啊", "不要"], boss: "迷因大魔王", hint: "準備完成" },
  en: { level: "Level", send: "Send", question: "Head to the Pipe World?", choices: ["Sure", "No"], boss: "The Meme Demon Lord", hint: "Ready" },
  ja: { level: "レベル", send: "送信", question: "パイプの世界へ行きますか？", choices: ["いいよ", "やめとく"], boss: "ミーム魔王", hint: "準備完了" },
};
const questName = "DiscordExploreBridge.request('/api/explore/quests').then(d => d.quests.find(q => q.id === 'vill_boss').name)";

export default async (page) => {
  const out = {};
  try {
    const boot = await startBackend();
    await installFakeDiscordSdk(page);
    const url = gameUrl(boot.build, "instance_id=smoke&frame_id=smoke&platform=desktop", ACTIVITY_ORIGIN);

    for (const [setting, locale] of [["auto", "zh-TW"], ["en", "en"], ["ja", "ja"]]) {
      const expected = EXPECTED[locale];
      await post(`/__test/set-locale/${setting}`);
      await page.navigate(url);
      await page.waitFor(IN_WORLD, 90000, `reach the world (${locale})`);

      const seen = {
        locale: await page.evaluate("ExploreI18n.locale()"),
        level: await page.evaluate("TextManager.level"),
        hint: await page.evaluate("ExploreI18n.translate('準備完成')"),
        boss: await page.evaluate(questName),
      };
      await page.waitFor("!!document.getElementById('ec-send')", 10000, "chat panel created");
      seen.send = await page.evaluate("document.getElementById('ec-send').textContent");

      await page.evaluate(`$gameMap.event(${PORTAL_EVENT}).start(); 0`);
      await page.waitFor("$gameMessage.isChoice() && SceneManager._scene._messageWindow.isOpen()", 15000, "portal dialogue shown");
      seen.question = (await page.evaluate("$gameMessage.allText()")).split("\n")[0];
      seen.choices = await page.evaluate("$gameMessage.choices()");
      if (process.env.SMOKE_SHOTS) {
        await page.sleep(1200); // let the text finish typing
        await page.screenshot(path.join(process.env.SMOKE_SHOTS, `i18n-${locale}.png`));
      }
      out[locale] = seen;

      check(seen.locale === locale, `the game uses the player's bot language (${locale})`);
      for (const key of ["level", "hint", "boss", "send", "question"]) {
        check(seen[key] === expected[key], `${key} is shown in ${locale}: ${JSON.stringify(seen[key])}`);
      }
      check(JSON.stringify(seen.choices) === JSON.stringify(expected.choices), `choices are shown in ${locale}`);
    }
    return out;
  } finally {
    stopBackend();
  }
};
