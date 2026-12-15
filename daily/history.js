const seen=new Set()
for(let i=0;i<16;i++){
 for(const url of await page.evaluate(()=>location.pathname==='/history'?Array.from(document.querySelectorAll('a[href*="/shows/"],a[href*="/movies/"]')).map(a=>a.href):[]))
 if(url.includes('episode=')||url.includes('/movies/')) seen.add(url)
 if(seen.size)await browse('scroll','down','1550')
 await new Promise(resolve=>setTimeout(resolve,450))
}
const counts={}
for(const url of seen){const slug=url.split('/')[4].split('?')[0];if(/^[a-z0-9-]+$/.test(slug))counts[slug]=(counts[slug]||0)+1}
return JSON.stringify(counts)
