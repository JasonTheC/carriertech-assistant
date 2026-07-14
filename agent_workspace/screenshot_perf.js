
const puppeteer = require('/home/server/Desktop/Agent/agent_workspace/node_modules/puppeteer');

(async () => {
    const browser = await puppeteer.launch({
        headless: 'new',
        executablePath: '/usr/bin/google-chrome-stable',
        args: ['--no-sandbox', '--disable-setuid-sandbox', '--disable-gpu']
    });
    
    const page = await browser.newPage();
    await page.setViewport({ width: 1920, height: 1080 });
    
    // Clear cache and reload
    await page.goto('http://localhost:8000', { waitUntil: 'domcontentloaded', timeout: 15000 });
    
    // Wait for loading to finish
    try {
        await page.waitForFunction(() => {
            const loading = document.getElementById('loading');
            return loading && loading.style.display === 'none';
        }, { timeout: 20000 });
    } catch(e) {
        console.log('Loading wait timed out');
    }
    
    // Wait for game to stabilize
    await new Promise(r => setTimeout(r, 5000));
    
    // Take screenshot
    await page.screenshot({ path: '/home/server/Desktop/Agent/agent_workspace/screenshot_perf.png', fullPage: false });
    console.log('Screenshot taken');
    
    // Get performance metrics
    const debug = await page.evaluate(() => {
        const game = window.game;
        if (!game) return { error: 'no game' };
        return {
            terrainCount: Object.keys(game.terrain).length,
            npcCount: Object.keys(game.npcs).length,
            buildingCount: game.buildings.length,
            treeCount: game.trees.length,
            villageCount: game.villages.length,
            playerX: game.player.x,
            playerY: game.player.y,
            cameraZoom: game.camera.zoom,
            mapSize: game.mapSize,
            timeOfDay: game.timeOfDay,
            day: game.day,
            fps: game.currentFps,
            hasCache: !!game.terrainCacheCanvas,
        };
    });
    
    console.log('Debug:', JSON.stringify(debug, null, 2));
    
    await browser.close();
})().catch(err => {
    console.error('Error:', err.message);
    process.exit(1);
});
