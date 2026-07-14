
const puppeteer = require('puppeteer');
(async () => {
    const browser = await puppeteer.launch({headless:'new',args:['--no-sandbox','--disable-setuid-sandbox','--disable-gpu']});
    const page = await browser.newPage();
    await page.setViewport({width:1920,height:1080});
    const errors=[];
    page.on('console',msg=>{if(msg.type()==='error')errors.push(msg.text());});
    page.on('pageerror',err=>{errors.push(err.message);});
    try{await page.goto('http://localhost:8000',{waitUntil:'networkidle0',timeout:10000});}catch(e){console.log('Nav:',e.message);}
    await new Promise(r=>setTimeout(r,3000));
    const data=await page.evaluate(()=>{
        const c=document.getElementById('game');if(!c)return{error:'no canvas'};
        const ctx=c.getContext('2d');const img=ctx.getImageData(960,540,10,10);
        const px=[];for(let i=0;i<img.data.length;i+=16)px.push([img.data[i],img.data[i+1],img.data[i+2]]);
        return{px,terrain:typeof state!=='undefined'?Object.keys(state.terrain||{}).length:0,npcs:typeof state!=='undefined'?(state.npcs||[]).length:0};
    });
    await page.screenshot({path:'/home/server/Desktop/Agent/oakhaven_valley/screenshots/puppeteer_shot.png',fullPage:false});
    console.log(JSON.stringify({errors,data},null,2));
    await browser.close();
})();
