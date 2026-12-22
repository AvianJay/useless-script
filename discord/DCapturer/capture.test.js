"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { createCaptureHandler } = require("./capture");

function request(channelId) {
    return { params: { guildId: "9", channelId, messageId: "42" } };
}

function response() {
    return {
        status(code) { this.code = code; return this; },
        set() {}, contentType() {},
        send(value) { this.value = value; },
    };
}

// Run only the renderer functions emitted by capture.js against an in-memory DOM.
function fakeWindow() {
    const location = { pathname: "" };
    let measurements = 0;
    const entries = [];
    const element = {
        contains: node => node === element,
        getBoundingClientRect() {
            const top = measurements++ < 2 ? 40 : 180;
            return { left: 10, top, right: 110, bottom: top + 80 };
        },
    };
    const document = {
        getElementById(id) {
            return id === `chat-messages-${location.pathname.split("/")[3]}-42` ? element : null;
        },
        elementFromPoint: () => element,
    };
    return {
        location, entries,
        async executeJavaScript(code) {
            if (code.includes("history.pushState")) {
                location.pathname = code.match(/\/channels\/\d+\/\d+\/\d+/)[0];
                entries.push(location.pathname);
                return;
            }
            return new Function("document", "location", "innerWidth", "innerHeight", `return ${code}`)(
                document, location, 1200, 800,
            );
        },
        async capturePage(rect) {
            assert.deepEqual(rect, { x: 10, y: 180, width: 100, height: 80 });
            const path = location.pathname;
            entries.push(`capture:${path}`);
            return { isEmpty: () => false, toPNG: () => path };
        },
    };
}

test("concurrent requests serialize the entire operation and remeasure moved messages", async () => {
    const win = fakeWindow();
    const handler = createCaptureHandler(win);
    const a = response(), b = response();
    await Promise.all([handler(request("1"), a), handler(request("2"), b)]);
    assert.equal(a.value, "/channels/9/1/42");
    assert.equal(b.value, "/channels/9/2/42");
    assert.deepEqual(win.entries, [a.value, `capture:${a.value}`, b.value, `capture:${b.value}`]);
});

test("renderer errors do not stall the queue; a changed target discards the frame", async () => {
    const win = fakeWindow();
    const handler = createCaptureHandler(win);
    const a = response(), b = response();
    const capture = win.capturePage.bind(win);
    win.capturePage = async rect => {
        if (win.location.pathname === "/channels/9/1/42") throw new Error("fixture");
        const frame = await capture(rect);
        win.location.pathname = "/channels/9/3/42";
        return frame;
    };
    await Promise.all([handler(request("1"), a), handler(request("2"), b)]);
    assert.equal(a.code, 503);
    assert.equal(b.code, 404);
});
