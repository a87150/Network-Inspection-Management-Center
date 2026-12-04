/* 浏览器测试的启动入口。
   本地 Windows 用系统自带的 Edge（channel: msedge，不额外下载浏览器）；
   CI 是 Ubuntu，没有 Edge，用 `npx playwright install chromium` 装的那份。
   也允许用 PLAYWRIGHT_CHANNEL 显式指定。 */
const {chromium} = require('playwright');

function channelFor() {
    const explicit = process.env.PLAYWRIGHT_CHANNEL;
    // PLAYWRIGHT_CHANNEL=default 强制用 Playwright 自带 chromium，用来在 Windows
    // 上复现 CI（Ubuntu 无 Edge）那条路径。
    if (explicit === 'default') return null;
    if (explicit) return explicit;
    return process.platform === 'win32' ? 'msedge' : null;
}

async function launchBrowser() {
    const channel = channelFor();
    return chromium.launch(channel ? {channel, headless: true} : {headless: true});
}

module.exports = {launchBrowser, channelFor};
