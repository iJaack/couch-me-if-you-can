// Home session routing. The existing wake handler supplies a fresh lettoWake
// stamp. A shortcut may recreate a discarded web view during the same session.
window.createViewer = function (api) {
  'use strict';
  var host = document.createElement('div'), mode, rows, y, x;
  var lastWake, viewer, storageKey = 'letto.viewer', guideTimer, request = 0;
  var tv = 'com.webos.app.livetv';
  var config = window.CONFIG || {};
  var labels = config.profileLabels || [];
  var libraryLabel = labels[0] || 'Library', homeLabel = labels[1] || 'Apps';
  host.id = 'viewer';
  document.body.appendChild(host);
  function save(value) {
    viewer = value;
    try {
      if (value) localStorage.setItem(storageKey, value);
      else localStorage.removeItem(storageKey);
    } catch (ignore) {}
  }
  var page=0, size=5, selected=0, library=[], shelves=[], first=0;
  var ranked=window.lettoCatalog.ranked.slice(), live=window.lettoCatalog.live.slice();
  var films=window.lettoCatalog.films||[
    {name:'Klaus', source:'Netflix', app:'netflix', art:'k.jpg', meta:'2019  ·  1h 36m  ·  Animation',
     description:'A new postman meets a reclusive toymaker in a town divided by a feud.',
     params:{contentTarget:'m=https://www.netflix.com/title/80183187&source_type=4'}},

    {name:'Uno Rosso', source:'Prime Video', app:'amazon', art:'r.jpg', meta:'2024  ·  2h 03m  ·  Action',
     description:'An unlikely pair race around the world to find a kidnapped Santa.',
     params:{contentTarget:'amzn1.dv.gti.d2fcaffb-0740-430f-8abb-cbdb00347239'}},


  ];
  ranked=ranked.concat(films);
  var feed=window.upNext(ranked,live);
  function safeText(value){
    var span=document.createElement('span');
    span.textContent=value;
    return span.innerHTML;
  }
  function time(d) { return ('0'+d.getHours()).slice(-2)+':'+('0'+d.getMinutes()).slice(-2); }
  function clock() { var t=host.querySelector('time'); if(t)t.textContent=time(new Date()); }
  setInterval(clock,10000);
  var artTimer,wallItem,stack,stackIndex=-1,ring,active,hero,wall;
  function setText(el,text){
    if(el.textContent!==text)el.textContent=text;
  }
  function screen(next, content) {
    clearTimeout(artTimer);wallItem=null;stackIndex=-1;active=ring=hero=wall=stack=null;
    clearInterval(guideTimer);
    request++;
    mode=next;
    rows=[];
    host.dataset.mode=next;
    host.hidden=next==='grid';
    host.innerHTML=content;
    clock();
  }
  function row(selector, actions) {
    var buttons=host.querySelectorAll(selector), r=rows.length;
    rows.push(buttons);
    actions.forEach(function(action,i) {
      buttons[i].onclick=action;
      buttons[i].onmousemove=function(){ if(y!==r||x!==i)focus(r,i); };
    });
  }
  function focus(r,i) {
    y=Math.min(rows.length-1,Math.max(0,r));
    x=Math.min(rows[y].length-1,Math.max(0,i));
    var next=rows[y][x];
    if(next===active && (mode!=='cinema'||!y||shelves[y-1].offset===shelves[y-1].left))return;
    if(active)active.classList.remove('active');
    active=next;
    active.classList.add('active');
    if(ring&&ring.hidden!==(y===0))ring.hidden=y===0;
    if(mode==='cinema' && y>0){
      page=y-1;selected=x;
      var shelf=shelves[page];
      shelf.cursor=x;
      if(x<shelf.left)shelf.left=x;
      if(x>=shelf.left+size)shelf.left=x-size+1;
      if(page<first)first=page;
      if(page>first+1)first=page-1;
      ring.style.transform='translate3d('+((x-shelf.left)*354)+'px,'+((page-first)*300)+'px,0)';
      paint();feature();
    }
  }
  function top(extra) {
    return '<div class="vtop"><strong>'+safeText(config.brand||'letto')+'<i>.</i></strong>'+extra+'<time></time></div>';
  }
  function choose() {
    feed.load();
    var previous=viewer;
    save(null);
    page=0;selected=0;
    screen('pick',top('')+'<h1>Who’s watching?</h1><div class="pair">'+
      '<button><div class="orb">'+safeText(libraryLabel.charAt(0).toUpperCase())+'</div>'+safeText(libraryLabel)+'<small>Letto OS</small></button>'+
      '<button><div class="orb pink">'+safeText(homeLabel.charAt(0).toUpperCase())+'</div>'+safeText(homeLabel)+'<small>Home</small></button></div>');
    row('.pair button',[function(){enter('cinema');},function(){enter('grid');}]);
    focus(0,previous==='grid'?1:0);
  }
  function enter(route) {
    save(route);
    api.reset();
    if(route==='grid')screen('grid','');
    else {
      paginate(feed.library());page=0;selected=0;cinema();
      refreshLibrary(true);
    }
  }
  var deliveredFeed, loadingFeed;
  function refreshLibrary(checkTrakt){
    var configured=window.lettoCache.enabled();
    if(checkTrakt&&configured)window.lettoCache.home();
    feed.load(function(){
        if(viewer!=='cinema'||mode!=='cinema')return;
        cacheUpdate(true);
        if(checkTrakt&&!configured)window.lettoCache.home();
    });
  }
  function background(item) {
    return item.art?'url('+item.art+')':'radial-gradient(ellipse at 70% 40%,'+item.color+',#081122)';
  }
  function feature() {
    var item=shelves[page].items[selected], event=item.event;
    clearTimeout(artTimer);
    function artwork(){
      if(wallItem===item)return;
      wallItem=item;
      wall.style.backgroundImage='linear-gradient(0deg,#080e13 4%,rgba(8,14,19,.93) 22%,transparent 61%,rgba(0,0,0,.62)),linear-gradient(90deg,#080e13 32%,transparent 72%),'+background(item);
    }
    if(!wallItem)artwork();
    else if(wallItem!==item)artTimer=setTimeout(artwork,185);
    setText(hero.source,item.progress?(item.episode||'Movie'):
      item.episode?item.source+'  ·  '+item.episode:item.number?'Live TV  ·  Channel '+item.number:item.source);
    var name=hero.title;
    var heading=event?event.name:item.name;
    setText(name,heading);
    name.style.fontSize=(heading.length>35?47:heading.length>25?58:heading.length>18?71:88)+'px';
    var cached=window.lettoCache.info(item);
    hero.resume.hidden=!item.progress;
    hero.action.hidden=!!item.progress;
    if(item.progress){
      var minutes=Math.ceil((item.progress.duration-item.progress.position)/60);
      setText(hero.remaining,minutes+' min left');
      hero.resume.setAttribute('aria-label','Resume '+item.name+', '+minutes+(minutes===1?' minute left':' minutes left'));
    }
    setText(hero.action,cached&&cached.status==='Ready'?'Play cached video':event?item.name+'  ·  '+time(event.start)+' – '+time(event.end):item.action||(item.number?'Digital terrestrial TV':!item.app?'Choose a streaming app':item.params?'Open title on '+item.source:'Open '+item.source+' and search'));
    setText(hero.summary,item.progress?'':item.next?'Next · '+time(item.next.start)+'  '+item.next.name:event?'Press OK to tune in.':item.description||'Press OK to tune in.');
    var pin=host.querySelector('.cachePin');
    if(pin){
      pin.disabled=!cached||cached.status==='Mini offline';
      var pinned=!!(cached&&cached.pinned);
      pin.setAttribute('aria-label',pinned?'Remove offline pin':'Keep offline');
      pin.setAttribute('aria-pressed',String(pinned));
    }
  }
  function parseTime(value) {
    var a=String(value).split(',').map(Number);
    return new Date(Date.UTC(a[0],a[1]-1,a[2],a[3],a[4],a[5]));
  }
  function guide() {
    if(document.hidden)return;
    var now=Date.now(), token=++request;
    var stations=library.filter(function(t){return t.number;});
    function update(native){
      var at=Date.now();
      stations.forEach(function(t){
        var list=(t.schedule||[]).map(function(e){return {name:e[2],start:new Date(e[0]*1000),end:new Date(e[1]*1000)};});
        var local=(native||[]).filter(function(e){
          return e.signalChannelId===t.params.channelId.split('_').slice(-3).join('_')&&e.programName&&e.startTime&&e.endTime;
        }).map(function(e){return {name:e.programName,start:parseTime(e.startTime),end:parseTime(e.endTime)};});
        var events=local.concat(list);
        t.event=events.filter(function(e){return e.start<=at&&at<e.end;})[0];
        t.next=events.filter(function(e){return e.start>at&&e.end>e.start&&(!t.event||e.start>=t.event.end);})
          .sort(function(a,b){return a.start-b.start;})[0];
        var label=t.event?t.event.name:'Channel '+t.number;
        if(t.label&&t.label.textContent!==label)t.label.textContent=label;
      });
      if(shelves[page].items[selected].number)feature();
    }
    update();
    if(!stations.length)return;
    api.luna('luna://com.webos.service.iepg/getCurrentNextEventList',
      {type:2,channelId:stations.map(function(t){return t.params.channelId;})},function(res){
        if(token===request&&Array.isArray(res.programList))update(res.programList);
      });
  }
  function paginate(items){
    library=items;shelves=[];first=page=selected=0;
    var groups={};
    items.forEach(function(t){
      var label=t.up?'Up next':t.collection||(t.number?'Live TV':'For you');
      if(!groups[label]){
        groups[label]={name:label,items:[],left:0,cursor:0};
        shelves.push(groups[label]);
      }
      groups[label].items.push(t);
    });
  }
  function cacheBadge(t) {
    if(t.progress)return '';
    var cache=window.lettoCache.info(t);
    if(t.catalogListed&&(!cache||cache.status!=='Ready'))return 'On '+t.source;
    return cache?cache.status:(t.badge||'');
  }
  function card(t){
    var badge=cacheBadge(t);
    var percent=t.progress?100*t.progress.position/t.progress.duration:0;
    var progress=t.progress?'<span class="resumeTrack" aria-hidden="true"><b style="width:'+percent.toFixed(2)+'%"></b></span>':'';
    return '<button class="showCard'+(progress?' inProgress':'')+'">'+
      '<span class="releaseTag cacheFlag"'+(badge?'':' hidden')+'>'+safeText(badge||'')+'</span>'+
      (t.number?'<span class="live">● Live</span><span class="station">'+safeText(t.name)+'</span>':'')+
      '<small>'+safeText(t.episode||t.source)+'</small><span class="label">'+safeText(t.name)+'</span>'+progress+'</button>';
  }
  function paint(){
    if(stackIndex!==first){
      stack.style.transform='translate3d(0,'+(-first*300)+'px,0)';
      stackIndex=first;
    }
    for(var i=first;i<Math.min(shelves.length,first+3);i++){
      var s=shelves[i];
      if(s.current!==(i===page)){
        s.current=i===page;
        s.heading.classList.toggle('current',s.current);
      }
      if(s.shown!==s.cursor){
        s.count.textContent=(s.cursor+1)+' / '+s.items.length;
        s.shown=s.cursor;
      }
      if(s.offset===s.left)continue;
      s.offset=s.left;
      if(s.items.length>size)s.track.style.transform='translate3d('+(-s.left*354)+'px,0,0)';
      s.prev.disabled=s.left===0;
      s.next.disabled=s.left+size>=s.items.length;
      for(var j=Math.max(0,s.left-2);j<Math.min(s.items.length,s.left+size+2);j++){
        var button=rows[i+1][j];
        if(!button.painted){
          button.style.backgroundImage='linear-gradient(0deg,#030710,rgba(3,7,16,.55) 35%,transparent 85%),'+background(s.items[j]);
          button.painted=true;
        }
      }
    }
  }
  function jump(i,delta){
    var s=shelves[i];
    if(delta)s.left=Math.max(0,Math.min(s.items.length-size,s.left+size*delta));
    focus(i+1,delta?s.left:s.cursor);
  }
  function cinema(){
    function action(icon,label,kind){
      return '<button type="button" class="libraryIcon '+(kind||'')+'" aria-label="'+label+'">'+window.lettoIcon(icon)+'</button>';
    }
    var html=shelves.map(function(s,i){
      return '<section class="rail" id="rail'+i+'"><h3><button class="heading">'+safeText(s.name)+'</button>'+
        '<span class="pager"><button class="prev" aria-label="Previous titles">‹</button><span class="count"></span><button class="next" aria-label="More titles">›</button></span></h3>'+
        '<div class="clip"><div class="row">'+s.items.map(card).join('')+'</div></div></section>';
    }).join('');
    var pinEnabled=window.lettoCache.enabled();
    screen('cinema','<div class="wall"></div>'+top(action('apps','Apps')+action('airplay','AirPlay')+
      '<button class="switcher">'+safeText(libraryLabel)+'</button>'+action('search','Search')+
      (pinEnabled?action('offline','Keep offline','cachePin')+action('corner','Canale 5 in corner','cornerAction'):''))+
      '<div class="hero"><small></small><h1></h1><p class="heroAction"></p>'+
      '<button class="resumeAction" type="button" tabindex="-1" hidden><span class="resumePlay" aria-hidden="true"></span>'+
      '<span class="resumeRemaining"></span></button><p class="blurb"></p></div><div class="shelf"><div class="stack">'+html+'</div></div>');
    stack=host.querySelector('.stack');
    ring=document.createElement('div');
    ring.className='focusRing';
    stack.parentNode.appendChild(ring);
    wall=host.querySelector('.wall');
    var h=host.querySelector('.hero');
    hero={source:h.querySelector('small'),title:h.querySelector('h1'),action:h.querySelector('.heroAction'),
      resume:h.querySelector('.resumeAction'),remaining:h.querySelector('.resumeRemaining'),summary:h.querySelector('.blurb')};
    hero.resume.onclick=function(){rows[page+1][selected].click();};
    var actions=[apps,airplay,choose,search];
    if(pinEnabled)actions.push(function(){window.lettoCache.pin(shelves[page].items[selected]);},function(){
      var base=window.lettoCache.corner();
      if(base)api.launch(config.cornerApp||'com.gathin.letto.corner','Canale 5',{base:base});
      else api.toast('Canale 5 corner is unavailable');
    });
    row('.vtop button',actions);
    shelves.forEach(function(s,i){
      var rail=host.querySelector('#rail'+i);
      s.current=s.shown=s.offset=null;
      s.heading=rail.querySelector('.heading');
      s.track=rail.querySelector('.row');
      s.prev=rail.querySelector('.prev');s.next=rail.querySelector('.next');
      s.count=rail.querySelector('.count');
      s.heading.onclick=function(){jump(i,0);};
      s.prev.onclick=function(){jump(i,-1);};
      s.next.onclick=function(){jump(i,1);};
      row('#rail'+i+' .showCard',s.items.map(function(t){
        return function(){window.lettoCache.play(t,function(){
          if(!t.app)return apps();
          api.launch(t.app,t.name,t.params,t.series,t.up);
        },function(){cacheUpdate(true);refreshLibrary(false);window.lettoCache.refresh();});};
      }));
      s.items.forEach(function(t,j){
        if(t.number)t.label=rows[i+1][j].querySelector('.label');
        t.cacheFlag=rows[i+1][j].querySelector('.cacheFlag');
        if(t.progress){
          var label=[t.name,t.episode,Math.floor(100*t.progress.position/t.progress.duration)+' percent watched'];
          rows[i+1][j].setAttribute('aria-label',label.filter(Boolean).join(', '));
        }
      });
    });
    focus(page+1,selected);guide();
    guideTimer=setInterval(guide,60000);
  }
  function cacheUpdate(fromFeed){
    if(mode!=='cinema'||!shelves.length||document.querySelector('#lettoLocalPlayer'))return;
    var revision=window.lettoCache.feed();
    if(!fromFeed&&revision&&revision!==deliveredFeed&&revision!==loadingFeed){
      loadingFeed=revision;
      feed.load(function(){deliveredFeed=revision;loadingFeed=null;cacheUpdate(true);},function(){loadingFeed=null;});
    }
    var current=shelves[page].items[selected], fresh=feed.library(), wasTop=y===0, topIndex=x;
    var same=fresh.length===library.length&&fresh.every(function(t,i){
      var previous=library[i];
      return t.name===previous.name&&t.app===previous.app&&t.cacheId===previous.cacheId&&t.cacheLookup===previous.cacheLookup&&
        t.up===previous.up&&sameProgress(t.progress,previous.progress)&&
        t.collection===previous.collection&&t.episode===previous.episode&&t.art===previous.art&&
        t.description===previous.description&&t.badge===previous.badge&&
        (!t.up||JSON.stringify(t.params)===JSON.stringify(previous.params));
    });
    if(!same){
      paginate(fresh);
      shelves.some(function(s,i){
        return s.items.some(function(t,j){
          if(t.name!==current.name||t.cacheId!==current.cacheId||(!t.up&&t.cacheLookup!==current.cacheLookup))return false;
          page=i;selected=j;
          return true;
        });
      });
      cinema();
      if(wasTop)focus(0,topIndex);
      return;
    }
    library.forEach(function(t){
      var label=cacheBadge(t);
      if(t.cacheFlag){
        setText(t.cacheFlag,label);
        t.cacheFlag.hidden=!label;
      }
    });
    feature();
  }
  function sameProgress(a,b){
    return a===b||!!(a&&b&&a.position===b.position&&a.duration===b.duration);
  }
  window.lettoCache.observe(cacheUpdate);
  var finder=window.lettoSearch(window.lettoCache,feed.searchCard);
  function search(){
    screen('search',top('<button class="searchBack">Back</button>')+
      '<input class="searchField" type="search" aria-label="Search movies and series" placeholder="Search movies and series" maxlength="80">'+
      '<p class="searchStatus" role="status"></p><div class="searchPosters"></div>'+
      '<p class="searchCredit">Italian availability by JustWatch</p>');
    finder.mount(host,function(){cinema();focus(0,3);cacheUpdate();},function(t){api.launch(t.app,t.name,t.params,null,true);});
  }
  var lastWheel=0;
  host.addEventListener('wheel',function(e){
    if(mode!=='cinema'||!e.deltaY)return;
    e.preventDefault();
    if(Date.now()-lastWheel<65)return;
    lastWheel=Date.now();
    jump(Math.min(shelves.length-1,Math.max(0,page+(e.deltaY>0?1:-1))),0);
  });
  function apps(){
    var list=api.apps(), html=top('<button>Back</button>');
    for(var i=0;i<list.length;i+=5)html+='<div class="appRow">'+list.slice(i,i+5).map(function(a){
      return '<button style="background:'+a.iconColor+'"><img src="'+a.icon+'" alt="'+a.title+'"></button>';
    }).join('')+'</div>';
    screen('apps',html);
    row('.vtop button',[cinema]);
    for(var j=0;j<list.length;j+=5)row('.appRow:nth-child('+(2+j/5)+') button',
      list.slice(j,j+5).map(function(a){return function(){api.launch(a.id,a.title);};}));
    focus(1,0);
  }
  function airplay(){
    var target=safeText(config.airPlayTarget||'Letto');
    screen('airplay',top('')+'<div class="info"><h1>AirPlay</h1>On your iPhone or Mac, open Control Centre, choose Screen Mirroring and select '+target+'.<br><button>Back</button></div>');
    row('button',[cinema]);focus(0,0);
  }
  document.addEventListener('keydown',function(e){
    var k=e.keyCode;
    if(mode==='grid'||mode==='search'||[13,37,38,39,40,461,27].indexOf(k)<0)return;
    e.preventDefault();e.stopImmediatePropagation();
    if(mode==='cinema' && (k===38||k===40)){
      if(k===38&&y===1)return focus(0,0);
      var dest=y+(k===38?-1:1);
      if(dest>=1&&dest<=shelves.length)focus(dest,shelves[dest-1].cursor);
      return;
    }
    if(k===13){if(!e.repeat)rows[y][x].click();}
    else if(k===461||k===27){
      if(mode==='apps'||mode==='airplay')cinema();
      else if(mode==='cinema')choose();
    } else focus(y+(k===38?-1:k===40?1:0),x+(k===37?-1:k===39?1:0));
  },true);
  function route(e){
    var p={};
    try {
      var sys=window.webOSSystem||window.PalmSystem;
      var raw=(e&&e.detail&&(e.detail.params||e.detail))||(sys&&sys.launchParams);
      p=(typeof raw==='string'?JSON.parse(raw):raw)||{};
    } catch(ignore){}
    if(p.lettoWake){
      if(lastWake===p.lettoWake)return;
      lastWake=p.lettoWake;
      save(null);
      choose();
    }else if(!e){
      var stored;
      try{stored=localStorage.getItem(storageKey);}catch(ignore){}
      if(p.lettoShortcut&&(stored==='grid'||stored==='cinema'))enter(stored);
      else choose();
    }else if(p.lettoShortcut&&viewer==='cinema')enter('cinema');
  }
  ['webOSLaunch','webOSRelaunch'].forEach(function(n){
    document.addEventListener(n,route);window.addEventListener(n,route);
  });
  document.addEventListener('visibilitychange',function(){
    if(!document.hidden && viewer==='cinema'){
      refreshLibrary(true);window.lettoCache.refresh();if(mode==='cinema')guide();
    }
  });
  return {choose:choose,start:route};
};
