const delay=ms=>new Promise(r=>setTimeout(r,ms))
for(let n=0;n<16;n++){
 const data=await page.evaluate(profile=>{
  if(location.pathname!==profile.path||!Array.from(document.querySelectorAll('img[alt]')).some(img=>img.alt.includes(profile.display)))return null
  return Array.from(document.querySelectorAll('a[href*="view=episode"]')).map(a=>{
   const u=new URL(a.href), text=a.parentElement.innerText.split('\n').filter(Boolean)
   return {slug:u.pathname.split('/')[2],name:text[text.length-2],season:u.searchParams.get('season'),episode:u.searchParams.get('episode'),img:a.parentElement.querySelector('img')?.src}
  },lettoTraktProfile)
 })
 if(data?.length)return JSON.stringify(data.slice(0,12))
 await delay(500)
}
throw Error('Trakt progress unavailable')
