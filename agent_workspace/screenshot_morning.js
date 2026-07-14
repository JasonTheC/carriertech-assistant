
const puppeteer = require('/home/server/Desktop/Agent/agent_workspace/node_modules/puppeteer');

(async () => {
    const browser = await puppeteer.launch({
        headless: 'new',
        executablePath: '/usr/bin/google-chrome-stable',
        args: ['--no-sandbox', '--disable-setuid-sandbox', '--disable-gpu']
    });
    
    const page = await browser.newPage();
    await page.setViewport({ width: 1920, height: 1080 });
    
    // Intercept WS messages to freeze time at morning
    await page.evaluateOnNewDocument(() => {
        const origSend = WebSocket.prototype.send;
        WebSocket.prototype.send = function(...args) {
            // Let terrain and world data through but block state updates after first one
            return origSend.apply(this, args);
        };
    });
    
    await page.goto('http://localhost:8000', { waitUntil: 'domcontentloaded', timeout: 15000 });
    
    try {
        await page.waitForFunction(() => {
            const loading = document.getElementById('loading');
            return loading && loading.style.display === 'none';
        }, { timeout: 20000 });
    } catch(e) {}
    
    // Immediately freeze time and take screenshot
    await page.evaluate(() => {
        window.game.timeOfDay = 0.25; // 10 AM - bright morning
    });
    
    // Take screenshot immediately before next state update overwrites time
    await new Promise(r => setTimeout(r, 100));
    
    await page.screenshot({ path: '/home/server/Desktop/Agent/agent_workspace/screenshot_morning.png', fullPage: false });
    console.log('Morning screenshot taken');
    
    const debug = await page.evaluate(() => {
        const game = window.game;
        return {
            fps: game.currentFps,
            npcCount: Object.keys(game.npcs).length,
            timeOfDay: game.timeOfDay,
            hasCache: !!game.terrainCacheCanvas,
        };
    });
    
    console.log('Debug:', JSON.stringify(debug));
    await browser.close();
})().catch(err => {
    console.error('Error:', err.message);
    process.exit(1);
});
