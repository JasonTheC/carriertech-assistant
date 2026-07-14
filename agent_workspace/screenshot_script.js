
const puppeteer = require('puppeteer');

(async () => {
  const browser = await puppeteer.launch({
    executablePath: '/opt/google/chrome/google-chrome',
    headless: 'new',
    args: ['--no-sandbox', '--disable-setuid-sandbox']
  });
  
  const page = await browser.newPage();
  await page.setViewport({ width: 1920, height: 1080 });
  
  // Navigate and wait for full load
  await page.goto('http://localhost:8000', { waitUntil: 'load', timeout: 30000 });
  
  // Wait for canvas to resize properly
  await new Promise(r => setTimeout(r, 5000));
  
  // Check canvas dimensions
  const canvasInfo = await page.evaluate(() => {
    const canvas = document.getElementById('gameCanvas');
    return {
      width: canvas ? canvas.width : 0,
      height: canvas ? canvas.height : 0,
      exists: !!canvas,
      bodyWidth: document.body.clientWidth,
      bodyHeight: document.body.clientHeight,
      loadingVisible: document.getElementById('loading') ? document.getElementById('loading').style.display : 'unknown'
    };
  });
  console.log('Canvas info:', JSON.stringify(canvasInfo));
  
  // Check pixel data on canvas
  const pixelData = await page.evaluate(() => {
    const canvas = document.getElementById('gameCanvas');
    if (!canvas) return 'no canvas';
    const ctx = canvas.getContext('2d');
    const data = ctx.getImageData(canvas.width/2, canvas.height/2, 1, 1).data;
    return `rgba(${data[0]},${data[1]},${data[2]},${data[3]})`;
  });
  console.log('Center pixel:', pixelData);
  
  // Check console errors
  const errors = await page.evaluate(() => {
    return window.__errors || [];
  });
  
  // Take screenshot
  await page.screenshot({ path: '/home/server/Desktop/Agent/agent_workspace/screenshot1.png', fullPage: false });
  console.log('Screenshot 1 saved');
  
  await browser.close();
})();
