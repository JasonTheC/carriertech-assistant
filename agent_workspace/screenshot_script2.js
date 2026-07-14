
const puppeteer = require('puppeteer');

(async () => {
  const browser = await puppeteer.launch({
    executablePath: '/opt/google/chrome/google-chrome',
    headless: 'new',
    args: ['--no-sandbox', '--disable-setuid-sandbox']
  });
  
  const page = await browser.newPage();
  await page.setViewport({ width: 1920, height: 1080 });
  
  // Capture console messages
  page.on('console', msg => {
    if (msg.type() === 'error') console.error('PAGE ERROR:', msg.text());
  });
  
  await page.goto('http://localhost:8000', { waitUntil: 'load', timeout: 30000 });
  
  // Wait for game to initialize
  await new Promise(r => setTimeout(r, 5000));
  
  // Simulate WASD movement - move diagonally down-right
  await page.keyboard.down('w');
  await page.keyboard.down('d');
  await new Promise(r => setTimeout(r, 2000));
  await page.keyboard.up('w');
  await page.keyboard.up('d');
  
  // Wait for camera to follow
  await new Promise(r => setTimeout(r, 2000));
  
  // Take screenshot after movement
  await page.screenshot({ path: '/home/server/Desktop/Agent/agent_workspace/screenshot2.png', fullPage: false });
  console.log('Screenshot 2 saved (after WASD movement)');
  
  // Check stats
  const stats = await page.evaluate(() => {
    return {
      fps: document.getElementById('statFps')?.textContent || 'N/A',
      npcs: document.getElementById('statNpcs')?.textContent || 'N/A',
      camera: document.getElementById('statCamera')?.textContent || 'N/A',
      player: document.getElementById('statPlayer')?.textContent || 'N/A',
      zoom: document.getElementById('statZoom')?.textContent || 'N/A'
    };
  });
  console.log('Stats:', JSON.stringify(stats));
  
  await browser.close();
})();
