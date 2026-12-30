// Cache addresses are shipped by the mini in its existing private Home feed.
window.lettoCache = (function () {
  'use strict';
  var endpoint='', view=null, listener, generation=0, polling=false, opening=false, reachable=false;
  var identity=/^(?:m-[1-9][0-9]{0,11}|e-[1-9][0-9]{0,11}-[1-9][0-9]{0,2}-[1-9][0-9]{0,3})$/;
  var pending={}, sending={}, release={};
  var receiptKey='letto.completed.v1';
  var pendingCheckpoints={}, sendingCheckpoint={}, sendingSeed={};
  var checkpointKey='letto.checkpoints.v1';
  var topicsKey='letto.youtube.topics.v1', sharedTopicsKey='letto.youtube.shared-topics.v1';
  var topicIDs=['travel','coffee','design','tech','cooking','photography'];
  var localTopics=[], sharedTopics=null, topicMode='', topicWrites=0;
  try {pending=JSON.parse(localStorage.getItem(receiptKey))||{};} catch(ignore){}
  try {pendingCheckpoints=JSON.parse(localStorage.getItem(checkpointKey))||{};} catch(ignore){}
  try {
    var saved=JSON.parse(localStorage.getItem(topicsKey));
    if(Array.isArray(saved))localTopics=topicIDs.filter(function(id){return saved.indexOf(id)>=0;});
    saved=JSON.parse(localStorage.getItem(sharedTopicsKey));
    if(validSharedTopics(saved))sharedTopics=saved;
  } catch(ignore){}
  function validSharedTopics(data){
    return data&&Number.isSafeInteger(data.revision)&&data.revision>0&&Array.isArray(data.topics)&&
      data.topics.length<=topicIDs.length&&data.topics.every(function(id,index){
        return topicIDs.indexOf(id)>=0&&data.topics.indexOf(id)===index;
      });
  }
  function rememberLocalTopics(topics){
    localTopics=topics.slice();
    try {localStorage.setItem(topicsKey,JSON.stringify(localTopics));} catch(ignore){}
  }
  function acceptSharedTopics(data){
    if(!validSharedTopics(data)||sharedTopics&&data.revision<=sharedTopics.revision)return;
    sharedTopics=data;
    try {localStorage.setItem(sharedTopicsKey,JSON.stringify(data));} catch(ignore){}
    // Keep the legacy key usable by the previous TV package during rollback.
    rememberLocalTopics(data.topics);
  }
  function youtubeTopics(){
    return (sharedTopics&&topicMode!=='local'?sharedTopics.topics:localTopics).slice();
  }
  function saveYoutubeTopics(topics,done){
    if(reachable&&topicMode==='local'){
      rememberLocalTopics(topics);
      done(true);
      return;
    }
    var target=endpoint;
    request('POST','youtube/topics',{topics:topics},function(data){
      if(endpoint!==target||!validSharedTopics(data)||data.topics.join(',')!==topics.join(',')){
        done(false);
        return;
      }
      topicWrites++;
      topicMode='shared';
      acceptSharedTopics(data);
      done(true);
    });
  }
  function address(value) {
    return typeof value==='string' && /^http:\/\/(?:10\.[0-9.]+|192\.168\.[0-9.]+|172\.(?:1[6-9]|2[0-9]|3[01])\.[0-9.]+):19187\/[a-f0-9]{48}$/.test(value);
  }
  var profile='jaack',epoch=0;
  function selectProfile(name){
    profile=name;
    var suffix=name==='jaack'?'':'.'+name;
    epoch++;generation++;
    endpoint='';view=null;polling=opening=reachable=false;
    pending={};pendingCheckpoints={};sending={};release={};sendingCheckpoint={};sendingSeed={};
    receiptKey='letto.completed.v1'+suffix;
    checkpointKey='letto.checkpoints.v1'+suffix;
    try{pending=JSON.parse(localStorage.getItem(receiptKey))||{};}catch(ignore){}
    try{pendingCheckpoints=JSON.parse(localStorage.getItem(checkpointKey))||{};}catch(ignore){}
    window.lettoTrakt.selectProfile(suffix);
  }
  function request(method,path,data,callback) {
    var stamp=epoch;
    function done(reply){if(stamp===epoch)callback(reply);}
    if (!endpoint) { done(null); return; }
    var xhr=new XMLHttpRequest();
    try {
      xhr.open(method,endpoint+'/api/'+(profile==='jaack'?'':'profiles/'+profile+'/')+path,true);
      xhr.timeout=/^(search|youtube\/for-you)\?/.test(path)?45000:/^title-actions/.test(path)?20000:1800;
      xhr.onload=function() {
        var parsed=null;
        if(xhr.status===200 && xhr.responseText.length<(path==='trakt'?12000000:600000)){
          try{parsed=JSON.parse(xhr.responseText);}catch(ignore){}
        }
        done(parsed);
      };
      xhr.onerror=xhr.ontimeout=function(){done(null);};
      if(data)xhr.setRequestHeader('Content-Type','application/json');
      xhr.send(data?JSON.stringify(data):null);
    }catch(ignore){done(null);}
  }
  function refresh() {
    if(!endpoint||polling||document.hidden)return;
    var stamp=++generation, topicStamp=topicWrites;
    polling=true;
    request('GET','state',null,function(data){
      if(stamp!==generation)return;
      polling=false;
      reachable=!!(data&&(data.viewer===profile||(!data.viewer&&profile==='jaack'))&&data.items&&data.up&&Array.isArray(data.films)&&Array.isArray(data.pins));
      if(reachable){
        view=data;
        if(Object.prototype.hasOwnProperty.call(data,'youtubeTopics')){
          topicMode='shared';
          acceptSharedTopics(data.youtubeTopics);
        }else if(topicStamp===topicWrites){
          topicMode='local';
        }
      }
      if(listener)listener();
      window.dispatchEvent(new Event('letto-cache-state'));
      if(reachable){
        if(window.lettoTrakt)window.lettoTrakt.connect(request,listener);
        sendReceipts();
        if(view.resume){
          Object.keys(pendingCheckpoints).forEach(sendCheckpoint);
          Object.keys(view.items).forEach(seedResume);
        }
      }
    });
  }
  function configure(value) {
    var target=address(value)?value:'';
    if(target===endpoint)return;
    if(window.lettoTrakt)window.lettoTrakt.reset();
    endpoint=target;polling=false;reachable=false;view=null;topicMode='';generation++;
    refresh();
  }
  function cardId(item) {
    var id=view&&(item.cacheId||view.up[item.cacheLookup]);
    return typeof id==='string'&&identity.test(id)?id:'';
  }
  // Describe the checked picture the TV will play, for example "Upscaled to 4K from 1080p · SDR".
  function pictureQuality(data) {
    var value='tvQuality' in data?data.tvQuality:data.quality;
    if(!value||[480,576,720,1080,1440,2160].indexOf(value.height)<0)return '';
    var range=value.hdr===true?'HDR':'SDR';
    if(value.upscaled!==true)return (value.height===2160?'Native 4K':value.height+'p')+' · '+range;
    var from=[480,576,720,1080].indexOf(value.sourceHeight)>=0?' from '+value.sourceHeight+'p':'';
    if(from&&value.sourceMbps>0&&value.sourceMbps<100)from+=' at '+value.sourceMbps+' Mbps';
    return 'Upscaled to '+(value.height===2160?'4K':value.height+'p')+from+' · '+range;
  }
  function info(item) {
    var id=cardId(item);
    var data=id&&view.items[id];
    if(!data||['Ready','Queued','Source unavailable'].indexOf(data.status)<0)return null;
    var subtitles=Array.isArray(data.subtitles)?data.subtitles.filter(function(code){
      return typeof code==='string'&&/^[a-z]{3}$/.test(code)&&
        (view.miniActions===true||['ita','eng','spa'].indexOf(code)>=0);
    }):[];
    var episodeTitle=typeof data.episodeTitle==='string'?data.episodeTitle.trim().slice(0,120):'';
    var intro=data.intro;
    if(!intro||!Number.isFinite(intro.start)||!Number.isFinite(intro.end)||intro.start<0||intro.start>=intro.end)intro=null;
    var stage=typeof data.stage==='string'?data.stage.trim().slice(0,60):'';
    var pendingCaption={ita:'Italian',eng:'English',spa:'Spanish'}[data.pendingCaption];
    return {id:id,status:reachable?data.status:'Mini offline',pinned:data.pinned===true,
      prioritized:data.prioritized===true,stage:stage,intro:intro,
      pendingCaption:pendingCaption,subtitles:subtitles,originalLanguage:data.original_language,
      episodeTitle:episodeTitle,quality:data.status==='Ready'?pictureQuality(data):''};
  }
  function hasMiniActions(item) {
    return !!(view&&view.miniActions===true&&cardId(item));
  }
  function titleActions(item, next, done) {
    var id=cardId(item);
    if(!id){done(null);return;}
    request('GET','title-actions?id='+encodeURIComponent(id)+(next?'&next=1':''),null,done);
  }
  function miniCommand(item, action, options, done) {
    var id=cardId(item);
    if(!id){done(null);return;}
    request('POST','title-actions',Object.assign({id:id,action:action},options),done);
  }
  function health() {
    return reachable&&view&&view.health&&typeof view.health.status==='string'?view.health:null;
  }
  function event(id,action,done,session){
    request('POST','event',{id:id,session:session,action:action},done||function(){});
  }
  function storeCheckpoints(){
    try {localStorage.setItem(checkpointKey,JSON.stringify(pendingCheckpoints));} catch(ignore){}
  }
  function sendCheckpoint(id){
    var pendingPoint=pendingCheckpoints[id];
    if(!pendingPoint || sendingCheckpoint[id])return;
    sendingCheckpoint[id]=true;
    request('POST','event',pendingPoint,function(reply){
      delete sendingCheckpoint[id];
      if(pendingCheckpoints[id]!==pendingPoint){
        sendCheckpoint(id);
      }else if(reply&&typeof reply.ok==='boolean'){
        delete pendingCheckpoints[id];
        storeCheckpoints();
        if(reply.ok&&view&&view.resume)view.resume[id]=pendingPoint.point;
      }
    });
  }
  function seedResume(id){
    if(!identity.test(id)||view.items[id].status!=='Ready'||id in view.resume||
        pendingCheckpoints[id]||sendingSeed[id])return;
    var saved=window.lettoResume.read(id);
    if(!saved)return;
    sendingSeed[id]=true;
    request('POST','event',{id:id,session:'letto-resume-seed',action:'resume-seed',
      point:{position:saved.position,duration:saved.duration}},function(){delete sendingSeed[id];});
  }
  function storeReceipts(){
    try {localStorage.setItem(receiptKey,JSON.stringify(pending));} catch(ignore){}
  }
  function sendReceipts(){
    if(!endpoint)return;
    Object.keys(pending).forEach(function(session){
      if(sending[session])return;
      var id=pending[session];
      sending[session]=true;
      event(id,'complete',function(reply){
        delete sending[session];
        if(!reply || typeof reply.ok!=='boolean')return;
        delete pending[session];
        storeReceipts();
        if(release[session]){
          request('POST','event',release[session],function(){});
          delete release[session];
        }
      },session);
    });
  }
  function pin(item) {
    var data=info(item);
    if(data)event(data.id,'pin',refresh,'letto-pin-action');
  }
  function prioritize(item,done) {
    var data=info(item);
    if(!data||data.status==='Ready'||data.status==='Mini offline'){if(done)done(false);return;}
    request('POST','event',{id:data.id,action:'prioritize'},function(reply){
      var ok=!!(reply&&reply.ok);
      if(ok&&view&&view.items&&view.items[data.id])view.items[data.id].prioritized=true;
      refresh();
      if(done)done(ok);
    });
  }
  function next(id){
    var entry=view&&view.next&&view.next[id];
    if(!entry||!identity.test(entry.id)||typeof entry.name!=='string'||
       !Number.isInteger(entry.season)||!Number.isInteger(entry.episode))return null;
    return {name:entry.name,cacheId:entry.id,episode:'S'+entry.season+' E'+entry.episode,
      episodeTitle:typeof entry.episodeTitle==='string'?entry.episodeTitle.trim().slice(0,120):'',
      status:reachable?entry.status:'Mini offline'};
  }
  function home(){if(endpoint)request('POST','home',{},function(){});}
  function mini(done){request('GET','mini',null,done);}
  function miniAction(payload,done){request('POST','mini',payload,done);}
  function search(query,availability,done){
    request('GET','search?q='+encodeURIComponent(query)+(availability?'&availability=1':''),null,done);
  }
  function play(item,fallback,onExit,replace) {
    if(opening)return;
    var data=info(item);
    if (!data || data.status!=='Ready') { fallback(); return; }
    var session=Date.now().toString(36)+'-'+Math.random().toString(36).slice(2)+'-play';
    opening=true;
    var media=endpoint+'/media/'+(profile==='jaack'?'':profile+'/')+data.id+'.mp4';
    var shared=!!view.resume, step=0;
    var source='TV';
    request('POST','event',{id:data.id,session:session,action:'start',sharedResume:shared,tvPicture:true,
      recover:shared?pendingCheckpoints[data.id]:undefined},function(reply){
      opening=false;
      if(document.hidden){if(reply&&reply.ok)event(data.id,'stop',null,session);return;}
      if(!reply||!reply.ok){fallback();return;}
      if(replace&&!replace()) {event(data.id,'stop',null,session);return;}
      var heartbeat=setInterval(function(){event(data.id,'heartbeat',null,session);},25000);
      var show=/^e-([1-9][0-9]*)-([0-9]+)-([0-9]+)$/.exec(data.id);
      var future=show&&view.futureLanguages ? {
        after:view.futureLanguageAfter&&view.futureLanguageAfter[show[1]],
        current:function(){return view&&view.futureLanguages&&view.futureLanguages[show[1]];},
        save:function(code,done){
          request('POST','event',{id:data.id,action:'future-language',language:code},function(reply){
            if(reply&&reply.ok&&view&&view.futureLanguages&&view.futureLanguages[show[1]]!==code){
              view.futureLanguageAfter=view.futureLanguageAfter||{};
              view.futureLanguageAfter[show[1]]=[Number(show[2]),Number(show[3])];
              view.futureLanguages[show[1]]=code;
            }
            done(!!(reply&&reply.ok));
          });
        }
      } : null;
      var showKey=show?show[1]:data.id;
      // Keep consecutive selections in order even if the viewer changes tracks quickly.
      var trackWrites=[];
      function sendTrackPreference() {
        request('POST','event',trackWrites[0],function(){
          trackWrites.shift();
          if(trackWrites.length)sendTrackPreference();
        });
      }
      // Play the Mini's checked 4K or HDR TV copy when it has one, with the ordinary file as fallback.
      var picture=/^(uhd|hdr|upscaled)$/.test(reply.picture||'');
      var pictureUrl=endpoint+'/media/'+(profile==='jaack'?'':profile+'/')+data.id+'.tv.mp4';
      window.openLettoLocalPlayer(item.name,picture?pictureUrl:media,function(replaced,uhdFailed){
        clearInterval(heartbeat);
        var stop={id:data.id,session:session,action:'stop',uhdFailed:uhdFailed===true};
        if(pending[session])release[session]=stop;
        else request('POST','event',stop,function(){});
        if(!replaced&&onExit)onExit();
      },fallback,data.subtitles.map(function(code){
        return {code:code,url:endpoint+'/media/'+(profile==='jaack'?'':profile+'/')+data.id+'.'+code+'.vtt'};
      }),data.id,{
        resume:reply.resume, future:future, originalLanguage:data.originalLanguage,
        recheckTrack:hasMiniActions(item)?function(kind,code,done){
          miniCommand(item,kind==='audio'?'audio-recheck':'recheck',{language:code},done);
        }:null,
        trackPreference:view.trackPreferences&&view.trackPreferences[showKey],
        saveTrackPreference:function(kind,code){
          if(!view||!view.trackPreferences)return;
          var saved=view.trackPreferences[showKey]||{};
          saved[kind]=code;
          view.trackPreferences[showKey]=saved;
          var update={id:data.id,action:'track-preference'};
          update[kind]=code;
          trackWrites.push(update);
          if(trackWrites.length===1)sendTrackPreference();
        },
        episodeTitle:item.episodeTitle||data.episodeTitle,
        compatibleUrl:picture?media:null,
        nativeUhd:reply.nativeUhd===true,
        canSwitchUhd:function(){
          var current=view&&view.items[data.id];
          return !!(reachable&&current&&current.nativeUhd===true);
        },
        switchUhd:function(done){
          event(data.id,'select-uhd',function(result){done(result&&result.ok?pictureUrl:null,media);},session);
        },
        reportUhd:function(played,done){
          event(data.id,played?'uhd-played':'uhd-failed',done,session);
        },
        activity:function(op,position,duration){
          if(!shared||!window.lettoTrakt||!window.lettoTrakt.enabled())return;
          if(op!=='finish'&&!(position>=0&&position<duration&&duration<=86400))return;
          window.lettoTrakt.send(op,data.id,{session:session,position:position,duration:duration,source:source});
        },
        checkpoint:function(point){
          if(!shared)return;
          pendingCheckpoints[data.id]={id:data.id,session:session,action:'checkpoint',step:++step,point:point,source:source};
          storeCheckpoints();sendCheckpoint(data.id);
        },
        intro:function(){var latest=info(item);return latest&&latest.intro||null;},
        next:function(){return next(data.id);},
        playNext:function(entry,close,error){play(entry,error,onExit,close);},
        complete:function(){
          if(data.id.charAt(0)!=='e')return;
          delete pendingCheckpoints[data.id];
          storeCheckpoints();
          if(shared&&view&&view.resume)view.resume[data.id]=null;
          pending[session]=data.id;storeReceipts();sendReceipts();
        }
      });
      refresh();
    });
  }
  function cards(kind,collection,providers) {
    return view&&Array.isArray(view[kind])?view[kind].filter(function(row){
      return row&&typeof row.name==='string'&&row.name.trim()&&row.name.length<=110&&
        typeof row.id==='string'&&identity.test(row.id);
    }).map(function(row){
      var provider=providers['provider-'+row.service]||providers['provider-stremio'];
      var card={name:row.name,source:provider[0],app:provider[1],collection:collection,
        color:'#214761',cacheId:row.id,catalogListed:provider!==providers['provider-stremio'],
        episode:row.episode?'S'+row.season+' · E'+row.episode:row.year?String(row.year):''};
      if(typeof row.art==='string' && /^https:\/\/media\.trakt\.tv\/(?:movies|shows)\/[0-9]+\/(?:medium|thumb)\/(?:poster|fanart)\.webp$/.test(row.art)){
        card.art=row.art;
      }
      if(kind==='watchlistShows'){
        card.slug=row.slug;
        card.description='Series premiere';
      }
      if(row.service==='netflix'&&typeof row.providerId==='string'&&/^[0-9]{7,9}$/.test(row.providerId)){
        card.params={contentTarget:'m=https://www.netflix.com/title/'+row.providerId+'&source_type=4'};
      }else if(row.service==='prime'&&typeof row.providerId==='string'&&
        /^amzn1\.dv\.gti\.[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/.test(row.providerId)){
        card.params={contentTarget:row.providerId};
      }
      return card;
    }):[];
  }
  function progress() {
    var started=Object.create(null);
    if(reachable&&view)Object.keys(view.items).forEach(function(id){
      if(!identity.test(id)||view.items[id].status!=='Ready')return;
      var checkpoint=pendingCheckpoints[id];
      var saved=checkpoint?checkpoint.point:view.resume&&id in view.resume?view.resume[id]:window.lettoResume.read(id);
      if(saved)started[id]=saved;
    });
    return started;
  }
  setInterval(refresh,15000);
  return {selectProfile:selectProfile,profile:function(){return profile;},scope:function(){return generation;},
    streaming:function(){return reachable&&view&&view.streaming;},configure:configure,refresh:refresh,info:info,pin:pin,prioritize:prioritize,health:health,play:play,cards:cards,
    cardId:cardId,progress:progress,hasMiniActions:hasMiniActions,titleActions:titleActions,miniCommand:miniCommand,
    home:home,mini:mini,miniAction:miniAction,search:search,feed:function(){return reachable&&view?view.feed:null;},
    youtubeTopics:youtubeTopics,saveYoutubeTopics:saveYoutubeTopics,
    hasYoutubeTopics:function(){return !!sharedTopics||localTopics.length>0;},
    youtubeForYou:function(topics,done){
      request('GET','youtube/for-you?topics='+encodeURIComponent(topics.join(',')),null,done);
    },
    subscriptions:function(){return view&&view.youtube?(reachable?view.youtube:{status:"unavailable",videos:[]}):null;},
    corner:function(){return reachable&&view&&view.corner===true?endpoint:'';},
    connection:function(){return endpoint?(reachable?'Mini connected':view?'Mini offline':'Connecting to Mini'):'';},
    enabled:function(){return !!endpoint;},observe:function(cb){listener=cb;}};
})();
