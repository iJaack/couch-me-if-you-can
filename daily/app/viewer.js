// Home session routing. The existing wake handler supplies a fresh lettoWake
// stamp. A shortcut may recreate a discarded web view during the same session.
window.createViewer = function (api) {
  'use strict';
  var host = document.createElement('div'), mode, rows, y, x;
  var lastWake, viewer, storageKey = 'letto.viewer', guideTimer, request = 0;
  var tv = 'com.webos.app.livetv';
  var config = window.CONFIG || {};
  var section = 'home', heroRow = -1, dialog, dialogOpener;
  var homeDefault = true, feedSettled = false;
  var trakt=window.lettoTrakt, dialogBack;
  var youtubeShelf='From Your Subscriptions', forYouShelf='For You', youtubeApp='youtube.leanback.v4';
  var topics={travel:'Travel',coffee:'Coffee',design:'Design',tech:'Tech',cooking:'Cooking',photography:'Photography'};
  var topicIDs=Object.keys(topics), selectedTopics=window.lettoCache.youtubeTopics();
  var discovery=null, discoveryRetry=0, discoveryRequest=0;
  var topicOpener=0;
  function syncTopics(){
    var latest=window.lettoCache.youtubeTopics();
    if(latest.join(',')===selectedTopics.join(','))return;
    selectedTopics=latest;discovery=null;discoveryRetry=0;discoveryRequest++;
  }
  function isYouTubeShelf(name){return name===youtubeShelf||name===forYouShelf;}
  function isYouTubeAction(item){return item.youtubeHome||item.youtubeTopics;}
  function shelfCount(shelf){return shelf.items.length-(isYouTubeShelf(shelf.name)?1:0);}
  function youtubeDisplayText(text){
    // Older TV fonts lack Mathematical Alphanumeric Symbols used as styled letters.
    return text.replace(/\uD835[\uDC00-\uDFFF]/g,function(character){return character.normalize('NFKC');});
  }
  function youtubeItems(data,collection){
    return (data&&Array.isArray(data.videos)?data.videos:[]).filter(function(video){
      return video&&typeof video.id==='string'&&/^[A-Za-z0-9_-]{11}$/.test(video.id)&&
        typeof video.title==='string'&&typeof video.channel==='string';
    }).map(function(video){
      return {youtubeID:video.id,collection:collection,app:youtubeApp,name:youtubeDisplayText(video.title),source:'YouTube',
        episode:youtubeDisplayText(video.channel),art:'https://i.ytimg.com/vi/'+video.id+'/mqdefault.jpg',
        duration:typeof video.duration==='string'&&/^([0-9]{1,3}:)?[0-9]{1,2}:[0-9]{2}$/.test(video.duration)?video.duration:'',
        params:{contentTarget:'https://www.youtube.com/tv?v='+video.id}};
    });
  }
  function forYouItems(youtube){
    var online=youtube.status!=='disconnected'&&(youtube.status!=='unavailable'||youtube.linked===true);
    var videos=online?youtubeItems(discovery,forYouShelf):[];
    var message=youtube.status==='disconnected'?'Connect YouTube on your iPhone to see videos here.':
      !selectedTopics.length?'Choose topics to see videos here.':
      !online||discovery&&discovery.status==='unavailable'?'YouTube recommendations are temporarily unavailable.':
      discovery&&discovery.status==='disconnected'?'Connect YouTube on your iPhone to see videos here.':
      !discovery?'Finding videos for your topics…':videos.length?'':'No videos found for these topics yet.';
    return videos.concat({youtubeTopics:true,collection:forYouShelf,name:'Edit topics',source:'YouTube',
      color:'#330d16',description:message,topicLabel:selectedTopics.map(function(id){return topics[id];}).join(', ')});
  }
  var service='netflix',session=0,restoreShelf=null;
  function catalogue(){
    var titles=trakt.shelves(feed.library(section==='library'),section==='library');
    if(section==='home'){
      var first=titles.filter(function(t){return t.up;});
      var continuing=titles.filter(function(t){return !t.up&&t.progress;}).map(function(t){
        return Object.assign({},t,{collection:'Continue Watching'});
      });
      titles=first.concat(continuing,feed.streaming(service),titles.filter(function(t){return !t.up&&!t.progress;}),feed.liveChannels());
    }
    var youtube=section==='home'&&window.lettoCache.subscriptions();
    if(!youtube){
      return section==='home'&&window.lettoCache.hasYoutubeTopics()?
        titles.concat(forYouItems({status:'unavailable'})):titles;
    }
    var videos=youtubeItems(youtube,youtubeShelf);
    var message=youtube.status==='disconnected'?'Connect YouTube on your iPhone to see your subscriptions here.':
      youtube.status==='loading'?'Loading your subscriptions…':
      youtube.status==='unavailable'?'YouTube subscriptions are temporarily unavailable.':
      videos.length?'':'New uploads from your subscriptions will appear here.';
    return titles.concat(forYouItems(youtube),videos,[{youtubeHome:true,collection:youtubeShelf,app:youtubeApp,
      name:'YouTube Home',source:'YouTube',color:'#330d16',description:message}]);
  }
  function refreshDiscovery(){
    var youtube=window.lettoCache.subscriptions();
    if(!youtube||youtube.status==='disconnected'){
      if(discoveryRetry){discovery=null;discoveryRetry=0;discoveryRequest++;}
      return;
    }
    if(!selectedTopics.length||youtube.status==='unavailable'&&!youtube.linked||Date.now()<discoveryRetry)return;
    var stamp=++discoveryRequest;
    discoveryRetry=Date.now()+60000;
    window.lettoCache.youtubeForYou(selectedTopics,function(data){
      if(stamp!==discoveryRequest)return;
      discovery=data||{status:'unavailable'};
      discoveryRetry=Date.now()+(discovery.status==='ready'?15*60000:60000);
      setTimeout(function(){cacheUpdate(true);},0);
    });
  }
  var views={}, history=[], dockFocus={}, contentFocus={};
  host.id = 'viewer';
  document.body.appendChild(host);
  function save(value) {
    viewer = value;
    try {
      if (value) localStorage.setItem(storageKey, value);
      else localStorage.removeItem(storageKey);
    } catch (ignore) {}
  }
  var page=0, size=5, selected=0, library=[], shelves=[], first=0, miniTimer=null;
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
  var artTimer,wallItem,stack,stackIndex=-1,active,hero,wall;
  function setText(el,text){
    if(el.textContent!==text)el.textContent=text;
  }
  function screen(next, content) {
    dialog=dialogOpener=null;heroRow=-1;
    host.onkeydown=null;
    clearTimeout(artTimer);wallItem=null;stackIndex=-1;active=hero=wall=stack=null;
    clearInterval(guideTimer);
    request++;
    mode=next;
    rows=[];
    host.dataset.mode=next;
    host.classList.remove('youtubePair');
    host.hidden=next==='grid';
    host.innerHTML=content;
    clock();
  }
  function row(selector, actions) {
    var buttons=host.querySelectorAll(selector), r=rows.length;
    rows.push(buttons);
    actions.forEach(function(action,i) {
      buttons[i].onclick=action;
      buttons[i].onmousemove=function(){
        restoreShelf=null;
        if(mode==='cinema'&&section==='home'&&feedSettled&&r>0&&r<=shelves.length)homeDefault=false;
        if(y!==r||x!==i)focus(r,i);
      };
    });
  }
  function focus(r,i) {
    y=Math.min(rows.length-1,Math.max(0,r));
    x=Math.min(rows[y].length-1,Math.max(0,i));
    if(rows[y][x].hidden&&x>0)x--;
    var next=rows[y][x];
    var onShelf=mode==='cinema'&&y>0&&y<=shelves.length;
    if(next===active && next===document.activeElement && (!onShelf||shelves[y-1].offset===shelves[y-1].left))return;
    if(active)active.classList.remove('active');
    active=next;
    if(mode==='cinema'||mode==='apps'){
      try{localStorage.setItem('letto.focus',JSON.stringify([view(),y,x,service,
        mode==='cinema'&&y>0&&shelves[onShelf?y-1:page]?shelves[onShelf?y-1:page].name:null,
        y===heroRow,selected]));}catch(ignore){}
      if(y===0&&x<5)dockFocus[view()]=x;
      if(y>0)contentFocus[view()]=[y,x];
    }
    active.classList.add('active');
    if(mode==='apps'&&y>0)active.scrollIntoView({block:'nearest'});
    active.focus({preventScroll:true});
    if(onShelf){
      page=y-1;selected=x;
      var shelf=shelves[page];
      shelf.cursor=x;
      if(!isYouTubeAction(shelf.items[x])){
        if(x<shelf.left)shelf.left=x;
        if(x>=shelf.left+size)shelf.left=x-size+1;
      }
      if(page<first)first=page;
      if(section==='library'||page>first)first=page;
      paint();feature();
    }
  }
  function railHeight(){return section==='library'?614:420;}
  function cardPitch(){return section==='library'?354:252;}
  function brand(){
    return '<strong class="wordmark"><img src="couch-large-icon.png" alt="">'+safeText(document.title)+'</strong>';
  }
  function top(extra) {
    return '<div class="vtop">'+brand()+extra+'<time></time></div>';
  }
  function dock(selected) {
    return '<nav class="dock" aria-label="Main navigation">'+['Home','Library','Search','Apps'].map(function(label,i){
      return '<button type="button"'+(label===selected?' aria-current="page"':'')+'>'+window.lettoIcon(['home','library','search','apps'][i])+label+'</button>';
    }).join('')+'<button type="button">Switch Profile</button></nav>';
  }
  function view(){return mode==='cinema'?section:mode;}
  function snapshot(){
    return {view:view(),row:y,index:x,page:page,first:first,selected:selected,item:currentItem(),
      shelves:shelves.map(function(s){return {name:s.name,left:s.left,cursor:s.cursor};})};
  }
  function sameItem(a,b){
    return a&&b&&a.youtubeID===b.youtubeID&&a.name===b.name&&a.collection===b.collection&&a.historyId===b.historyId&&a.activityId===b.activityId&&a.cacheId===b.cacheId&&a.cacheLookup===b.cacheLookup;
  }
  function locate(anchor){
    page=Math.min(anchor.page,Math.max(0,shelves.length-1));
    selected=shelves.length?Math.min(anchor.selected,shelves[page].items.length-1):0;
    first=Math.min(anchor.first,page);
    shelves.some(function(s,i){
      var index=s.items.findIndex(function(t){return sameItem(t,anchor.item);});
      if(index<0)return false;
      page=i;selected=index;return true;
    });
    shelves.forEach(function(s){
      var saved=anchor.shelves.find(function(state){return state.name===s.name;});
      if(!saved)return;
      s.cursor=Math.min(saved.cursor,s.items.length-1);
      s.left=Math.min(saved.left,Math.max(0,shelfCount(s)-size));
    });
  }
  function defaultHomeIndex(){
    var index=shelves.findIndex(function(s){return s.name==='Up next';});
    return index>=0?index:0;
  }
  function selectDefaultHome(){
    page=defaultHomeIndex();selected=0;first=page;
  }
  function render(next,anchor,exact){
    if(next==='search'){search();return;}
    if(next==='apps'){apps(anchor,exact);return;}
    section=next;
    paginate(catalogue());
    if(section==='home'&&homeDefault&&shelves.length){
      selectDefaultHome();
      delete contentFocus.home;
      var keepAnchor=anchor&&exact&&anchor.row===0?anchor:null;
      cinema(keepAnchor,!!keepAnchor);
      cacheUpdate();
      return;
    }
    if(anchor)locate(anchor);
    cinema(anchor,exact);
    cacheUpdate();
  }
  function dockActions(){
    return ['home','library','search','apps'].map(function(next){
      return function(){
        var origin=snapshot();
        if(next===origin.view){
          if(next==='search')host.querySelector('.searchField').focus();
          else restoreContent();
          return;
        }
        views[origin.view]=origin;
        var earlier=history.findIndex(function(entry){return entry.view===next;});
        if(earlier>=0)history.length=earlier;
        else {
          var content=contentFocus[origin.view];
          if(origin.row===0&&content&&next==='search'){
            origin.row=content[0];origin.index=content[1];
          }
          history.push(origin);
        }
        render(next,views[next],false);
      };
    }).concat([choose]);
  }
  function backToView(){
    var origin=history.pop();
    if(!origin){render('home',views.home,false);return;}
    views[view()]=snapshot();
    render(origin.view,origin,true);
  }
  function restoreContent(){
    var saved=contentFocus[view()];
    if(saved&&saved[0]<rows.length)focus(saved[0],saved[1]);
    else if(mode==='cinema'&&heroRow>0)focus(heroRow,0);
    else if(rows.length>1)focus(1,0);
  }
  function choose() {
    var player=document.getElementById('lettoLocalPlayer');
    if(player&&player.closeForProfile)player.closeForProfile();
    window.lettoCache.selectProfile(window.lettoCache.profile());
    session++;save(null);api.reset();
    screen('pick',top('')+'<h1>Who’s watching?</h1><div class="pair">'+
      '<button>Jaack<small>Home · Up Next</small></button><button>Alexa<small>Apps</small></button></div>');
    row('.pair button',[function(){startViewer('jaack');},function(){startViewer('alexa');}]);
    focus(0,0);
  }
  function startViewer(name,route,previous){
    session++;
    window.lettoCache.selectProfile(name);
    try{localStorage.setItem('letto.profile',name);}catch(ignore){}
    feed=window.upNext(ranked,live);
    finder=window.lettoSearch(window.lettoCache,feed.searchCard);
    feedSettled=false;deliveredFeed=loadingFeed=null;
    views={};history=[];dockFocus={};contentFocus={};
    section='home';service=previous&&previous[3]||'netflix';restoreShelf=null;discovery=null;discoveryRetry=0;discoveryRequest++;
    enter(route||'cinema');
    if(route==='grid')return;
    if(previous&&['home','library','apps'].indexOf(previous[0])>=0){
      if(previous[0]!=='home')render(previous[0]);
      if(previous[4]&&mode==='cinema'){
        restoreShelf=previous;
        restoreShortcut();
      }else focus(previous[1],previous[2]);
    }else if(name==='alexa'){
      render('apps');
      focus(0,0);
    }
  }
  // The cache and daily feed can both arrive after a discarded web view reopens.
  function restoreShortcut(){
    if(!restoreShelf||restoreShelf[0]!==view())return false;
    var index=shelves.findIndex(function(s){return s.name===restoreShelf[4];});
    if(index<0)return false;
    var previous=restoreShelf;
    restoreShelf=null;
    homeDefault=false;
    focus(index+1,previous[5]?previous[6]:previous[2]);
    if(previous[5]&&heroRow>0)focus(heroRow,previous[2]);
    return true;
  }
  function enter(route) {
    save(route);
    api.reset();
    if(route==='grid')screen('grid','');
    else {
      homeDefault=true;
      paginate(catalogue());selectDefaultHome();cinema();
      refreshLibrary(true);
    }
  }
  var deliveredFeed, loadingFeed;
  function refreshLibrary(checkTrakt){
    var stamp=session,configured=window.lettoCache.enabled();
    if(checkTrakt&&configured){window.lettoCache.home();trakt.refresh();}
    feed.load(function(){
        if(stamp!==session)return;
        feedSettled=true;
        if(mode==='apps'||mode==='search')feed.library();
        if(viewer!=='cinema'||mode!=='cinema')return;
        cacheUpdate(true);
        if(checkTrakt&&!configured)window.lettoCache.home();
    },function(){if(stamp===session)feedSettled=true;});
  }
  function background(item) {
    return item.art?'url('+item.art+')':'radial-gradient(ellipse at 70% 40%,'+item.color+',#081122)';
  }
  function feature() {
    if(!shelves[page])return;
    var item=shelves[page].items[selected], event=item.event;
    var listing=item.stream&&window.lettoLiveGuide(item.schedule,Date.now()/1000);
    function nextLabel(next){return 'Next · '+time(new Date(next[0]*1000))+'  '+next[2];}
    clearTimeout(artTimer);
    function artwork(){
      if(wallItem===item)return;
      wallItem=item;
      var logo=wall.querySelector('.streamBackdrop');
      if(logo)logo.remove();
      if(item.stream){
        var plate=document.createElement('div');plate.className='streamBackdrop';
        var title=document.createElement('span');title.textContent=item.name;
        plate.appendChild(title);
        if(item.logo){
          logo=document.createElement('img');logo.alt='';logo.src=item.logo;
          logo.onload=function(){title.hidden=true;};
          logo.onerror=function(){logo.remove();};
          plate.appendChild(logo);
        }
        wall.appendChild(plate);
      }
      wall.style.backgroundImage='linear-gradient(0deg,#111318 5%,rgba(17,19,24,.92) 36%,transparent 70%,rgba(0,0,0,.46)),linear-gradient(90deg,#111318 19%,rgba(17,19,24,.6) 40%,transparent 75%),'+background(item);
    }
    if(!wallItem)artwork();
    else if(wallItem!==item)artTimer=setTimeout(artwork,185);
    var cached=window.lettoCache.info(item);
    var from=item.progress&&trakt.point(trakt.key(item));
    var episodeTitle=item.episodeTitle||(cached&&cached.episodeTitle);
    var source=item.progress?item.episode||'Movie':
      item.episode?item.source+'  ·  '+item.episode:item.number?'Live TV  ·  Channel '+item.number:item.source;
    setText(hero.source,[source,episodeTitle,from&&from.source].filter(Boolean).join(' · '));
    var name=hero.title;
    var heading=event?event.name:listing&&listing.current?listing.current[2]:item.name;
    setText(name,heading);
    name.style.fontSize=(host.classList.contains('youtubePair')?58:heading.length>35?52:heading.length>25?64:76)+'px';
    var mark=host.querySelector('.saveAction');
    if(mark){
      mark.hidden=!trakt.key(item);
      mark.setAttribute('aria-pressed',String(trakt.saved(item)));
      mark.setAttribute('aria-label',trakt.saved(item)?'Remove from Watchlist':'Add to Watchlist');
    }
    var playLabel=item.serviceChoice?'Select service':item.youtubeTopics?'Edit topics':item.youtubeID||item.youtubeHome?'Open in YouTube':
      item.progress?'Resume':item.number||item.stream?'Watch live':cached&&cached.status==='Ready'?'Play':'Open';
    hero.resume.setAttribute('aria-label',item.youtubeTopics?playLabel:playLabel+' '+item.name);
    setText(hero.remaining,playLabel);
    setText(hero.status,miniSummary(item,cached));
    if(item.progress){
      var minutes=Math.ceil((item.progress.duration-item.progress.position)/60);
      setText(hero.remaining,'Resume · '+minutes+' min left');
      hero.resume.setAttribute('aria-label','Resume '+item.name+', '+minutes+(minutes===1?' minute left':' minutes left'));
    }
    setText(hero.action,event?item.name+'  ·  '+time(event.start)+' – '+time(event.end):listing&&listing.current?item.name+'  ·  '+time(new Date(listing.current[0]*1000))+' – '+time(new Date(listing.current[1]*1000)):item.meta||'');
    hero.action.hidden=!hero.action.textContent||!!item.progress;
    setText(hero.summary,item.next?'Next · '+time(item.next.start)+'  '+item.next.name:event?'Press OK to tune in.':listing&&listing.next?nextLabel(listing.next):item.description||'');
    if(item.traktOnly){setText(hero.remaining,'Details');hero.resume.setAttribute('aria-label','Details for '+item.name);}
    var pin=host.querySelector('.cachePin');
    if(pin){
      pin.setAttribute('aria-disabled',String(!cached||cached.status==='Mini offline'));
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
    if(!document.querySelector('#lettoLocalPlayer')&&library.some(function(t){return t.stream&&t.expiresAt<=now/1000;})){
      cacheUpdate(true);
      return;
    }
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
      library.filter(function(t){return t.stream;}).forEach(function(t){
        var listing=window.lettoLiveGuide(t.schedule,at/1000);
        if(t.label){
          setText(t.label,listing.current?listing.current[2]:'');
          t.label.parentNode.hidden=!listing.current&&!listing.next;
        }
        if(t.subLabel)setText(t.subLabel,listing.next?'Next · '+listing.next[2]:'');
      });
      if(shelves[page]&&(shelves[page].items[selected].number||shelves[page].items[selected].stream))feature();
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
    if(t.activityBadge)return t.activityBadge;
    if(t.progress)return '';
    var cache=window.lettoCache.info(t);
    if(t.catalogListed&&(!cache||cache.status!=='Ready'))return 'On '+t.source;
    return cache?cache.status:(t.badge||'');
  }
  function card(t){
    if(t.youtubeTopics)return '<button type="button" class="youtubeHome topicEditor">Edit topics</button>';
    if(t.youtubeHome)return '<button type="button" class="youtubeHome">YouTube Home ↗</button>';
    var badge=cacheBadge(t);
    var percent=t.progress?100*t.progress.position/t.progress.duration:0;
    var progress=t.progress?'<span class="resumeTrack" aria-hidden="true"><b style="width:'+percent.toFixed(2)+'%"></b></span>':'';
    return '<button class="showCard'+(progress?' inProgress':'')+(t.youtubeID?' youtubeVideo':'')+(t.stream?' streamCard':'')+'">'+
      '<span class="cardArtwork"><span class="releaseTag cacheFlag"'+(badge?'':' hidden')+'>'+safeText(badge||'')+'</span>'+
      (t.duration?'<span class="youtubeDuration">'+safeText(t.duration)+'</span>':'')+
      (t.stream?'<span class="streamTag">Stream'+(t.quality?' · '+safeText(t.quality):'')+'</span>'+
        (t.logo?'<img class="streamLogo" alt="" src="'+safeText(t.logo).replace(/"/g,'&quot;')+'">':'')+
        '<span class="live">● Live</span><span class="station">'+safeText(t.name)+'</span>':t.number?'<span class="live">● Live</span><span class="station">'+safeText(t.name)+'</span>':'')+
      '</span><span class="cardText"><span class="label">'+safeText(t.name)+'</span>'+
      '<small>'+safeText(t.episode||t.source)+'</small>'+progress+'</span></button>';
  }
  function paint(){
    var pair=shelves[page].name===forYouShelf?page:shelves[page].name===youtubeShelf?page-1:-1;
    var paired=pair>=0&&shelves[pair].name===forYouShelf&&shelves[pair+1]&&shelves[pair+1].name===youtubeShelf;
    var start=paired?pair:first;
    host.classList.toggle('youtubePair',!!paired);
    if(stackIndex!==start){
      stack.style.transform='translate3d(0,'+(-start*railHeight())+'px,0)';
      stackIndex=start;
    }
    // Older webOS engines can scroll the clipped shelf when a heading receives focus.
    // The stack transform already positions the selected rail.
    stack.parentNode.scrollTop=0;
    for(var i=start;i<Math.min(shelves.length,start+3);i++){
      var s=shelves[i];
      if(s.current!==(i===page)){
        s.current=i===page;
        s.heading.classList.toggle('current',s.current);
      }
      if(s.shown!==s.cursor){
        s.count.textContent=Math.min(s.cursor+1,shelfCount(s))+' / '+shelfCount(s);
        s.shown=s.cursor;
      }
      if(s.offset===s.left)continue;
      s.offset=s.left;
      if(s.items.length>size || isYouTubeShelf(s.name))s.track.style.transform='translate3d('+(-s.left*cardPitch())+'px,0,0)';
      s.prev.disabled=s.left===0;
      s.next.disabled=s.left+size>=shelfCount(s);
      for(var j=Math.max(0,s.left-2);j<Math.min(s.items.length,s.left+size+2);j++){
        var button=rows[i+1][j];
        if(!button.painted){
          var item=s.items[j];
          var art=button.querySelector('.cardArtwork');
          if(!art)continue;
          if(item.number)art.style.backgroundImage='linear-gradient(0deg,#111318,transparent),'+background(item);
          else art.style.backgroundImage=item.poster?'url('+item.poster+')':background(item);
          button.painted=true;
        }
      }
    }
  }
  function jump(i,delta){
    if(section==='home'&&feedSettled)homeDefault=false;
    var s=shelves[i];
    if(delta)s.left=Math.max(0,Math.min(shelfCount(s)-size,s.left+size*delta));
    focus(i+1,delta?s.left:s.cursor);
  }
  function currentItem(){return shelves[page]&&shelves[page].items[selected];}
  function updateConnection(){
    var pill=host.querySelector('.connection');
    if(!pill)return;
    var state=window.lettoCache.connection();
    var health=window.lettoCache.health&&window.lettoCache.health();
    var degraded=health&&health.status==='degraded';
    var label=trakt.status();
    var warning=false;
    if(!label&&degraded&&state==='Mini connected'){
      warning=true;
      label=health.code==='low_disk'?'Mini disk low':health.code==='rebuilding'?'Rebuilding cache':'Mini sync paused';
    }
    pill.hidden=!(label||state);
    pill.classList.toggle('connected',!warning&&state==='Mini connected');
    pill.classList.toggle('warning',warning);
    setText(pill,label||state);
  }
  function closeDialog(){
    if(miniTimer){clearInterval(miniTimer);miniTimer=null;}
    if(!dialog)return;
    host.removeChild(dialog);
    dialog=null;dialogBack=null;
    var opener=dialogOpener;
    dialogOpener=null;
    if(opener&&host.contains(opener)){if(mode!=='search')opener.classList.add('active');opener.focus();}
    if(mode==='cinema')setTimeout(function(){cacheUpdate(true);},0);

  }
  function showDialog(title, message, actions, back){
    var opener=dialog?dialogOpener:mode==='search'?document.activeElement:active;
    closeDialog();dialogBack=back;
    dialogOpener=opener;
    if(opener)opener.classList.remove('active');
    dialog=document.createElement('section');
    dialog.className='viewerDialog';
    dialog.setAttribute('role','dialog');
    dialog.setAttribute('aria-modal','true');
    dialog.setAttribute('aria-label',title);
    var body=document.createElement('div');
    var heading=document.createElement('h2');
    var copy=document.createElement('p');
    heading.textContent=title;
    copy.textContent=message;
    body.appendChild(heading);
    body.appendChild(copy);
    actions.concat([[back?'Cancel':'Close',back||closeDialog]]).forEach(function(action,i){
      var button=document.createElement('button');
      button.type='button';
      button.textContent=action[0];
      button.onclick=action[1];
      button.onfocus=function(){
        var previous=body.querySelector('.active');
        if(previous)previous.classList.remove('active');
        this.classList.add('active');
      };
      body.appendChild(button);
      if(!i)button.classList.add('active');
    });
    dialog.appendChild(body);
    host.appendChild(dialog);
    dialog.querySelector('button').focus();
  }
  function editTopics(){
    var pending=selectedTopics.slice(), saving=false;
    var instructions='Choose the topics you want to see in For You.';
    function cancel(){
      if(!saving)closeDialog();
    }
    function toggle(){
      if(saving)return;
      var id=this.dataset.topic;
      var index=pending.indexOf(id);
      if(index<0)pending.push(id);
      else pending.splice(index,1);
      this.setAttribute('aria-pressed',String(index<0));
    }
    function done(){
      if(saving)return;
      var chosen=topicIDs.filter(function(id){return pending.indexOf(id)>=0;});
      saving=true;
      copy.textContent='Saving topics…';
      confirm.setAttribute('aria-disabled','true');
      window.lettoCache.saveYoutubeTopics(chosen,function(ok){
        syncTopics();
        if(dialog!==editor)return;
        saving=false;
        confirm.removeAttribute('aria-disabled');
        if(ok)closeDialog();
        else copy.textContent='Couldn’t save topics. Press Done to try again.';
      });
    }
    var actions=topicIDs.map(function(id){return [topics[id],toggle];});
    showDialog('Edit topics',instructions,actions,cancel);
    var editor=dialog;
    editor.classList.add('topicsDialog');
    var body=editor.firstChild, buttons=body.querySelectorAll('button'), choices=document.createElement('div');
    var copy=body.querySelector('p');
    copy.setAttribute('aria-live','polite');
    var footer=document.createElement('div'), confirm=document.createElement('button');
    choices.className='topicChoices';
    footer.className='topicActions';
    topicIDs.forEach(function(id,index){
      var button=buttons[index];
      button.dataset.topic=id;
      button.setAttribute('aria-pressed',String(pending.indexOf(id)>=0));
      choices.appendChild(button);
    });
    footer.appendChild(buttons[topicIDs.length]);
    confirm.type='button';
    confirm.textContent='Done';
    confirm.onclick=done;
    confirm.onfocus=buttons[0].onfocus;
    footer.appendChild(confirm);
    body.appendChild(choices);
    body.appendChild(footer);
    confirm.focus();
  }
  function provider(item){
    if(item.options&&item.options.length>1){
      showDialog(item.name,'Watch on',item.options.map(function(option){
        return [option.source,function(){closeDialog();provider(option);}];
      }));
      return;
    }
    if(item.app)api.launch(item.app,item.name,item.params,item.series,item.up);
    else dockActions()[3]();
  }
  function play(item,recovery){
    if(!item)return;
    if(item.serviceChoice){
      service=item.serviceChoice;
      var anchor=snapshot();
      render('home',anchor,true);
      return;
    }
    if(item.stream){
      var channels=library.filter(function(t){return t.stream;});
      window.openLettoLocalPlayer(item.name,item.stream,function(replaced){
        if(!replaced)setTimeout(function(){cacheUpdate();},0);
      },null,null,null,null,{channels:channels,index:channels.indexOf(item)});
      return;
    }
    if(item.youtubeTopics){editTopics();return;}
    if(item.youtubeID||item.youtubeHome){provider(item);return;}
    if(item.traktOnly&&!item.app&&!window.lettoCache.info(item)){details(item);return;}
    var cache=window.lettoCache;
    var status=cache.info(item);
    var detailsDialog=recovery?recovery.details:dialog;
    cache.play(item,function(){
      if(recovery&&dialog!==recovery.node)return;
      if(!status||(status.status!=='Ready'&&status.status!=='Mini offline')){provider(item);return;}
      var actions=[['Retry Mini',function(){
        var node=dialog, retry=node.querySelector('button');
        if(retry.getAttribute('aria-disabled')==='true')return;
        retry.setAttribute('aria-disabled','true');
        retry.textContent='Checking Mini…';
        var timeout=setTimeout(done,6000);
        window.addEventListener('letto-cache-state',done);
        cache.refresh();
        function done(){
          if(dialog===node&&cache.connection()!=='Mini connected'&&!timedOut())return;
          clearTimeout(timeout);
          window.removeEventListener('letto-cache-state',done);
          if(dialog!==node)return;
          retry.removeAttribute('aria-disabled');
          retry.textContent='Retry Mini';
          if(cache.connection()==='Mini connected')play(item,{node:node,details:detailsDialog});
          else node.querySelector('p').textContent='The Mini is still unavailable. Try again or close.';
        }
        var started=Date.now();
        function timedOut(){return Date.now()-started>=5900;}
      }]];
      if(item.app)actions.push(['Open '+item.source,function(){closeDialog();provider(item);}]);
      showDialog('Cached video unavailable','Check the Mini connection and try again.',actions);
    },function(){
      cacheUpdate(true);refreshLibrary(false);cache.refresh();
    },recovery?function(){
      if(dialog!==recovery.node)return false;
      closeDialog();
      if(detailsDialog)details(item);
      recovery=null;
      return true;
    }:null);
  }
  function formatBytes(value){
    if(typeof value!=='number'||value<0)return '—';
    if(value>=1000000000)return (value/1000000000).toFixed(1)+' GB';
    if(value>=1000000)return (value/1000000).toFixed(value>=10000000?0:1)+' MB';
    if(value>=1000)return Math.round(value/1000)+' KB';
    return value+' B';
  }
  function formatEta(seconds){
    if(typeof seconds!=='number'||seconds<=0)return '';
    if(seconds<60)return Math.round(seconds)+'s left';
    var mins=Math.floor(seconds/60);
    if(mins<60)return mins+'m left';
    return Math.floor(mins/60)+'h '+(mins%60)+'m left';
  }
  function formatLabel(item){
    return item.season&&item.episode?'S'+item.season+' E'+item.episode:'Film';
  }
  function miniQualityDialog(snap){
    var pic=snap&&snap.picture||{enabled:true,targetMbps:20,auto4k:false};
    var summary='TV HEVC copy: '+(pic.enabled?'On':'Off')+
      '\nTarget bitrate: '+(pic.targetMbps?pic.targetMbps+' Mbps':'Remux only')+
      '\nAuto 4K upgrades: '+(pic.auto4k?'On (HEVC required on all devices)':'Off')+
      '\n\nApplies to new downloads safely when playback is idle.';
    function update(patch){
      window.lettoCache.miniAction({action:'picture',settings:patch},function(res){
        if(res&&res.ok){api.toast('TV quality updated');openMini();}
        else api.toast('Could not save TV quality');
      });
    }
    showDialog('TV picture quality',summary,[
      [pic.enabled?'Turn TV HEVC off':'Turn TV HEVC on',function(){update({enabled:!pic.enabled});}],
      [pic.auto4k?'Turn Auto 4K off':'Turn Auto 4K on',function(){update({auto4k:!pic.auto4k});}]
    ],openMini);
  }
  function renderMiniDialog(snap){
    if(!dialog||!dialog.classList.contains('miniDialog'))return;
    var body=dialog.querySelector('div');
    var focusedText=(body.querySelector('.active')||{}).textContent;
    if(!snap||!Array.isArray(snap.items)){
      var msg=body.querySelector('p');
      if(msg)msg.textContent='Mini status is unavailable. Check the Mini connection and try again.';
      return;
    }
    var limit=snap.limit>0?snap.limit:1;
    var pPct=Math.min(100,100*(snap.pinnedBytes||0)/limit);
    var cPct=Math.min(100,100*(snap.cacheBytes||snap.bytes||0)/limit);
    var tPct=Math.min(100,100*(snap.tvBytes||0)/limit);
    var retries=snap.items.filter(function(i){return i.canRetry;});
    var active=snap.items.filter(function(i){return i.status==='Downloading'||i.status==='Converting';});
    var sub=dialog.querySelector('.miniSub');
    if(!snap.workerReady)setText(sub,'● Waiting for Trakt');
    else if(active.length&&active[0].progress&&typeof active[0].progress.percent==='number')
      setText(sub,'● Downloading '+active[0].name+' · '+active[0].progress.percent+'%');
    else if(retries.length)setText(sub,'● '+retries.length+(retries.length===1?' item':' items')+' waiting to retry');
    else setText(sub,'● All systems healthy');
    sub.className='miniSub'+((!snap.workerReady||retries.length)?' warn':active.length?' active':' ok');
    dialog.querySelector('.miniSpace').innerHTML='<strong>'+safeText(formatBytes(snap.bytes))+'</strong> of '+
      safeText(formatBytes(snap.limit))+(typeof snap.freeBytes==='number'?'<br>'+safeText(formatBytes(snap.freeBytes))+' free':'');
    dialog.querySelector('.miniMeter').innerHTML=
      (pPct>0?'<i class="pin" style="width:'+pPct.toFixed(1)+'%"></i>':'')+
      (cPct>0?'<i class="cache" style="width:'+cPct.toFixed(1)+'%"></i>':'')+
      (tPct>0?'<i class="tv" style="width:'+tPct.toFixed(1)+'%"></i>':'');
    var list=dialog.querySelector('.miniList');
    var rowsHtml='';
    active.slice(0,3).forEach(function(item){
      var prog=item.progress;
      var meta=[formatLabel(item)];
      if(item.status==='Converting')meta.push('Converting playable copy…');
      else if(prog){
        if(prog.total)meta.push(formatBytes(prog.received)+' of '+formatBytes(prog.total));
        else if(prog.received>0)meta.push(formatBytes(prog.received));
        if(prog.speed>0)meta.push(formatBytes(prog.speed)+'/s');
        if(prog.eta>0)meta.push(formatEta(prog.eta));
      }else meta.push('Starting download…');
      var badge=prog&&typeof prog.percent==='number'?prog.percent+'%':item.status;
      var bar=prog&&typeof prog.percent==='number'?'<span class="miniProg"><b style="width:'+prog.percent+'%"></b></span>':'';
      rowsHtml+='<div class="miniRow"><div class="miniRowMain"><strong>'+safeText(item.name)+'</strong>'+
        '<small>'+safeText(meta.join(' · '))+'</small>'+bar+'</div>'+
        '<span class="miniBadge active">'+safeText(badge)+'</span></div>';
    });
    retries.slice(0,2).forEach(function(item){
      var msg=(item.attempts&&item.attempts[0]&&item.attempts[0].message)||'Waiting to retry';
      var when=item.retryAt?' · Next try '+time(new Date(item.retryAt*1000)):'';
      rowsHtml+='<div class="miniRow"><div class="miniRowMain"><strong>'+safeText(item.name+' · '+formatLabel(item))+'</strong>'+
        '<small>'+safeText(msg+when)+'</small></div>'+
        '<span class="miniBadge warn">Retry</span></div>';
    });
    var pic=snap.picture;
    if(pic){
      rowsHtml+='<div class="miniRow"><div class="miniRowMain"><strong>TV picture quality</strong>'+
        '<small>HEVC copy '+(pic.enabled?'on':'off')+' · '+(pic.targetMbps?pic.targetMbps+' Mbps':'Remux only')+
        ' · Auto 4K '+(pic.auto4k?'on':'off')+'</small></div>'+
        '<span class="miniBadge ok">'+(pic.enabled?'HEVC On':'Standard')+'</span></div>';
    }
    if(!rowsHtml)rowsHtml='<div class="miniRow"><div class="miniRowMain"><strong>Queue idle</strong><small>Nothing downloading or waiting to retry.</small></div></div>';
    list.innerHTML=rowsHtml;
    var actions=[];
    if(retries.length){
      var first=retries[0];
      actions.push(['Retry '+first.name.slice(0,18),function(){
        window.lettoCache.miniAction({action:'retry',id:first.id},function(res){
          api.toast(res&&res.ok?'Retry queued':'Item is no longer waiting');
          window.lettoCache.mini(renderMiniDialog);
        });
      }]);
    }
    actions.push(['Refresh library',function(){
      window.lettoCache.miniAction({action:'refresh'},function(){
        api.toast('Library refresh started');
        refreshLibrary(true);
      });
    }]);
    if(pic)actions.push(['TV quality',function(){miniQualityDialog(snap);}]);
    actions.push(['Close',closeDialog]);
    var barEl=dialog.querySelector('.miniActions');
    barEl.innerHTML='';
    actions.forEach(function(action,i){
      var button=document.createElement('button');
      button.type='button';
      button.textContent=action[0];
      button.onclick=action[1];
      button.onfocus=function(){
        var prev=barEl.querySelector('.active');
        if(prev)prev.classList.remove('active');
        button.classList.add('active');
      };
      barEl.appendChild(button);
      if(focusedText?action[0]===focusedText:i===0){button.classList.add('active');button.focus();}
    });
    if(!barEl.querySelector('.active')&&barEl.firstChild){
      barEl.firstChild.classList.add('active');barEl.firstChild.focus();
    }
  }
  function openMini(){
    showDialog('Mac mini','Loading Mini status…',[]);
    dialog.classList.add('miniDialog');
    var body=dialog.querySelector('div');
    body.innerHTML='<div class="miniHead"><div><h2>Mac mini</h2><div class="miniSub">● Checking…</div></div>'+
      '<div class="miniSpace"></div></div><div class="miniMeter"></div>'+
      '<div class="miniList"><p>Loading Mini status…</p></div><div class="miniActions"></div>'+
      '<div class="miniNote">Manage paired devices, pairing QR codes, and cache removals from TV Hub on iPhone or Mac.</div>';
    var closeBtn=document.createElement('button');
    closeBtn.type='button';closeBtn.textContent='Close';closeBtn.className='active';closeBtn.onclick=closeDialog;
    body.querySelector('.miniActions').appendChild(closeBtn);
    closeBtn.focus();
    window.lettoCache.mini(renderMiniDialog);
    miniTimer=setInterval(function(){window.lettoCache.mini(renderMiniDialog);},2500);
  }
  function focusDialog(label){
    var buttons=dialog.querySelectorAll('button');
    for(var i=0;i<buttons.length;i++)if(buttons[i].textContent===label){buttons[i].focus();break;}
  }
  function editRating(item,id,label){
    var draft=trakt.rating(id), actions=[];
    var kind=id.charAt(0)==='s'?'Series':id.charAt(0)==='m'?'Movie':'S'+id.split('-')[2]+' · E'+id.split('-')[3];
    function back(){details(item,label);}
    function paintScore(){
      var buttons=dialog.querySelectorAll('button');
      for(var i=0;i<10;i++)buttons[i].setAttribute('aria-pressed',String(i+1===draft));
      dialog.querySelector('p').textContent=kind+'   ·   '+(draft?'Your rating   '+draft+'/10':'Choose your rating');
      buttons[10].setAttribute('aria-disabled',String(!draft));
    }
    for(var i=1;i<=10;i++)(function(score){
      actions.push([String(score),function(){draft=score;paintScore();}]);
    })(i);
    actions.push(['Save rating',function(){if(draft){trakt.send('rate',id,{rating:draft});back();}}]);
    if(draft)actions.push(['Clear rating',function(){trakt.send('unrate',id);back();}]);
    showDialog(item.name,'',actions,back);
    dialog.classList.add('scoreDialog');paintScore();
    focusDialog(String(draft||1));
  }
  var miniSnapshots={}, miniScope=null;
  function miniLanguage(code){
    if(!code)return 'Unknown';
    var labels={ita:'Italian',eng:'English',spa:'Spanish',fre:'French',fra:'French',
      deu:'German',jpn:'Japanese',kor:'Korean',por:'Portuguese'};
    try{if(window.Intl&&Intl.DisplayNames)return new Intl.DisplayNames(['en'],{type:'language'}).of(code);}
    catch(ignore){}
    return labels[code]||code.toUpperCase();
  }
  function miniPicture(value){
    if(!value||!value.height)return '';
    var height=value.sourceHeight||value.height;
    return value.upscaled?height+'p upscaled to '+value.height+'p':
      value.height>=2160?'Native 4K':(value.height===720||value.height===1080?'HD · ':'')+value.height+'p';
  }
  var miniAlerts=[], miniAlertTimer;
  function checkMiniAlerts(){
    clearTimeout(miniAlertTimer);
    var cache=window.lettoCache;
    miniAlerts=miniAlerts.filter(function(entry){return entry.expires>Date.now()&&entry.scope===cache.scope();});
    if(!miniAlerts.length)return;
    if(!document.hidden)miniAlerts.forEach(function(entry){
      if(entry.checking)return;
      entry.checking=true;
      cache.titleActions({cacheId:entry.id},false,function(reply){
        entry.checking=false;
        var title=reply&&reply.title;
        if(!title||!title.ready||miniAlerts.indexOf(entry)<0||cache.scope()!==entry.scope)return;
        var ready=entry.kind==='playable'||(entry.kind==='picture'?
          title.nativeUhd||title.quality&&title.quality.height===2160&&!title.quality.upscaled:
          (title[entry.kind]||[]).indexOf(entry.code)>=0);
        if(ready){
          miniAlerts=miniAlerts.filter(function(alert){return alert!==entry;});
          api.toast('A TV Hub request is ready.');
        }
      });
    });
    miniAlertTimer=setTimeout(checkMiniAlerts,20000);
  }
  function miniSummary(item,cache){
    if(!cache||!window.lettoCache.hasMiniActions||!window.lettoCache.hasMiniActions(item))return '';
    return cache.status==='Ready'?'Ready on the Mini':cache.status;
  }
  function miniStatus(item,section,selected){
    var cache=window.lettoCache;
    var scope=cache.scope();
    if(scope!==miniScope){miniScope=scope;miniSnapshots={};}
    var key=cache.cardId(item)+(section==='next'?':next':'');
    var note='', connection='', snapshot=miniSnapshots[key], panel, timer, loading=false, sending=false, accepted;
    function enter(destination,label){return function(){miniStatus(item,destination,label);};}
    function back(){
      if(section!=='home')miniStatus(item,'home',{next:'Next four',audio:'Audio',subtitles:'Subtitles',alerts:'Notify me when ready'}[section]);
      else details(item,'On the Mini');
    }
    function refresh(){
      var current=panel;
      clearTimeout(timer);
      if(dialog!==current||loading||sending)return;
      if(document.hidden){timer=setTimeout(refresh,6000);return;}
      loading=true;
      cache.titleActions(item,section==='next',function(reply){
        loading=false;
        if(dialog!==current){if(dialog===panel)refresh();return;}
        if(!reply){connection='Mini unreachable';}
        else if(!reply.ok){connection=reply.message||'Title unavailable';snapshot=null;delete miniSnapshots[key];}
        else{
          connection='';snapshot=reply;
          if(Object.keys(miniSnapshots).length>=24&&!miniSnapshots[key])miniSnapshots={};
          miniSnapshots[key]=reply;
        }
        render();
        accepted=null;
        if(!connection)note='';
        timer=setTimeout(refresh,6000);
      });
    }
    function send(action,options){
      if(sending)return;
      sending=true;
      note='Sending request…';
      render();
      var current=panel;
      cache.miniCommand(item,action,options,function(reply){
        sending=false;
        if(dialog!==current)return;
        if(reply&&reply.ok&&reply.language)accepted={action:action,code:reply.language};
        note=reply?reply.message:'Reply unavailable. Check connection before trying again.';
        connection=reply?'':'Mini unreachable';
        refresh();
      });
    }
    function render(){
      var title=snapshot&&snapshot.title, mini=snapshot&&snapshot.mini;
      var lines=[], actions=[], old=panel, buttons, focus;
      if(old&&old.contains(document.activeElement)&&old.dataset.loading!=='true')focus=document.activeElement.textContent;
      if(note)lines.push(note);
      if(connection){
        lines.push(connection);
        if(snapshot)lines.push('Last update '+new Date(snapshot.sampledAt*1000).toLocaleTimeString());
      }
      if(!snapshot&&!connection)lines.push('Checking the Mini…');
      if(title){
        lines.push((title.status==='Ready'?'Ready to play':title.status)+[title.stage,title.detail].filter(Boolean).map(function(text){return ' · '+text;}).join(''));
        if(title.retryAt)lines.push('Next retry '+new Date(title.retryAt*1000).toLocaleTimeString());
        if(title.transfer){
          var transfer=title.transfer, received=transfer.bytes;
          var progress=transfer.totalBytes&&Number.isFinite(received)?Math.floor(received/transfer.totalBytes*100)+'%':'';
          var speed=transfer.bytesPerSecond>0?(transfer.bytesPerSecond/1000000).toFixed(1)+' MB/s':'';
          if(progress||speed)lines.push([progress,speed].filter(Boolean).join(' · '));
        }
      }
      if(title&&section==='home'){
        var picture=miniPicture(title.miniQuality);
        if(picture)lines.push('On the Mini · '+picture);
        if(mini){
          if(mini.message)lines.push(mini.message);
          if(Number.isFinite(mini.freeBytes))lines.push((mini.freeBytes/1e9).toFixed(1)+' GB free · '+(mini.reserveBytes/1e9).toFixed(0)+' GB reserved');
          lines.push(mini.activeDownloads+' downloading · '+mini.queuedUpNext+' Up Next waiting');
        }
        if(!connection&&!sending){
          if(title.canRetry)actions.push(['Try another source',function(){send('retry',{});}]);
          if(title.ready){
            actions.push(['Audio',enter('audio')],['Subtitles',enter('subtitles')]);
            var pictureRequest=(title.requests||[]).find(function(entry){return entry.action==='4k';});
            var active=pictureRequest&&/^(queued|searching|checking)$/.test(pictureRequest.status);
            if(pictureRequest)lines.push('4K · '+(pictureRequest.message||pictureRequest.status));
            if(active)actions.push(['Stop looking for 4K',function(){send('stop-4k',{});}]);
            else if(title.canLookFor4K&&!title.nativeUhd)actions.push(['Look for 4K',function(){send('4k',{});}]);
          }
          if(title.episode!=null)actions.push(['Next four',enter('next')]);
          actions.push(['Notify me when ready',enter('alerts')]);
        }
      }
      if(title&&(section==='audio'||section==='subtitles')){
        var tracks=title[section];
        var track=section==='audio'?'audio':'subtitles';
        var recheck=section==='audio'?'audio-recheck':'recheck';
        if(tracks&&tracks.length)lines.push('Available · '+tracks.map(miniLanguage).join(', ')+' · Select in the player');
        else lines.push(tracks?'No verified tracks listed':'Track list unavailable');
        (title.requests||[]).forEach(function(entry){
          if(entry.action===section||entry.action===recheck)
            lines.push(miniLanguage(entry.language)+' · '+(entry.message||entry.status));
        });
        if(!title.originalLanguage)lines.push('Original language is unknown');
        if(!connection&&!sending){
          [['ita','ita','Italian'],['eng','eng','English'],
           ['original',title.originalLanguage,title.originalLanguage?'Original ('+miniLanguage(title.originalLanguage)+')':'']]
            .forEach(function(option){
              if(!option[1]||option[0]!=='original'&&option[1]===title.originalLanguage)return;
              var available=tracks&&tracks.indexOf(option[1])>=0;
              var action=available?recheck:section;
              var pending=(title.requests||[]).some(function(entry){
                return entry.action===action&&entry.language===option[1]&&/^(queued|searching|checking)$/.test(entry.status);
              });
              if(accepted&&accepted.action===action&&accepted.code===option[1])return;
              if(!pending)actions.push([(available?'Recheck ':'Find ')+option[2]+' '+track,
                function(){send(action,{language:option[0]});}]);
            });
        }
      }
      if(title&&section==='alerts'){
        lines.push('Alerts appear while TV Hub is open on this TV. They omit the title and language.');
        var id=cache.cardId(item);
        function alertChoice(kind,code,label,ready){
          var existing=miniAlerts.find(function(entry){
            return entry.id===id&&entry.scope===scope&&entry.kind===kind&&entry.code===code;
          });
          if(existing)actions.push(['Cancel '+label+' alert',function(){
            miniAlerts=miniAlerts.filter(function(entry){return entry!==existing;});
            note='Alert cancelled';
            render();
          }]);
          else if(!ready&&!connection)actions.push(['Alert for '+label,function(){
            if(miniAlerts.length>=12)note='Cancel an existing alert before adding another.';
            else{
              miniAlerts.push({id:id,scope:scope,kind:kind,code:code,expires:Date.now()+86400000});
              note='Alert on while TV Hub is open';
              checkMiniAlerts();
            }
            render();
          }]);
        }
        alertChoice('playable',null,'playback',title.ready);
        alertChoice('picture',null,'verified 4K',title.nativeUhd||title.quality&&title.quality.height===2160&&!title.quality.upscaled);
        ['audio','subtitles'].forEach(function(kind){
          ['ita','eng',title.originalLanguage].filter(function(code,i,codes){
            return code&&codes.indexOf(code)===i;
          }).forEach(function(code){
            alertChoice(kind,code,miniLanguage(code)+' '+kind,(title[kind]||[]).indexOf(code)>=0);
          });
        });
      }
      if(title&&section==='next'){
        var upcoming=snapshot.upcoming||[], eligible=snapshot.prepare||[];
        if(snapshot.scheduleError)lines.push(snapshot.scheduleError);
        else if(!upcoming.length)lines.push('No more aired episodes');
        function rowLabel(row){return 'S'+row.season+' · E'+row.episode+(row.episodeTitle?' '+row.episodeTitle:'');}
        upcoming.forEach(function(row){
          var parts=[rowLabel(row),row.stage||row.detail||row.status,miniPicture(row.miniQuality)];
          if(row.audio&&row.audio.length)parts.push('Audio '+row.audio.map(miniLanguage).join(', '));
          if(row.subtitles&&row.subtitles.length)parts.push('Subtitles '+row.subtitles.map(miniLanguage).join(', '));
          lines.push(parts.filter(Boolean).join(' · '));
        });
        if(!connection&&!sending&&eligible.length)actions.push(['Prepare missing',function(){
          var single=eligible.length===1;
          showDialog(single?'Prepare this episode?':'Prepare these episodes?',upcoming.filter(function(row){return eligible.indexOf(row.id)>=0;})
            .map(rowLabel).join('\n')+'\n'+(single?'Only this episode moves':'Only these episodes move')+' up in the Mini queue.',
            [[single?'Prepare episode':'Prepare episodes',function(){panel=dialog;send('prepare',{episodes:eligible});}]],enter('next','Prepare missing'));
        }]);
        else if(!connection&&upcoming.length)lines.push('No missing episodes can move up right now.');
      }
      if(!sending&&(snapshot||connection))actions.push(['Check connection',refresh]);
      var heading={next:'Next four',audio:'Audio',subtitles:'Subtitles',alerts:'Notify me when ready'}[section]||'On the Mini';
      var message=lines.join('\n');
      var labels=actions.map(function(action){return action[0];}).concat(['Cancel']);
      if(old&&dialog===old){
        buttons=Array.prototype.map.call(old.querySelectorAll('button'),function(button){return button.textContent;});
        if(buttons.join('\n')===labels.join('\n')){
          old.querySelector('p').textContent=message;
          Array.prototype.forEach.call(old.querySelectorAll('button'),function(button,index){
            if(index<actions.length)button.onclick=actions[index][1];
          });
          return;
        }
      }
      showDialog(heading+' · '+item.name,message,actions,back);
      panel=dialog;
      panel.classList.add('miniDialog');
      if(!snapshot&&!connection)panel.dataset.loading='true';
      if(focus||selected)focusDialog(focus||selected);
    }
    render();
    refresh();
  }
  function details(item,selectedLabel){
    item=item&&item.name?item:currentItem();
    if(!item)return;
    var id=trakt.key(item), cache=window.lettoCache.info(item), actions=[], notes=[];
    var health=window.lettoCache.health&&window.lettoCache.health();
    var playLabel=item.progress||(trakt.point(id)||{}).position?'Resume':item.number?'Watch live':cache&&cache.status==='Ready'?'Play':'Open';
    if(item.app||item.number||cache&&cache.status==='Ready')actions.push([playLabel,function(){play(item);}]);
    if(window.lettoCache.hasMiniActions&&window.lettoCache.hasMiniActions(item))
      actions.push(['On the Mini',function(){miniStatus(item,'home');}]);
    var status=miniSummary(item,cache);
    if(status)notes.push(status);
    if(cache&&cache.status==='Ready'&&cache.pendingCaption)notes.push(cache.pendingCaption+' captions pending');
    if(cache&&cache.status!=='Ready'&&cache.status!=='Mini offline'){
      if(cache.stage)notes.push(cache.stage);
      if(health&&health.status==='degraded'&&health.message)notes.push(health.message);
      if(cache.prioritized){
        notes.push('Prioritized — downloading next');
      }else if(window.lettoCache.prioritize){
        actions.push(['Download first',function(){
          window.lettoCache.prioritize(item,function(ok){
            closeDialog();
            api.toast(ok?'Prioritized — downloading next':'Could not prioritize right now');
          });
        }]);
      }
    }
    if(id){
      var family=trakt.family(id), recent=trakt.history(id), point=trakt.point(id);
      var tag=id.charAt(0)==='e'?'S'+id.split('-')[2]+' · E'+id.split('-')[3]:id.charAt(0)==='m'?'Movie':'Series';
      var score=item.score||(recent[0]&&recent[0].score);
      notes.push([tag,score?'Trakt '+score+'/10':'',trakt.rating(id)?'You '+trakt.rating(id)+'/10':'',
        !actions.length?'Unavailable':''].filter(Boolean).join('   ·   '));
      if(point&&point.position)notes.push(Math.ceil((point.duration-point.position)/60)+' min left · '+point.source);
      if(item.watchedAt)notes.push('Watched '+trakt.date(item.watchedAt));
      else if(recent.length)notes.push('Last watched '+trakt.date(recent[0].watchedAt));
      var saveLabel=trakt.saved(item)?'Remove from Watchlist':'Add to Watchlist';
      actions.push([saveLabel,function(){
        trakt.toggle(item);details(item,trakt.saved(item)?'Remove from Watchlist':'Add to Watchlist');
      }]);
      function rate(target,kind){
        var label='Rate '+kind;
        actions.push([label,function(){editRating(item,target,label);}]);
      }
      rate(id,id===family?(id.charAt(0)==='m'?'movie':'series'):'episode');
      if(family!==id)rate(family,'series');
      if(item.historyId){
        actions.push(['Remove play',function(){
          showDialog('Remove this play?',item.name+' · '+trakt.date(item.watchedAt)+'\nOther plays will stay in your history.',
            [['Remove play',function(){trakt.send('remove',id,{historyId:item.historyId});closeDialog();cacheUpdate(true);}]],
            function(){details(item,'Remove play');});
        }]);
      }else if(id.charAt(0)!=='s'){
        actions.push(['Mark watched',function(){
          showDialog('Mark as watched?',item.name+' · '+tag+'\nAdd one play to your Trakt history.',
            [['Mark watched',function(){trakt.send('watch',id);closeDialog();api.toast('Play queued for Trakt');}]],
            function(){details(item,'Mark watched');});
        }]);
      }
      if(trakt.status()){notes.push(trakt.status());actions.push(['Retry sync',function(){trakt.retry();closeDialog();}]);}
    }
    if(!notes.length||item.description)notes.push((item.description||[item.source,item.episode,item.meta].filter(Boolean).join(' · ')).slice(0,170));
    if(cache&&cache.quality)notes.push(cache.quality);
    showDialog(item.name,notes.join('\n'),actions);
    if(status)dialog.classList.add('miniDialog');
    if(selectedLabel)focusDialog(selectedLabel);
  }
  function cinema(anchor,exact){
    function action(icon,label,kind){
      return '<button type="button" class="libraryIcon '+(kind||'')+'" aria-label="'+label+'">'+window.lettoIcon(icon)+'</button>';
    }
    var html=shelves.map(function(s,i){
      if(isYouTubeShelf(s.name)){
        var home=s.items[s.items.length-1], items=s.items.slice(0,-1);
        return '<section class="rail youtubeRail" id="rail'+i+'"><h3>'+
          '<button class="heading"><span aria-hidden="true">▶</span>'+safeText(s.name)+'</button>'+
          (home.topicLabel?'<small class="youtubeTopicLabel">Based on your topics · '+safeText(home.topicLabel)+'</small>':'')+
          '<span class="pager"'+(items.length>size?'':' hidden')+'><button class="prev" aria-label="Previous videos">‹</button>'+
          '<span class="count"></span><button class="next" aria-label="More videos">›</button></span></h3>'+
          (home.description?'<p class="youtubeStatus">'+safeText(home.description)+'</p>':'')+
          '<div class="clip"><div class="row">'+items.map(card).join('')+'</div></div>'+card(home)+'</section>';
      }
      return '<section class="rail" id="rail'+i+'"><h3><button class="heading">'+safeText(s.name)+'</button>'+
        '<span class="pager"><button class="prev" aria-label="Previous titles">‹</button><span class="count"></span><button class="next" aria-label="More titles">›</button></span></h3>'+
        '<div class="clip"><div class="row">'+s.items.map(card).join('')+'</div></div></section>';
    }).join('');
    var pinEnabled=window.lettoCache.enabled();
    var utility=action('airplay','AirPlay')+
      (pinEnabled?action('offline','Keep offline','cachePin')+action('corner','Canale 5 in corner','cornerAction'):'');
    screen('cinema','<div class="wall"></div>'+top(dock(section==='home'?'Home':'Library')+'<button type="button" class="connection" role="status" hidden></button>')+
      '<div class="utility">'+utility+'</div><h1 class="libraryTitle">Library</h1>'+
      '<div class="hero"><small></small><h1></h1><p class="heroAction"></p><p class="blurb"></p><div class="heroButtons">'+
      '<button class="resumeAction" type="button"><span class="resumePlay" aria-hidden="true"></span>'+
      '<span class="resumeRemaining"></span></button><button type="button" class="detailsAction" aria-label="Details">'+window.lettoIcon('info')+'</button>'+
      '<button class="saveAction" type="button" aria-label="Add to Watchlist" hidden><svg width="30" height="34" viewBox="0 0 24 28" aria-hidden="true"><path d="M5 3h14v22l-7-5-7 5z" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"/></svg></button><span class="miniStatus" role="status"></span></div></div>'+
      '<div class="shelf"><div class="stack">'+html+'</div></div>'+
      (shelves.length?'':'<div class="emptyLibrary"><p>No titles available</p><button>Search</button></div>'));
    host.dataset.section=section;
    updateConnection();
    stack=host.querySelector('.stack');
    wall=host.querySelector('.wall');
    var h=host.querySelector('.hero');
    hero={status:h.querySelector('.miniStatus'),source:h.querySelector('small'),title:h.querySelector('h1'),action:h.querySelector('.heroAction'),
      resume:h.querySelector('.resumeAction'),remaining:h.querySelector('.resumeRemaining'),summary:h.querySelector('.blurb')};
    var actions=dockActions().concat([openMini,airplay]);
    if(pinEnabled)actions.push(function(){
      var item=currentItem();
      if(item)window.lettoCache.pin(item);
    },function(){
      var base=window.lettoCache.corner();
      if(base)api.launch(config.cornerApp||'com.gathin.letto.corner','Canale 5',{base:base});
      else api.toast('Canale 5 corner is unavailable');
    });
    row('.dock button,.connection,.utility button',actions);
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
      row('#rail'+i+' .showCard,#rail'+i+' .youtubeHome',s.items.map(function(t){
        return function(){
          if(section==='home'&&feedSettled)homeDefault=false;
          if(section==='library')details(t);else play(t);
        };
      }));
      s.items.forEach(function(t,j){
        if(t.number||t.stream)t.label=rows[i+1][j].querySelector('.label');
        if(t.stream){
          t.subLabel=rows[i+1][j].querySelector('small');
          var logo=rows[i+1][j].querySelector('.streamLogo');
          if(logo){
            var station=rows[i+1][j].querySelector('.station');
            logo.onload=function(){station.hidden=true;};
            logo.onerror=function(){logo.remove();};
            if(logo.complete&&logo.naturalWidth)station.hidden=true;
          }
          rows[i+1][j].setAttribute('aria-label','Watch live '+t.name);
        }
        t.cacheFlag=rows[i+1][j].querySelector('.cacheFlag');
        if(t.progress){
          var label=[t.name,t.episode,Math.floor(100*t.progress.position/t.progress.duration)+' percent watched'];
          rows[i+1][j].setAttribute('aria-label',label.filter(Boolean).join(', '));
        }
      });
    });
    if(section==='home'&&shelves.length){
      heroRow=rows.length;
      row('.heroButtons button',[function(){play(currentItem());},details,function(){trakt.toggle(currentItem());feature();updateConnection();}]);
    }
    if(!shelves.length){
      host.querySelector('.hero').hidden=true;
      row('.emptyLibrary button',[dockActions()[2]]);
    }else if(section==='home'){paint();feature();}
    var target=heroRow>0?heroRow:Math.min(page+1,rows.length-1);
    var index=heroRow>0?0:selected;
    if(anchor&&exact){
      target=anchor.row===0?0:(anchor.view==='home'&&anchor.row===anchor.shelves.length+1&&heroRow>0?heroRow:Math.min(page+1,rows.length-1));
      index=target===0||target===heroRow?anchor.index:selected;
    }
    focus(target,index);
    guide();
    guideTimer=setInterval(guide,60000);
  }
  function cacheUpdate(fromFeed){
    syncTopics();
    updateConnection();
    if(mode!=='cinema'||dialog||document.querySelector('#lettoLocalPlayer'))return;
    var revision=window.lettoCache.feed();
    if(!fromFeed&&revision&&revision!==deliveredFeed&&revision!==loadingFeed){
      loadingFeed=revision;
      var stamp=session;
      feed.load(function(){
        if(stamp!==session)return;
        deliveredFeed=revision;loadingFeed=null;cacheUpdate(true);
      },function(){if(stamp===session)loadingFeed=null;});
    }
    if(section==='home')refreshDiscovery();
    var anchor=snapshot(), fresh=catalogue();
    var same=fresh.length===library.length&&fresh.every(function(t,i){
      var previous=library[i];
      return t.liveID===previous.liveID&&t.stream===previous.stream&&t.logo===previous.logo&&
        (!t.stream||(t.quality===previous.quality&&t.expiresAt===previous.expiresAt&&JSON.stringify(t.schedule)===JSON.stringify(previous.schedule)))&&
        t.youtubeID===previous.youtubeID&&t.historyId===previous.historyId&&t.activityId===previous.activityId&&t.name===previous.name&&t.app===previous.app&&t.cacheId===previous.cacheId&&t.cacheLookup===previous.cacheLookup&&
        t.up===previous.up&&sameProgress(t.progress,previous.progress)&&
        t.collection===previous.collection&&t.activityBadge===previous.activityBadge&&t.episode===previous.episode&&t.episodeTitle===previous.episodeTitle&&t.art===previous.art&&
        t.description===previous.description&&t.topicLabel===previous.topicLabel&&t.duration===previous.duration&&t.badge===previous.badge&&
        (!t.up||JSON.stringify(t.params)===JSON.stringify(previous.params));
    });
    if(!same){
      paginate(fresh);
      if(restoreShelf&&shelves.some(function(s){return s.name===restoreShelf[4];})){
        cinema();
        restoreShortcut();
        return;
      }
      if(section==='home'&&homeDefault&&shelves.length){
        selectDefaultHome();
        delete contentFocus.home;
        var keepAnchor=anchor.row===0||(anchor.row===anchor.shelves.length+1&&sameItem(anchor.item,currentItem()))?anchor:null;
        cinema(keepAnchor,!!keepAnchor);
        return;
      }
      locate(anchor);
      cinema(anchor,true);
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
    screen('search',top(dock('Search'))+'<h1 class="pageTitle">Search</h1>'+
      '<div class="searchBar"><input class="searchField" type="search" aria-label="Search movies and series" placeholder="Search movies and series" maxlength="80">'+
      '<button class="searchClear" type="button" aria-label="Clear search">×</button></div>'+
      '<p class="searchStatus" role="status"></p><button class="searchRetry" type="button" hidden>Retry</button><div class="searchPosters"></div>'+
      '<button type="button" class="searchDetails" hidden>Details</button><p class="searchCredit">Italian availability by JustWatch</p>');
    finder.mount(host,dockActions(),backToView,function(t){api.launch(t.app,t.name,t.params,null,true);},details);
  }
  var lastWheel=0;
  host.addEventListener('wheel',function(e){
    if(mode!=='cinema'||dialog||!e.deltaY)return;
    e.preventDefault();
    if(Date.now()-lastWheel<65)return;
    lastWheel=Date.now();
    jump(Math.min(shelves.length-1,Math.max(0,page+(e.deltaY>0?1:-1))),0);
  });
  function apps(anchor,exact){
    var list=api.apps(), html=top(dock('Apps'))+'<div class="appsTitle"><h1 class="pageTitle">Apps</h1>'+
      '<button class="manageApps">Manage Apps</button></div><p class="appNotice" role="status"></p><div class="appShelf">';
    for(var i=0;i<list.length;i+=5)html+='<div class="appRow">'+list.slice(i,i+5).map(function(a){
      return '<button aria-label="'+safeText(a.title).replace(/"/g,'&quot;')+'"><img src="'+a.icon+'" alt=""><span>'+safeText(a.title)+'</span></button>';
    }).join('')+'</div>';
    screen('apps',html+'</div>');
    row('.dock button,.manageApps',dockActions().concat([function(){history.push(snapshot());enter('grid');}]));
    for(var j=0;j<list.length;j+=5)row('.appRow:nth-child('+(1+j/5)+') button',
      list.slice(j,j+5).map(function(a){return function(){
        var notice=host.querySelector('.appNotice');
        notice.textContent='Opening '+a.title+'…';
        api.launch(a.id,a.title,null,null,false,function(opened){
          notice.textContent=opened?'':a.title+' could not be opened.';
        });
      };}));
    if(anchor&&exact)focus(anchor.row,anchor.index);
    else if(anchor&&anchor.row>0)focus(anchor.row,anchor.index);
    else focus(0,3);
  }
  function airplay(){
    history.push(snapshot());
    var target=safeText(config.airPlayTarget||'Letto');
    screen('airplay',top('')+'<div class="info"><h1>AirPlay</h1>On your iPhone or Mac, open Control Centre, choose Screen Mirroring and select '+target+'.<br><button>Back</button></div>');
    row('button',[backToView]);focus(0,0);
  }
  var pressedButton;
  document.addEventListener('keyup',function(e){
    if(e.keyCode!==13||!pressedButton)return;
    var button=pressedButton;
    pressedButton=null;
    button.classList.remove('pressed');
    if(button===document.activeElement&&host.contains(button))button.click();
    e.preventDefault();e.stopImmediatePropagation();
  },true);
  window.addEventListener('blur',function(){
    if(pressedButton)pressedButton.classList.remove('pressed');
    pressedButton=null;
  });
  document.addEventListener('keydown',function(e){
    var k=e.keyCode;
    if(mode==='grid'||(mode==='search'&&!dialog)||document.getElementById('lettoLocalPlayer')||
       [13,37,38,39,40,461,27].indexOf(k)<0)return;
    e.preventDefault();e.stopImmediatePropagation();
    restoreShelf=null;
    if(e.repeat&&(k===27||k===461||k===13))return;
    if(k===13){
      pressedButton=dialog?dialog.querySelector('.active'):active;
      if(pressedButton)pressedButton.classList.add('pressed');
      return;
    }
    if(dialog){
      var buttons=Array.prototype.slice.call(dialog.querySelectorAll('button'));
      var current=dialog.querySelector('.active');
      var index=buttons.indexOf(current);
      if(k===27||k===461)(dialogBack||closeDialog)();
      else {
        current.classList.remove('active');
        var destination=index+(k===37||k===38?-1:1);
        if(dialog.classList.contains('topicsDialog')&&(k===38||k===40)){
          if(k===38)destination=index<3?index:index<6?index-3:index===6?3:5;
          else destination=index<3?index+3:index<6?(index===3?6:7):index;
        }
        if(dialog.classList.contains('miniDialog')&&(k===38||k===40)){
          var distance=Infinity;
          destination=index;
          buttons.forEach(function(button,i){
            var dy=(button.offsetTop-current.offsetTop)*(k===38?-1:1);
            if(dy<=0)return;
            var score=dy*dialog.offsetWidth+Math.abs(button.offsetLeft-current.offsetLeft);
            if(score<distance){distance=score;destination=i;}
          });
        }
        var next=buttons[Math.max(0,Math.min(buttons.length-1,destination))];
        next.classList.add('active');
        next.focus();
      }
      return;
    }
    if((mode==='cinema'||mode==='apps')&&(k===38||k===40)&&y===0){
      if(k===40)restoreContent();
      return;
    }
    if(mode==='apps'&&k===38&&y===1)return focus(0,x===0?(dockFocus.apps===undefined?3:dockFocus.apps):5);
    if(mode==='cinema'&&(k===38||k===40)){
      var tab=dockFocus[section];
      if(tab===undefined)tab=section==='home'?0:1;
      if(!shelves.length){if(k===38)focus(0,tab);return;}
      if(y===heroRow){
        if(k===38)return focus(0,tab);
        if(section==='home'&&feedSettled)homeDefault=false;
        return focus(page+1,selected);
      }
      if(k===38&&section==='home'&&y===1)return focus(heroRow,0);
      if(k===38&&y===1)return focus(0,tab);
      if(shelves[y-1]&&shelves[y-1].name===forYouShelf){
        var last=shelves[y-1].items.length-1;
        if(k===38&&x<last){topicOpener=x;return focus(y,last);}
        if(k===40&&x===last&&last>0)return focus(y,Math.min(topicOpener,last-1));
      }
      var dest=y+(k===38?-1:1);
      if(dest>=1&&dest<=shelves.length){
        if(section==='home'&&feedSettled)homeDefault=false;
        focus(dest,shelves[dest-1].cursor);
      }
      return;
    }
    if(k===461||k===27){
      if(mode==='apps'||mode==='airplay'||section==='library')backToView();
      else if(mode==='cinema'&&heroRow>0)focus(heroRow,0);
    } else {
      if(mode==='cinema'&&section==='home'&&feedSettled&&y>=1&&y<=shelves.length&&(k===37||k===39))homeDefault=false;
      focus(y+(k===38?-1:k===40?1:0),x+(k===37?-1:k===39?1:0));
    }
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
      if(p.lettoShortcut&&(stored==='grid'||stored==='cinema')){
        var name='jaack',previous;
        try{
          if(localStorage.getItem('letto.profile')==='alexa')name='alexa';
          previous=JSON.parse(localStorage.getItem('letto.focus'));
        }catch(ignore){}
        startViewer(name,stored,previous);
      }
      else choose();
    }else if(p.lettoShortcut&&viewer==='cinema'&&(mode==='cinema'||mode==='apps')&&active)active.focus();
  }
  ['webOSLaunch','webOSRelaunch'].forEach(function(n){
    document.addEventListener(n,route);window.addEventListener(n,route);
  });
  document.addEventListener('visibilitychange',function(){
    if(!document.hidden && viewer==='cinema'){
      refreshLibrary(true);window.lettoCache.refresh();if(mode==='cinema')guide();
      if((mode==='apps'||mode==='airplay')&&active)active.focus();
    }
  });
  return {choose:choose,start:route,returnFromManagement:function(){
    if(mode!=='grid'||!history.length)return false;
    save('cinema');backToView();return true;
  }};
};
