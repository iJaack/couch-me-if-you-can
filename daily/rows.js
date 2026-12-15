for(let n=0;n<6;n++){
 const data=await page.evaluate(()=>{
  const labels=/^(continue watching|keep watching|resume watching|continue playing|continua a guardare|continua la visione|riprendi a guardare|riprendi la visione|continua a vedere|continua a giocare|riprendi|prosegui la visione|stai guardando|in visione)(?:\s*[:›>]| (?:for|per) LETTO_EXPECTED_VIEWER$|$)/i
  const heading=[...document.querySelectorAll('h1,h2,h3,h4,[role=heading],span,a')].find(e=>e.offsetWidth&&labels.test((e.innerText||'').trim())&&e.innerText.length<60)
  const origin=location.hostname
  const info=document.body.innerText.slice(0,3500)
  const profiles=Array.from(document.querySelectorAll('header [aria-label],header img[alt],nav img[alt]')).map(e=>e.ariaLabel||e.alt||'')
  if(profiles.some(s=>/\bLETTO_BLOCKED_VIEWER\b/i.test(s)))return {origin,state:'other profile'}
  const state=/who.s watching|chi guarda|chi sta guardando|seleziona (un |il )?profilo|choose a profile/i.test(info)?'picker':/\b(accedi|login|sign in|log in|registrati)\b/i.test(info)?'login':'no row'
  if(state==='picker'||state==='login')return {origin,state}
  if(!profiles.some(s=>/^(?:LETTO_EXPECTED_VIEWER|(?=.*\bLETTO_EXPECTED_VIEWER\b)(?=.*\b(?:profile|profilo|account|utente)\b).{1,85})$/i.test(s.trim()))&&!/^(?:continue watching for|continua a guardare per) LETTO_EXPECTED_VIEWER$/i.test(heading?.innerText||''))return {origin,state:state==='login'?state:'unconfirmed profile'}
  if(!heading)return {origin,state}
  if(/ (?:for|per) (?!LETTO_EXPECTED_VIEWER$)/i.test(heading.innerText))return {origin,state:'other profile'}
  let box=heading.parentElement
  for(let i=0;i<6&&box&&box!==document.body;i++,box=box.parentElement){
   if(box.querySelectorAll('h2,h3,[role=heading]').length>1)break
   const cards=[...box.querySelectorAll('a[href],button,[role=link],[role=button]')].filter(a=>a.offsetWidth&&a.querySelector('img,progress,[role=progressbar]'))
   if(!cards.length)continue
   const rows=[]
   for(const a of cards){
     const img=a.querySelector('img')
     const name=(img?.alt||a.getAttribute('aria-label')||a.title||a.innerText||'').split('\n')[0].replace(/^(play|watch|resume|riproduci|guarda|riprendi)[: ]+/i,'').trim()
     if(!name||name.length>100||/^(more info|play|resume|details|dettagli|riproduci|show more|see all|vedi tutto|poster|image)$/i.test(name))continue
     const progress=a.querySelector('progress,[role=progressbar]')
     const match=(a.innerText+' '+a.getAttribute('aria-label')).match(/S(?:eason|tagione)?\s*(\d{1,3})\s*[:·,• -]*E(?:pisode|pisodio|p)?\s*(\d{1,4})/i)
     rows.push({name,progress:(match?match[0]:'')+' '+(progress?.getAttribute('aria-valuenow')||progress?.value||''),path:a.pathname||''})
   }
   if(rows.length)return {origin,state:'ok',rows:rows.slice(0,8)}
  }
  return {origin,state:'unreadable'}
 })
 if(['ok','picker','other profile'].includes(data.state)||n===5)return JSON.stringify(data)
 await new Promise(resolve=>setTimeout(resolve,650))
}
