// Programme times are wall-clock metadata, independent of the media timeline.
window.lettoLiveGuide = function (schedule, now) {
  var current, next;
  (schedule||[]).forEach(function (event) {
    if (event[0]<=now && now<event[1] && (!current||event[0]>current[0])) current=event;
    if (event[0]>now && (!next||event[0]<next[0])) next=event;
  });
  return {current:current,next:next};
};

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
    if(Number.isInteger(r.trakt)&&r.trakt>0){
      item.traktId=(r.type==='movie'?'m-':'s-')+r.trakt;
      if(r.season>0&&r.episode>0)item.traktId='e-'+r.trakt+'-'+r.season+'-'+r.episode;
    }
    if(typeof r.score==='number'&&r.score>0&&r.score<=10)item.score=Math.round(r.score*10)/10;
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
    var traktRows=data.upSource==='trakt'?data.up:[];
    var up=traktRows.filter(function(r){
      return r&&!r.provider&&typeof r.slug==='string'&&r.slug.indexOf('provider-')!==0;
    }).map(function(r){
      if(r.episode!==undefined&&(!Number.isInteger(r.season)||!Number.isInteger(r.episode)||r.season<0||r.episode<1))throw Error('episode');
      var provider=Object.prototype.hasOwnProperty.call(providers,r.slug)?providers[r.slug]:['Apps',null];
      var stremio=!r.target && r.season>0 && r.episode &&
        (r.watchSource==='toastflix'||r.watchSource==='stremio');
      if(stremio)provider=providers['provider-stremio'];
      var t=title(r,provider);
      t.slug=r.slug;
      t.cacheLookup=typeof r.cacheLookup==='string'&&r.cacheLookup.length<280?
        r.cacheLookup:[r.slug||'',r.season||'',r.episode||'',r.name].join('|');
      if(r.episode){
        t.episode='S'+r.season+' · E'+r.episode;
        if(typeof r.episodeTitle==='string')t.episodeTitle=r.episodeTitle.trim().slice(0,120);
      }
      t.description='Next on Trakt';
      if(release(r,t))t.description=t.badge+' · Aired '+r.fresh;
      if(stremio){
        t.action='Open Stremio';
        t.description=r.watchSource==='toastflix'?'Episode listed by ToastFlix':'Episode listed by Torrentio';
      }
      if(r.slug==='the-big-bang-theory'&&(!window.CONFIG||window.CONFIG.bundledArtwork!==false))t.art='bang.jpg';
      var a=r.target;
      if(r.season>0 && r.episode && Array.isArray(a) && a.length===4 &&
          a[0]===r.slug && a[1]===r.season && a[2]===r.episode && typeof a[3]==='string'){
        if(t.app==='netflix' && provider[2] && /^[0-9]{8}$/.test(a[3])){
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
    return {up:up,related:related,picks:picks,date:data.date,guide:data.guide||{},cacheBase:data.cacheBase,liveChannels:data.liveChannels};
  }
  function liveChannels(){
    var rows=saved&&saved.liveChannels;
    var seen=Object.create(null);
    function stationName(name){return name.toLowerCase().replace(/[^a-z0-9]/g,'').replace(/hd$/,'');}
    function https(value){
      if(typeof value!=='string'||value.length>2048)return null;
      try{
        var url=new URL(value);
        return url.protocol==='https:'&&url.hostname&&!url.username&&!url.password?url.href:null;
      }catch(ignore){return null;}
    }
    live.filter(function(t){return t.number;}).forEach(function(t){
      seen[stationName(t.name)]=true;
      seen['number:'+t.number]=true;
    });
    return (Array.isArray(rows)?rows:[]).filter(function(row){
      return row&&typeof row.id==='string'&&typeof row.name==='string'&&row.name.trim()&&row.name.length<=110&&https(row.stream)&&
        Number.isFinite(row.expiresAt)&&row.expiresAt>Date.now()/1000;
    }).reduce(function(items,row){
      var name=stationName(row.name);
      if(seen[name]||seen['id:'+row.id]||row.country==='IT'&&seen['number:'+row.number])return items;
      seen[name]=seen['id:'+row.id]=true;
      var sport=row.country!=='IT'&&Array.isArray(row.categories)&&row.categories.indexOf('sports')>=0;
      var schedule=(Array.isArray(row.schedule)?row.schedule:[]).filter(function(event){
        return Array.isArray(event)&&Number.isInteger(event[0])&&Number.isInteger(event[1])&&event[0]<event[1]&&
          typeof event[2]==='string'&&event[2].length<=200;
      });
      items.push({liveID:row.id,name:row.name,stream:https(row.stream),logo:https(row.logo),
        quality:typeof row.quality==='string'?row.quality.slice(0,20):'',
        schedule:schedule,expiresAt:row.expiresAt,collection:sport?'Live sport':'Live TV',source:'Stream',color:sport?'#143833':'#184264'});
      return items;
    },[]).sort(function(a,b){return Number(a.collection==='Live sport')-Number(b.collection==='Live sport');});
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
  function library(inLibrary){
    if(pending){saved=pending;pending=null;}
    var cache=window.lettoCache;
    cache.configure(saved&&saved.cacheBase);
    var owner=cache.profile()==='jaack';
    var up=[],rest=owner?(saved?saved.picks:base).slice():[],tv=live.slice(),used={};
    var premieres=cache.cards('watchlistShows','Watchlist',providers);
    var films=cache.cards('films','Watchlist',providers);
    var offline=cache.cards('pins','Keep offline',providers);
    var progress=cache.progress();
    (owner?(saved?saved.up:[]):cache.cards('upNext','Up next',providers)).forEach(function(t){
      if(premieres.some(function(premiere){return premiere.slug===t.slug;}))return;
      t.up=true;up.push(t);
    });
    var list=[];
    function withProgress(t){
      var savedPosition=progress[cache.cardId(t)];
      return savedPosition?Object.assign({},t,{progress:savedPosition}):t;
    }
    function append(t){var k=':'+t.name.toLowerCase();if(!used[k]){used[k]=true;list.push(t);}}
    tv.forEach(function(t){
      var rows=saved&&saved.guide[t.number];
      t.schedule=Array.isArray(rows)?rows.slice(0,80).filter(function(e){
        return Array.isArray(e)&&Number.isInteger(e[0])&&Number.isInteger(e[1])&&e[0]<e[1]&&
          typeof e[2]==='string'&&e[2].length<=110;
      }):[];
    });
    up.concat(films).forEach(function(t){append(withProgress(t));});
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
    var inventory=cache.cards('movies','Movies',providers).concat(cache.cards('episodes','Episodes',providers)).map(withProgress);
    if(inLibrary)list=list.concat(inventory);
    else inventory.forEach(function(t){if(t.progress&&!list.some(function(item){return cache.cardId(item)===t.cacheId;}))list.push(t);});
    if(saved&&owner)saved.related.forEach(append);
    while(rest.length||tv.length){
      if(rest.length)append(rest.shift());
      if(tv.length)append(tv.shift());
      if(rest.length>tv.length && rest.length)append(rest.shift());
    }
    return list;
  }
  function streaming(selected){
    var data=window.lettoCache.streaming(),rows=[];
    if(!data||!data.services.length)return rows;
    if(data.services.indexOf(selected)<0)selected=data.services[0];
    function available(r){return r.offers.some(function(o){return o.split(':')[0]===selected;});}
    function add(r,collection){
      var t=searchCard(r);
      if(!t&&r.netflix)t=title(r,providers['provider-netflix']);
      if(!t)return;
      t.collection=collection;t.art=t.poster||t.art;
      t.options=[];
      r.offers.forEach(function(o){
        var bits=o.split(':'),p=providers['provider-'+bits[0]];
        if(p)t.options.push({app:p[1],source:p[0],name:t.name,params:offerTarget(bits[0],bits[1],r.type)});
      });
      if(!t.options.length)return;
      Object.assign(t,t.options[0]);
      t.description=t.options.map(function(o){return o.source;}).join(' · ');
      if(r.rank){t.activityBadge='#'+r.rank;t.episode='Italy · Week of '+r.week;}
      else if(r.added)t.episode='Added '+r.added;
      else if(collection.indexOf('Popular')===0)t.episode='Trakt popularity · Italy availability';
      rows.push(t);
    }
    function categories(items,label){
      ['movie','show'].forEach(function(kind){
        items.filter(function(r){return r.type===kind;}).slice(0,10).forEach(function(r){
          add(r,label+(kind==='movie'?' Movies':' TV Shows'));
        });
      });
    }
    categories(data.suggestions,'Suggested');
    var releases=data.additions.filter(available),charts=data.charts.filter(available);
    var popular=data.popular.filter(available).filter(function(r){
      return !charts.some(function(chart){return chart.type===r.type;});
    });
    data.services.forEach(function(service){
      var p=providers['provider-'+service];
      if(p)rows.push({collection:'Streaming service',name:p[0],source:'Select service',serviceChoice:service,
        badge:service===selected?'Selected':'',color:'#214761',description:service!==selected?'Select '+p[0]:
          [charts.length||popular.length?'':'Chart and popularity unavailable.',releases.length?'':'No verified new releases.'].join(' ')});
    });
    categories(charts,'Top 10');
    categories(popular,'Popular');
    releases.forEach(function(r){add(r,'New Releases');});
    return rows;
  }
  return {streaming:streaming,load:load,library:library,searchCard:searchCard,liveChannels:liveChannels};
};
