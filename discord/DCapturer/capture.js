"use strict";

// Runs in the renderer. Discord may normalize a message URL to its channel URL.
function measure(channelPath, elementId) {
    if (location.pathname !== channelPath && !location.pathname.startsWith(channelPath + "/")) {
        return null;
    }
    const el = document.getElementById(elementId);
    if (!el) return null;
    const box = el.getBoundingClientRect();
    const x = Math.ceil(box.left), y = Math.ceil(box.top);
    const width = Math.floor(box.right) - x, height = Math.floor(box.bottom) - y;
    if (width <= 0 || height <= 0 || x < 0 || y < 0 ||
        x + width > innerWidth || y + height > innerHeight) return null;
    if (!el.contains(document.elementFromPoint(x + width / 2, y + height / 2))) return null;
    return { x, y, width, height };
}

function sameRect(a, b) {
    return a && b && a.x === b.x && a.y === b.y && a.width === b.width && a.height === b.height;
}

async function capture(contents, { guildId, channelId, messageId }) {
    const path = `/channels/${guildId}/${channelId}`;
    const id = `chat-messages-${channelId}-${messageId}`;
    const readRect = () => contents.executeJavaScript(
        `(${measure.toString()})(${JSON.stringify(path)}, ${JSON.stringify(id)})`
    );
    await contents.executeJavaScript(`
        history.pushState({}, "", ${JSON.stringify(`${path}/${messageId}`)});
        window.dispatchEvent(new PopStateEvent("popstate"));
    `);
    // Measure after layout settles, not when the message first enters the DOM.
    const deadline = Date.now() + 10000;
    let previous = null, stableSince = 0;
    while (Date.now() < deadline) {
        const rect = await readRect();
        if (!sameRect(rect, previous)) {
            previous = rect;
            stableSince = Date.now();
        } else if (Date.now() - stableSince >= 800) {
            const image = await contents.capturePage(rect);
            // Drop the frame if navigation or layout changed during capture.
            if (!image.isEmpty() && sameRect(rect, await readRect())) return image.toPNG();
            return null;
        }
        await new Promise(resolve => setTimeout(resolve, 100));
    }
    return null;
}

function createCaptureHandler(contents) {
    let tail = Promise.resolve();
    let pending = 0;
    return async (req, res) => {
        const { guildId, channelId, messageId } = req.params;
        const validId = value => /^\d{1,20}$/.test(value);
        if ((guildId !== "@me" && !validId(guildId)) || !validId(channelId) || !validId(messageId)) {
            return res.status(400).send("Invalid message identifier");
        }
        if (pending >= 8) return res.status(503).send("Capture queue full");
        pending++;
        // One window: serialize navigation, settling, capture AND validation.
        const job = tail.then(() => res.destroyed ? null : capture(contents, req.params));
        tail = job.catch(() => {});
        try {
            const png = await job;
            if (res.destroyed) return;
            if (!png) return res.status(404).send("Message not visible or changed");
            res.set("Cache-Control", "no-store");
            res.contentType("image/png");
            res.send(png);
        } catch {
            if (!res.destroyed && !res.headersSent) res.status(503).send("Capture unavailable");
        } finally {
            pending--;
        }
    };
}

module.exports = { createCaptureHandler };
