// The game follows the player's Yee Bot language: engine terms, story text, plugin UI and API answers.
//
//   SMOKE_SHOTS=<folder>   also save a screenshot of the portal dialogue in each language
import path from "node:path";
import {
  startBackend, stopBackend, post, gameUrl, check, installFakeDiscordSdk, IN_WORLD, ACTIVITY_ORIGIN, walkToLobby,
} from "../harness.mjs";

const PORTAL_EVENT = 2; // the lobby portal: a three-line question with two choices
const EXPECTED = {
  "zh-TW": { level: "等級", send: "送出", question: "要前往管子世界嗎？", choices: ["好啊", "不要"], boss: "迷因大魔王", hint: "準備完成" },
  en: { level: "Level", send: "Send", question: "Head to the Pipe World?", choices: ["Sure", "No"], boss: "The Meme Demon Lord", hint: "Ready" },
  ja: { level: "レベル", send: "送信", question: "パイプの世界へ行きますか？", choices: ["いいよ", "やめとく"], boss: "ミーム魔王", hint: "準備完了" },
};
const questName = "DiscordExploreBridge.request('/api/explore/quests').then(d => d.quests.find(q => q.id === 'vill_boss').name)";
// Holds back i18n/en.json by 2.5 s and records when the chat panel was built and what it said then.
const SLOW_EN_CATALOG = `(() => {
  const realFetch = window.fetch.bind(window);
  window.__slowCatalog = { builtAt: null, builtIn: null, servedAt: null };
  window.fetch = (input, init) => {
    const url = typeof input === "string" ? input : input.url;
    const answer = realFetch(input, init);
    if (!/i18n\\/en\\.json/.test(url)) return answer;
    return answer.then((response) => new Promise((resolve) => setTimeout(() => {
      window.__slowCatalog.servedAt = performance.now();
      resolve(response);
    }, 2500)));
  };
  new MutationObserver(() => {
    const send = document.getElementById("ec-send");
    if (window.__slowCatalog.builtAt === null && send) {
      window.__slowCatalog.builtAt = performance.now();
      window.__slowCatalog.builtIn = { send: send.textContent };
    }
  }).observe(document, { childList: true, subtree: true }); // documentElement doesn't exist yet
})();`;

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
      await walkToLobby(page); // 沒有伺服器的啟動（私訊）先落在自己的房間；傳送門在大廳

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

    // The language file can arrive after the socket (Discord's proxy is slower than our socket): the
    // chat panel and the map editor get built in the language guessed at boot (here ja, remembered from
    // the last launch) and must switch once the player's language arrives. Found in the live test,
    // where they stayed in Chinese next to an English status panel.
    await page.send("Page.addScriptToEvaluateOnNewDocument", { source: SLOW_EN_CATALOG });
    await post("/__test/set-locale/en");
    await page.navigate(url);
    await page.waitFor(IN_WORLD, 90000, "reach the world (slow language file)");
    const slow = await page.evaluate(`({ ...window.__slowCatalog, locale: ExploreI18n.locale(),
      chatTitle: document.querySelector('#explore-chat-panel [data-i18n]').textContent,
      send: document.getElementById('ec-send').textContent,
      placeholder: document.getElementById('ec-input').placeholder,
      chatButton: document.getElementById('explore-chat-toggle').title,
      eraser: document.getElementById('ee-eraser').textContent,
      editorButton: document.getElementById('ee-launcher').title })`);
    out.slowCatalog = slow;
    check(slow.builtAt !== null && slow.servedAt !== null && slow.builtAt < slow.servedAt,
      `the panels were built before the language file arrived, so this checks the switch (got ${JSON.stringify(slow)})`);
    check(slow.builtIn.send === "送信", `the panels started in the guessed language (got ${JSON.stringify(slow.builtIn)})`);
    check(slow.locale === "en" && slow.chatTitle === "💬 Chat" && slow.send === "Send" && slow.placeholder === "Say something..."
      && slow.chatButton === "Chat" && slow.eraser === "🧽 Eraser" && slow.editorButton === "Map Editor",
      `the chat panel and the map editor switched to English (got ${JSON.stringify(slow)})`);
    return out;
  } finally {
    stopBackend();
  }
};
