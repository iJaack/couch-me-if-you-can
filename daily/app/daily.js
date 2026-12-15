// Treat the refresh as data. Launch targets and all paths stay under app control.
window.upNext = function (base, live) {
  'use strict';
  var saved, pending, serial=0;
  var providers={
    'provider-max':['HBO Max','com.wbd.stream'],
    'provider-netflix':['Netflix','netflix'],
    'provider-disney':['Disney+','com.disney.disneyplus-prod'],
    'provider-prime':['Prime Video','amazon'],
    'provider-apple':['Apple TV','com.apple.appletv'],
    'provider-now':['NOW','com.atlas.tv'],
    'provider-rai':['RaiPlay','it.rainet.raiplay'],
    'provider-mediaset':['Mediaset Infinity','com.5412449.198417'],
    'provider-dazn':['DAZN','dazn'],
    'provider-stremio':['Stremio','io.strem.tv'],
    'provider-youtube':['YouTube','youtube.leanback.v4'],
    'provider-twitch':['Twitch','tv.twitch.tv.starshot.lg'],
    'the-big-bang-theory':['HBO Max','com.wbd.stream'],
    'georgie-mandy-s-first-marriage':['HBO Max','com.wbd.stream'],
    'ranma1-2':['Netflix','netflix','81171925'],
    'lupin':['Netflix','netflix','80994082'],
    'minimum-wage-2026':['Netflix','netflix','82193667'],
    'the-lord-of-the-rings-the-rings-of-power':['Prime Video','amazon'],
    'midnight-diner-tokyo-stories':['Netflix','netflix','80113541'],
    'only-murders-in-the-building':['Disney+','com.disney.disneyplus-prod'],
    'the-simpsons':['Disney+','com.disney.disneyplus-prod'],
    'ted-lasso':['Apple TV','com.apple.appletv']
  };
  function title(r,provider) {
    if(typeof r.name!=='string'||!r.name.trim()||r.name.length>110)throw Error('name');
    var item={name:r.name,source:provider[0],app:provider[1],color:'#214761'};
    if(provider[2]){
      if(!/^[0-9]{7,9}$/.test(provider[2]))throw Error('id');
      item.params={contentTarget:'m=https://www.netflix.com/title/'+provider[2]+'&source_type=4'};
    }
    if(typeof r.jpeg==='string' && r.jpeg.length<150000 && /^\/9j\/[A-Za-z0-9+/]+=*$/.test(r.jpeg))item.art='data:image/jpeg;base64,'+r.jpeg;
    return item;
  }
  function release(r,t){
    var age=Date.now()-Date.parse(r.fresh+'T00:00:00Z');
    if(!Number.isInteger(r.season)||r.season<1||!Number.isInteger(r.episode)||r.episode<1||!(age>=0&&age<14*86400000))return false;
    t.badge=r.episode===1&&r.season>1?'New season':'New episode';
    t.episode='S'+r.season+' · E'+r.episode;
    return true;
  }
  function offerTarget(service,id,kind){
    if(service==='netflix'&&/^[0-9]{7,9}$/.test(id))
      return {contentTarget:'m=https://www.netflix.com/title/'+id+'&source_type=4'};
    if(service==='prime'&&/^amzn1\.dv\.gti\.[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/.test(id))
      return {contentTarget:id};
    if(service==='apple'&&/^umc\.cmc\.[a-z0-9]{16,32}$/.test(id))
      return {contentTarget:'https://tv.apple.com/it/'+(kind==='movie'?'movie':'show')+'/'+id};
  }
  function searchCard(r){
    if(!r||!Number.isInteger(r.trakt)||r.trakt<=0||['movie','show'].indexOf(r.type)<0||
       typeof r.name!=='string'||!r.name.trim()||r.name.length>110)return null;
    var t=title(r,['',null]);
    t.key=r.type+'-'+r.trakt;
    t.year=Number.isInteger(r.year)?r.year:null;
    t.type=r.type==='movie'?'Film':'Series';
    if(typeof r.poster==='string'&&/^https:\/\/media\.trakt\.tv\/(movies|shows)\/\d+\/(medium|thumb)\/poster\.webp$/.test(r.poster))t.poster=r.poster;
    var offers=Array.isArray(r.offers)?r.offers.filter(function(o){return typeof o==='string';}):[];
    var labels=[], direct=false;
    offers.forEach(function(value){
      var bits=value.split(':'),service=bits[0],key='provider-'+service;
      if(!Object.prototype.hasOwnProperty.call(providers,key))return;
      var p=providers[key],target=offerTarget(service,bits[1]||'',r.type);
      if(labels.indexOf(p[0])<0)labels.push(p[0]);
      if(!t.app||!direct&&target){t.app=p[1];t.source=p[0];t.params=target;direct=!!target;}
    });
    var cached=r.cached;
    if(cached&&typeof cached.id==='string'&&/^(?:m-\d+|e-\d+-\d+-\d+)$/.test(cached.id)){
      t.cacheId=cached.id;
      if(Number.isInteger(cached.season)&&Number.isInteger(cached.episode))t.episode='S'+cached.season+' E'+cached.episode;
    }
    t.availability=labels.length?labels.join(' · ')+(direct?'':' · Open app'):
      Array.isArray(r.offers)?'No Italian listing':r.offers===null?'Availability unknown':'Checking availability…';
    return t;
  }
  function parse(data){
    if(!/^20\d\d-\d\d-\d\d$/.test(data.date)||!Array.isArray(data.up)||data.up.length>12||!data.picks.length||data.picks.length>40)throw Error('invalid');
    var up=data.up.map(function(r){
      if(r.episode!==undefined&&(!Number.isInteger(r.season)||!Number.isInteger(r.episode)||r.season<0||r.episode<1))throw Error('episode');
      var provider=Object.prototype.hasOwnProperty.call(providers,r.slug)?providers[r.slug]:['Apps',null];
      if(r.slug==='provider-netflix'&&r.netflix)provider=['Netflix','netflix',r.netflix];
      var stremio=!r.provider && !r.target && r.season>0 && r.episode &&
        (r.watchSource==='toastflix'||r.watchSource==='stremio');
      if(stremio)provider=providers['provider-stremio'];
      var t=title(r,provider);
      t.slug=r.slug;
      t.providerResume=!!r.provider;
      t.cacheLookup=typeof r.cacheLookup==='string'&&r.cacheLookup.length<280?
        r.cacheLookup:[r.slug||'',r.season||'',r.episode||'',r.name].join('|');
      if(r.provider)t.episode='Continue watching';
      else if(r.episode)t.episode='S'+r.season+' · E'+r.episode;
      t.description=r.provider?'Continue in '+t.source:r.episode?'Next on Trakt':'Continue with your streaming profile.';
      if(!r.provider&&release(r,t))t.description=t.badge+' · Aired '+r.fresh;
      if(stremio){
        t.action='Open Stremio';
        t.description=r.watchSource==='toastflix'?'Episode listed by ToastFlix':'Episode listed by Torrentio';
      }
      t.until=r.until;
      if(r.slug==='the-big-bang-theory'&&(!window.CONFIG||window.CONFIG.bundledArtwork!==false))t.art='bang.jpg';
      var a=r.target;
      if(!r.provider && r.season>0 && r.episode && Array.isArray(a) && a.length===4 &&
          a[0]===r.slug && a[1]===r.season && a[2]===r.episode && typeof a[3]==='string'){
        if(t.app==='netflix' && provider[2] && r.slug!=='provider-netflix' && /^[0-9]{8}$/.test(a[3])){
          t.series=t.params;
          t.params={contentTarget:'m=https://www.netflix.com/watch/'+a[3]+'&source_type=4'};
          t.action='Play episode on Netflix';
        }else if(r.slug==='the-lord-of-the-rings-the-rings-of-power' && r.season===3 &&
            /^amzn1\.dv\.gti\.[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/.test(a[3])){
          t.params={contentTarget:a[3]};
          t.action='Open episode on Prime Video';
        }
      }
      return t;
    });
    var picks=data.picks.map(function(r){
      if(Number.isInteger(r.fixed)){
        var original=base.filter(function(t){return t.name===r.name;})[0];
        if(!original)throw Error('unknown');
        if(original.name==='Shrinking'&&original.app==='com.apple.appletv')
          original.params={contentTarget:'https://tv.apple.com/it/show/umc.cmc.apzybj6eqf6pzccd97kev7bs'};
        return original;
      }
      if(!r.netflix)throw Error('missing');
      var t=title(r,['Netflix','netflix',r.netflix]);
      t.description='Trending in Italy on Netflix';
      return t;
    });
    var related=[];
    if(Array.isArray(data.collections))data.collections.slice(0,5).forEach(function(group){
      if(!group||!Array.isArray(group.cards)||typeof group.seed!=='string')return;
      if(group.seed&&!up.some(function(t){return t.name===group.seed;}))return;
      group.cards.slice(0,5).forEach(function(r){
        if(!r||typeof r.service!=='string'||!Object.prototype.hasOwnProperty.call(providers,'provider-'+r.service))return;
        if(typeof r.name!=='string'||!r.name.trim()||r.name.length>60)return;
        var provider=providers['provider-'+r.service];
        if(r.service==='netflix'&&typeof r.netflix==='string'&&/^[0-9]{7,9}$/.test(r.netflix))provider=['Netflix','netflix',r.netflix];
        var t=title(r,provider);
        if(r.service==='prime'||r.service==='apple')t.params=offerTarget(r.service,r[r.service],'show');
        var known=base.filter(function(b){return b.name===r.name && b.app===t.app;})[0];
        if(known){if(known.params)t.params=known.params;if(!t.art)t.art=known.art;}
        t.collection=group.seed?'Because you watched '+group.seed:'New episodes';
        t.description=typeof r.summary==='string'?r.summary.slice(0,118):'';
        if(!group.seed){
          if(!release(r,t))return;
          t.description=t.badge+' · Aired '+r.fresh;
        }
        related.push(t);
      });
    });
    if(Array.isArray(data.cinema))data.cinema.slice(0,6).forEach(function(r){
      if(!r||typeof r.name!=='string'||!r.name.trim()||r.name.length>48)return;
      var t=title(r,providers['provider-stremio']);
      t.collection='Stremio · Cinemeta';
      t.description=typeof r.summary==='string'?r.summary.slice(0,118):'';
      related.push(t);
    });
    return {up:up,related:related,picks:picks,date:data.date,guide:data.guide||{},cacheBase:data.cacheBase};
  }
  function load(onReady,onError){
    var req=new XMLHttpRequest(), ticket=++serial;
    req.onload=function(){
      try{
        if(ticket!==serial||req.responseText.length>2800000){if(onError)onError();return;}
        var result=parse(JSON.parse(req.responseText));
        if(!saved||saved.date<=result.date){
          pending=result;
          if(onReady)onReady(result.date);
        }
      }catch(ignore){if(onError)onError();}
    };
    req.onerror=function(){if(onError)onError();};
    try{req.open('GET','daily.json?v='+Date.now(),true);req.send();}catch(ignore){if(onError)onError();}
  }
  function library(){
    if(pending){saved=pending;pending=null;}
    var cache=window.lettoCache;
    cache.configure(saved&&saved.cacheBase);
    var up=[],rest=(saved?saved.picks:base).slice(),tv=live.slice(),used={};
    var premieres=cache.cards('watchlistShows','Watchlist',providers);
    var films=cache.cards('films','Watchlist',providers);
    var offline=cache.cards('pins','Keep offline',providers);
    var progress=cache.progress(), known=Object.create(null), promoted=Object.create(null);
    (saved?saved.up:[]).forEach(function(t){
      if(t.until&&Date.parse(t.until+'T00:00:00Z')<=Date.now())return;
      if(premieres.some(function(premiere){
        return premiere.slug===t.slug || (t.providerResume &&
          t.name.replace(/ · S\d+ E\d+(?: · Trakt .*)?$/,'').toLowerCase()===premiere.name.toLowerCase());
      }))return;
      t.up=true;up.push(t);
    });
    var list=[];
    function withProgress(t){
      var savedPosition=progress[cache.cardId(t)];
      return savedPosition?Object.assign({},t,{progress:savedPosition}):t;
    }
    function append(t){var k=':'+t.name.toLowerCase();if(!used[k]){used[k]=true;list.push(t);}}
    up.concat(films,offline).forEach(function(t){
      var id=cache.cardId(t);
      if(id&&!known[id])known[id]=t;
    });
    var premiereIds=premieres.map(cache.cardId);
    Object.keys(progress).sort(function(a,b){
      return (progress[b].updatedAt||0)-(progress[a].updatedAt||0);
    }).forEach(function(id){
      if(premiereIds.indexOf(id)>=0)return;
      var savedPosition=progress[id], t=known[id];
      if(!t){
        if(typeof savedPosition.name!=='string'||!savedPosition.name.trim()||savedPosition.name.length>110)return;
        var episode=/^e-\d+-(\d+)-(\d+)$/.exec(id);
        t={name:savedPosition.name,cacheId:id,source:'Letto',app:null,color:'#214761',
          episode:episode?'S'+episode[1]+' · E'+episode[2]:''};
      }
      promoted[id]=true;
      list.push(Object.assign({},t,{up:true,progress:savedPosition}));
      used[':'+t.name.toLowerCase()]=true;
    });
    tv.forEach(function(t){
      var rows=saved&&saved.guide[t.number];
      t.schedule=Array.isArray(rows)?rows.slice(0,80).filter(function(e){
        return Array.isArray(e)&&Number.isInteger(e[0])&&Number.isInteger(e[1])&&e[0]<e[1]&&
          typeof e[2]==='string'&&e[2].length<=110;
      }):[];
    });
    up.concat(films).forEach(function(t){
      if(!promoted[cache.cardId(t)])append(withProgress(t));
    });
    premieres.forEach(function(t){
      used[':'+t.name.toLowerCase()]=true;
      list.push(withProgress(t));
    });
    offline.forEach(function(t){
      var alreadyHere=list.some(function(existing){
        return cache.cardId(existing)===t.cacheId;
      });
      if(!alreadyHere){list.push(withProgress(t));used[':'+t.name.toLowerCase()]=true;}
    });
    if(saved)saved.related.forEach(append);
    while(rest.length||tv.length){
      if(rest.length)append(rest.shift());
      if(tv.length)append(tv.shift());
      if(rest.length>tv.length && rest.length)append(rest.shift());
    }
    return list;
  }
  return {load:load,library:library,searchCard:searchCard};
};
