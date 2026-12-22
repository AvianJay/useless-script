const { app, BrowserWindow } = require("electron");
const express = require("express");
const fs = require("fs");
const path = require("path");
const { createCaptureHandler } = require("./capture");

const configPath = path.join(__dirname, "config.json");
const config = JSON.parse(fs.readFileSync(configPath, "utf-8"));

let win;

app.whenReady().then(async () => {
    win = new BrowserWindow({
        show: !config.hide,
        width: 1200,
        height: 800,
        webPreferences: {
            preload: __dirname + "/preload.js",
            offscreen: config.hide
        }
    });

    win.loadURL("https://discord.com/channels/@me");

    if (config.token) {
        await win.webContents.executeJavaScript(`
            (function login(token) {
                function _login(token) {
                    setInterval(() => {
                    document.body.appendChild(document.createElement("iframe")).contentWindow.localStorage.token = '"' + token + '"';
                    }, 50);
                    setTimeout(() => {
                    location.reload();
                    }, 2500);
                }
                _login("${config.token}");
            })("${config.token}");
        `);
    }

    // 起 Express Server
    const server = express();

    server.get("/screenshot/:guildId/:channelId/:messageId", createCaptureHandler(win.webContents));

    server.listen(3000, () =>
        console.log("Server running on http://localhost:3000")
    );
});
