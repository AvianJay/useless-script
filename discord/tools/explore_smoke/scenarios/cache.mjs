// Asset caching through a Discord-like proxy. The mock backend's /__discord/ stands in for the
// Activity origin: root mapping "/" -> /explore, and the proxy follows redirects itself, so the
// page stays at /__discord/. Every game asset must still come from the commit-versioned path
// with an immutable Cache-Control, both through the proxy and when /explore/ is opened directly.
import { startBackend, stopBackend, ORIGIN, check, ON_MAP } from "../harness.mjs";

const WAIT_ROOM = `typeof $gameMap !== 'undefined' && $gameMap && $gameMap.mapId() === 3 && ${ON_MAP}`;

async function load(page, root, build) {
  page.requests.length = 0;
  await page.navigate(`${ORIGIN}${root}`);
  await page.waitFor(WAIT_ROOM, 90000, `wait room via ${root}`);
  const where = await page.evaluate("({ path: location.pathname, base: document.baseURI })");
  const versioned = `${root}build/${build}/`;
  const ours = page.requests.filter((r) => new URL(r.url).pathname.startsWith(root));
  const documents = ours.filter((r) => r.type === "Document");
  const assets = ours.filter((r) => r.type !== "Document");
  const uncached = assets
    .filter((r) => !new URL(r.url).pathname.startsWith(versioned) || r.status !== 200 || !r.cacheControl.includes("immutable"))
    .map((r) => `${new URL(r.url).pathname} ${r.status} ${r.cacheControl}`);
  return {
    where,
    documentCacheControl: documents.map((r) => r.cacheControl),
    assets: assets.length,
    uncached: uncached.slice(0, 8),
    uncachedCount: uncached.length,
  };
}

export default async (page) => {
  try {
    const backend = await startBackend();
    const proxied = await load(page, "/__discord/", backend.build);
    const direct = await load(page, "/explore/", backend.build);

    for (const [label, run, root] of [["proxied", proxied, "/__discord/"], ["direct", direct, "/explore/"]]) {
      check(run.uncachedCount === 0, `${label}: every asset is versioned and immutable (${run.uncachedCount} not: ${run.uncached.join(" | ")})`);
      check(run.assets >= 20, `${label}: enough assets were checked`);
      check(run.where.path === root, `${label}: the page stays at ${root}`);
      check(run.where.base === `${ORIGIN}${root}build/${backend.build}/`, `${label}: <base> points at the versioned build`);
      check(run.documentCacheControl.length === 1 && run.documentCacheControl[0].includes("no-store"), `${label}: the entry page is not cached`);
    }
    return { proxied, direct };
  } finally {
    stopBackend();
  }
};
