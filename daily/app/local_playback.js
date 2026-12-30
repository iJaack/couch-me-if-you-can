window.lettoResume = (function () {
  'use strict';
  function prefix(){return 'letto.resume.v1.'+(window.lettoCache&&window.lettoCache.profile()==='alexa'?'alexa.':'');}
  function read(id) {
    if(!id)return null;
    try {
      var saved=JSON.parse(localStorage.getItem(prefix()+id));
      if(saved&&Number.isFinite(saved.position)&&Number.isFinite(saved.duration)&&
          saved.position>0&&saved.position<saved.duration)return saved;
    }catch(ignore){}
    return null;
  }
  function clear(id) {
    try {localStorage.removeItem(prefix()+id);}catch(ignore){}
  }
  function save(id,position,duration,name) {
    try {localStorage.setItem(prefix()+id,JSON.stringify({position:position,duration:duration,name:name,updatedAt:Date.now()}));}
    catch(ignore){}
  }
  return {read:read,clear:clear,save:save};
})();

// The shelf stays mounted beneath the player so Back returns to the same card.
window.openLettoLocalPlayer = function (title, url, back, unavailable, subtitles, cacheId, episodeActions, live) {
  'use strict';
  var previousFocus = document.activeElement;
  var panel = document.createElement('section');
  panel.id = 'lettoLocalPlayer';
  panel.closeForProfile=close;
  panel.setAttribute('aria-label', live?'Live playback':'Local playback');
  panel.innerHTML =
    '<video playsinline></video><div class="playerShade"></div>' +
    '<div class="playerBrand"></div>' +
    '<div class="playerCaption" hidden></div>' +
    '<div class="playerControls"><h2></h2><div class="playerTimeline">' +
    '<span class="playerPosition">0:00</span><input type="range" min="0" max="0" step="1" value="0" aria-label="Playback position">' +
    '<span class="playerRemaining" role="timer" aria-label="Time remaining">–</span></div><div class="playerActions">' +
    '<button type="button" class="playerBackTen" aria-label="Back 10 seconds">' + window.lettoIcon('backTen') + '</button>' +
    '<button type="button" class="playerPlay" aria-label="Pause"><span class="pauseIcon">' + window.lettoIcon('pause') +
    '</span><span class="playIcon">' + window.lettoIcon('play') + '</span></button>' +
    '<button type="button" class="playerForwardTen" aria-label="Forward 10 seconds">' + window.lettoIcon('forwardTen') + '</button>' +
    '<span class="playerStatus" role="status"></span>' +
    '<button type="button" class="playerLanguages" aria-label="Audio &amp; Subtitles" aria-expanded="false">' +
    window.lettoIcon('captions') + '</button>' +
    '<button type="button" class="playerSwitchUhd" hidden>Switch to 4K</button>' +
    '<button type="button" class="playerNext" hidden>' + window.lettoIcon('next') + '</button>' +
    '<span class="playerNextLabel" hidden></span>' +
    '</div></div><button type="button" class="playerSkipIntro" hidden>Skip Intro</button>' +
    '<section class="playerAutoNext" aria-label="Next episode" hidden><p class="playerAutoNextKicker"></p>' +
    '<h3 class="playerAutoNextTitle"></h3><div class="playerAutoNextActions">' +
    '<button type="button" class="playerAutoNextPlay">Play now</button>' +
    '<button type="button" class="playerAutoNextCancel">Cancel</button></div></section>' +
    '<section class="playerMenu" aria-label="Audio and subtitles" hidden></section>';
  var episodeIdentity = /^(e-[1-9]\d*)-([1-9]\d*)-([1-9]\d*)$/.exec(cacheId||'');
  var heading = panel.querySelector('h2');
  heading.textContent = title;
  if (episodeIdentity) {
    var episodeLabel = document.createElement('span');
    episodeLabel.className = 'playerEpisode';
    episodeLabel.textContent = 'S' + episodeIdentity[2] + ' E' + episodeIdentity[3];
    if (episodeActions && episodeActions.episodeTitle) {
      episodeLabel.textContent += ' · ' + episodeActions.episodeTitle;
    }
    heading.appendChild(document.createTextNode(' '));
    heading.appendChild(episodeLabel);
  }
  panel.querySelector('.playerBrand').textContent = document.title;
  document.body.appendChild(panel);
  var video = panel.querySelector('video');
  var caption = panel.querySelector('.playerCaption');
  var menu = panel.querySelector('.playerMenu');
  var toggle = panel.querySelector('.playerPlay');
  var backTen = panel.querySelector('.playerBackTen');
  var forwardTen = panel.querySelector('.playerForwardTen');
  var languages = panel.querySelector('.playerLanguages');
  var switchUhd = panel.querySelector('.playerSwitchUhd');
  var next = panel.querySelector('.playerNext');
  var nextLabel = panel.querySelector('.playerNextLabel');
  var skipIntro = panel.querySelector('.playerSkipIntro');
  var autoNext = panel.querySelector('.playerAutoNext');
  var autoNextPlay = panel.querySelector('.playerAutoNextPlay');
  var autoNextCancel = panel.querySelector('.playerAutoNextCancel');
  var autoNextKicker = panel.querySelector('.playerAutoNextKicker');
  var autoNextTitle = panel.querySelector('.playerAutoNextTitle');
  var status = panel.querySelector('.playerStatus');
  var scrubber = panel.querySelector('input');
  var position = panel.querySelector('.playerPosition');
  var remainingTime = panel.querySelector('.playerRemaining');
  var tracks = [];
  var choice = null;
  var started = false, closed = false, fault = '', hideTimer;
  var completionSent=false, movieResumeCleared=false, seekedToEnd=false, nextEntry=null;
  var reporting=false, advanced=false, previousTime=0;
  var skipIntroDismissed=false, skipIntroRange=null;
  var autoNextTimer=null, autoNextRemaining=0, autoNextCancelled=false;
  var liveBar, liveList, liveTimer, liveLink, liveCurrent, liveNext, liveProgramme;
  if(live){
    var channel=live.channels[live.index];
    panel.classList.add('playerLive');
    panel.querySelector('.playerBrand').hidden=true;
    panel.querySelector('.playerTimeline').hidden=backTen.hidden=forwardTen.hidden=toggle.hidden=true;
    liveBar=document.createElement('div');
    liveBar.className='liveChannelBar';
    if(channel.logo){
      var logo=document.createElement('img');logo.src=channel.logo;logo.alt='';
      logo.onerror=function(){logo.remove();};
      liveBar.appendChild(logo);
    }
    var channelName=document.createElement('strong');channelName.textContent=title;
    liveBar.appendChild(channelName);
    var badge=document.createElement('span');badge.className='livePlayerBadge';badge.textContent='Live';
    liveBar.appendChild(badge);
    if(channel.quality){
      var quality=document.createElement('span');quality.textContent=channel.quality;
      liveBar.appendChild(quality);
    }
    var count=document.createElement('span');count.className='liveChannelCount';
    count.textContent=(live.index+1)+' / '+live.channels.length;
    liveBar.appendChild(count);
    heading.parentNode.insertBefore(liveBar,heading);
    liveProgramme=document.createElement('div');liveProgramme.className='liveProgramme';
    liveProgramme.innerHTML='<span></span><progress max="1" value="0" aria-label="Programme progress"></progress><span></span>';
    heading.parentNode.insertBefore(liveProgramme,heading.nextSibling);
    liveNext=document.createElement('span');liveNext.className='liveNext';
    status.parentNode.insertBefore(liveNext,status);
    liveLink=document.createElement('button');liveLink.type='button';liveLink.textContent='All channels';
    status.parentNode.appendChild(liveLink);
    liveList=document.createElement('aside');liveList.className='liveChannelList';
    liveList.setAttribute('aria-label','Channels');
    var listHeading=document.createElement('h3');listHeading.textContent='Channels';
    liveList.appendChild(listHeading);
    var group;
    live.channels.forEach(function(entry,index){
      if(entry.collection!==group){
        group=entry.collection;
        var label=document.createElement('h4');label.textContent=group;
        liveList.appendChild(label);
      }
      var button=document.createElement('button');button.type='button';
      if(entry.logo){
        var image=document.createElement('img');image.src=entry.logo;image.alt='';
        image.onerror=function(){image.remove();};button.appendChild(image);
      }
      var label=document.createElement('span');label.textContent=entry.name;
      var listing=window.lettoLiveGuide(entry.schedule,Date.now()/1000);
      if(listing.current){
        var current=document.createElement('small');current.textContent=listing.current[2];label.appendChild(current);
      }
      button.appendChild(label);
      if(index===live.index){
        liveCurrent=button;
        button.setAttribute('aria-current','true');
      }
      button.onclick=function(){tune(index);};
      liveList.appendChild(button);
    });
    panel.appendChild(liveList);
    liveLink.onclick=function(){showLiveList(liveList.hidden);};
    showLiveList(!!live.showList);
    liveTimer=setInterval(displayLive,30000);
  }

  function showLiveList(show){
    liveList.hidden=!show;
    panel.classList.toggle('liveListOpen',show);
    liveLink.setAttribute('aria-expanded',String(show));
    if(show)liveCurrent.focus();else liveLink.focus();
    showControls();
  }

  function tune(index){
    var channel=live.channels[index], showList=!liveList.hidden;
    if(index===live.index&&!fault){showLiveList(false);return;}
    close(true);
    window.openLettoLocalPlayer(channel.name,channel.stream,back,null,null,null,null,
      {channels:live.channels,index:index,showList:showList});
  }

  function displayLive(){
    var now=Date.now()/1000;
    var listing=window.lettoLiveGuide(live.channels[live.index].schedule,now);
    function clock(seconds){
      var date=new Date(seconds*1000);
      return ('0'+date.getHours()).slice(-2)+':'+('0'+date.getMinutes()).slice(-2);
    }
    channelName.hidden=!listing.current;
    heading.textContent=listing.current?listing.current[2]:title;
    liveProgramme.hidden=!listing.current;
    if(listing.current){
      liveProgramme.firstChild.textContent=clock(listing.current[0]);
      liveProgramme.lastChild.textContent=clock(listing.current[1]);
      liveProgramme.querySelector('progress').value=(now-listing.current[0])/(listing.current[1]-listing.current[0]);
    }
    liveNext.textContent=listing.next?'Next · '+clock(listing.next[0])+'  '+listing.next[2]:'';
    languages.hidden=!(video.audioTracks&&video.audioTracks.length||tracks.length);
  }

  function activity(op){
    if(!episodeActions||!episodeActions.activity||!started||completionSent||closed)return;
    if(op==='start'&&(!advanced||reporting))return;
    if(op==='pause'&&(!reporting||video.ended))return;
    reporting=op==='start';
    episodeActions.activity(op,video.currentTime,video.duration);
  }
  var resume = window.lettoResume;
  var resumeLoaded = false, resumeTarget = null, lastCheckpoint = 0;
  // The Mini may offer a 4K or HDR TV copy. If it errors or stalls for 12 seconds,
  // continue from the same position on the ordinary file.
  var compatibleUrl = episodeActions&&episodeActions.compatibleUrl||null;
  var fallbackTimer, fallbackPosition = null, attempt = 0;
  var nativeUhd=!!(episodeActions&&episodeActions.nativeUhd), uhdSwitching=false, uhdFailed=false;
  var uhdSeeked=false, uhdAdvanced=0, uhdReported=false, uhdReportAt=0;
  var movieIdentity = /^m-[1-9]\d*$/.test(cacheId||'');
  var watchedSeconds = episodeIdentity ? 20 : 180;
  var tracksKey = episodeIdentity ? episodeIdentity[1] : movieIdentity ? cacheId : '';
  var preferences = {}, restoredAudio = false;
  if(tracksKey){
    tracksKey='letto.tracks.v1.'+(window.lettoCache&&window.lettoCache.profile()==='alexa'?'alexa.':'')+tracksKey;
    try {preferences=JSON.parse(localStorage.getItem(tracksKey))||{};} catch(ignore){}
    if(typeof preferences!=='object'||Array.isArray(preferences))preferences={};
  }

  var synced=episodeActions&&episodeActions.trackPreference||{};
  var future=episodeActions&&episodeActions.future;
  var after=future&&future.after;
  var preferred=episodeIdentity&&after&&
    (Number(episodeIdentity[2])>after[0]||
     (Number(episodeIdentity[2])===after[0]&&Number(episodeIdentity[3])>after[1]))&&future.current();

  function remember(key,value) {
    var kind=key==='subtitle'?'subtitles':key;
    var code=key==='audio'?value.code:value;
    if(episodeActions&&episodeActions.saveTrackPreference &&
        /^[a-z]{3}$/.test(code)){
      synced[kind]=code;
      episodeActions.saveTrackPreference(kind,code);
    }
    preferences[key]=value;
    if(tracksKey){try {localStorage.setItem(tracksKey,JSON.stringify(preferences));} catch(ignore){}}
  }

  function loadPosition() {
    if (resumeLoaded || !isFinite(video.duration) || video.duration<=0) return;
    resumeLoaded = true;
    if (!cacheId) return;
    var saved = fallbackPosition || episodeActions&&episodeActions.resume;
    if (saved===undefined) saved=resume.read(cacheId);
    if (saved && Math.abs(saved.duration-video.duration)<=2 && saved.position<video.duration) {
      resumeTarget = saved.position;
      previousTime = saved.position;
      try {video.currentTime = saved.position;} catch(ignore){}
    } else {
      resume.clear(cacheId);
    }
  }

  function savePosition() {
    if (!cacheId) return;
    if (completionSent || video.ended) {
      resume.clear(cacheId);
      if (movieIdentity && video.ended) clearMovieResume();
      return;
    }
    if (!resumeLoaded || !isFinite(video.currentTime) || !isFinite(video.duration) || video.duration<=0) return;
    if (video.seeking) return;
    if (resumeTarget!==null) {
      if (Math.abs(video.currentTime-resumeTarget)>2) return;
      resumeTarget=null;
    }
    lastCheckpoint = Date.now();
    if (video.currentTime>=video.duration || video.currentTime<0.25) {
      resume.clear(cacheId);
    } else {
      resume.save(cacheId,video.currentTime,video.duration,title);
      if (started&&episodeActions) episodeActions.checkpoint({position:video.currentTime,duration:video.duration});
    }
  }

  function time(value) {
    var total = Math.floor(value)||0;
    var mins = Math.floor(total/60);
    var sec = ('0'+total%60).slice(-2);
    return mins<60 ? mins+':'+sec : Math.floor(mins/60)+':'+('0'+mins%60).slice(-2)+':'+sec;
  }

  function display() {
    var length = isFinite(video.duration) ? video.duration : 0;
    position.textContent = time(video.currentTime);
    var secondsLeft = Math.max(0, Math.ceil(length - video.currentTime));
    remainingTime.textContent = length > 0 ? (secondsLeft ? '−' : '') + time(secondsLeft) : '–';
    scrubber.max = length;
    scrubber.value = video.currentTime;
    scrubber.style.setProperty('--played',(length ? 100*video.currentTime/length : 0)+'%');
    var playLabel = video.paused && started ? 'Play' : 'Pause';
    toggle.setAttribute('aria-label',playLabel);
    toggle.title=playLabel;
    toggle.classList.toggle('isPaused',playLabel==='Play');
    status.textContent = fault || (video.ended ? 'Ended' : started ? '' : 'Opening');
    if(live)displayLive();
  }

  function showControls() {
    panel.classList.remove('playerPlaying');
    clearTimeout(hideTimer);
    if (started && !video.paused && menu.hidden && !fault && (!live||liveList.hidden)) {
      hideTimer = setTimeout(function () {
        panel.classList.add('playerPlaying');
        if(!skipIntro.hidden)skipIntro.focus();
      },3500);
    }
  }

  function updateNext() {
    nextEntry=episodeActions&&episodeActions.next();
    next.hidden=!nextEntry;
    next.disabled=!nextEntry||nextEntry.status!=='Ready';
    nextLabel.hidden=!nextEntry;
    if(nextEntry){
      var detail=nextEntry.episode+(next.disabled?' · '+nextEntry.status:'');
      next.setAttribute('aria-label','Next episode · '+detail);
      next.title='Next episode';
      nextLabel.textContent=detail;
    }
    if(!autoNext.hidden){
      if(next.disabled)cancelAutoNext(true);
      else paintAutoNext();
    }
    updateSkipIntro();
    if(video.ended && completionSent && !next.disabled && document.activeElement===document.body)next.focus();
  }

  function currentIntro() {
    var intro=episodeActions&&episodeActions.intro&&episodeActions.intro();
    if(isFinite(video.duration)&&video.duration>0&&intro&&intro.start>=0&&
       intro.end-intro.start>=5&&intro.end<video.duration-4)return intro;
    return null;
  }

  function updateSkipIntro() {
    var intro=currentIntro();
    if(!intro||video.currentTime<intro.start||video.currentTime>=intro.end)skipIntroDismissed=false;
    var show=!live&&!closed&&!fault&&started&&!video.ended&&menu.hidden&&autoNext.hidden&&
      !!intro&&!skipIntroDismissed&&video.currentTime>=intro.start&&video.currentTime<intro.end-0.5;
    var wasHidden=skipIntro.hidden;
    skipIntro.hidden=!show;
    skipIntroRange=show?intro:null;
    if(show&&wasHidden&&panel.classList.contains('playerPlaying'))skipIntro.focus();
    if(!show&&document.activeElement===skipIntro)toggle.focus();
  }

  function cancelAutoNext(refocus) {
    clearInterval(autoNextTimer);
    autoNextTimer=null;
    if(!autoNext.hidden){
      autoNext.hidden=true;
      if(refocus&&!closed)(next.disabled?toggle:next).focus();
    }
  }

  function launchNext() {
    if(next.disabled||!nextEntry)return;
    cancelAutoNext(false);
    episodeActions.playNext(nextEntry,function(){return close(true);},function(){
      if(!closed){fault='Next episode unavailable';display();showControls();}
    });
  }

  function paintAutoNext() {
    autoNextKicker.textContent='Next episode in '+autoNextRemaining+'s';
    autoNextTitle.textContent=nextEntry.episode+(nextEntry.episodeTitle?' · '+nextEntry.episodeTitle:'');
  }

  function startAutoNext() {
    if(live||!episodeIdentity||closed||fault||seekedToEnd||autoNextCancelled||
       !video.ended||!menu.hidden||next.disabled||!autoNext.hidden)return false;
    autoNextRemaining=5;
    paintAutoNext();
    autoNext.hidden=false;
    updateSkipIntro();
    autoNextPlay.focus();
    autoNextTimer=setInterval(function(){
      if(closed||autoNext.hidden||!video.ended||fault||next.disabled){
        cancelAutoNext(true);
        return;
      }
      autoNextRemaining--;
      if(autoNextRemaining<=0)launchNext();
      else paintAutoNext();
    },1000);
    return true;
  }

  var languageAliases = {
    en:'eng',it:'ita',es:'spa',ja:'jpn',ko:'kor',fr:'fre',de:'ger',pt:'por',zh:'chi',ru:'rus',
    hi:'hin',tr:'tur',sv:'swe',da:'dan',no:'nor',nb:'nor',nn:'nor',nl:'dut',pl:'pol',ar:'ara',
    th:'tha',id:'ind',cs:'cze',hu:'hun',el:'gre',he:'heb',vi:'vie',uk:'ukr',ro:'rum',fi:'fin',
    fra:'fre',deu:'ger',zho:'chi',nld:'dut',ces:'cze',ell:'gre',ron:'rum',nob:'nor',nno:'nor',
    fas:'per',msa:'may',slk:'slo',sqi:'alb',hye:'arm',eus:'baq',kat:'geo',isl:'ice',mkd:'mac',
    cym:'wel',mya:'bur',italian:'ita',italiano:'ita',english:'eng',inglese:'eng'
  };

  function languageCode(code) {
    var key=String(code||'').toLowerCase().trim().split(/[-_]/)[0];
    if(languageAliases && Object.prototype.hasOwnProperty.call(languageAliases,key))return languageAliases[key];
    return /^[a-z]{2,3}$/.test(key)&&!/^(und|mul|zxx|mis)$/.test(key)?key:'';
  }

  var nativeLanguage=languageCode(episodeActions&&episodeActions.originalLanguage);

  function selectAudio(audio,index) {
    audio[index].enabled=true;
    for(var i=0;i<audio.length;i++)if(i!==index)audio[i].enabled=false;
  }

  function restoreAudio() {
    var audio=video.audioTracks, code=preferred||synced.audio;
    if(code==='original')code=nativeLanguage;
    var saved=code?{code:languageCode(code)}:preferred||synced.audio?null:preferences.audio;
    if(closed||restoredAudio||!saved||!audio||!audio.length)return;
    var best=-1;
    for(var i=0;i<audio.length;i++){
      var track=audio[i], tag=languageCode(track.language);
      if(saved.code && tag===saved.code){
        if(best<0)best=i;
        if(saved.label && track.label===saved.label){best=i;break;}
      }else if(!saved.code && !tag && (saved.label ? track.label===saved.label :
          saved.item===cacheId && i===saved.index)){best=i;break;}
    }
    if(best>=0){selectAudio(audio,best);restoredAudio=true;}
  }

  function updateCaption() {
    var cues = choice && choice.track.activeCues;
    var lines = [];
    for (var i=0;cues && i<cues.length;i++) {
      var cue = cues[i];
      lines.push(cue.getCueAsHTML ? cue.getCueAsHTML().textContent : cue.text);
    }
    caption.textContent = lines.join('\n');
    caption.hidden = !menu.hidden || !caption.textContent;
  }

  function setSubtitle(next) {
    choice = next;
    tracks.forEach(function (entry) {
      entry.track.mode = entry===choice ? 'hidden' : 'disabled';
    });
    updateCaption();
  }

  if (subtitles && subtitles.length) video.crossOrigin = 'anonymous';
  (subtitles||[]).forEach(function (descriptor) {
    var code=languageCode(descriptor.code);
    if (!/^[a-z]{3}$/.test(code)) return;
    var labels={ita:'Italian',eng:'English',spa:'Spanish'};
    var label=labels[code]||code.toUpperCase();
    try{if(window.Intl&&Intl.DisplayNames)label=new Intl.DisplayNames(['en'],{type:'language'}).of(code);}
    catch(ignore){}

    var el = document.createElement('track');
    el.kind = 'subtitles';
    el.srclang = code==='ita' ? 'it' : code==='spa' ? 'es' : code==='eng' ? 'en' : code;
    el.label = label;
    el.src = descriptor.url;
    video.appendChild(el);
    var entry = {track:el.track,label:label,code:code,failed:false};
    tracks.push(entry);
    entry.track.addEventListener('cuechange',updateCaption);
    el.addEventListener('error',function () {
      entry.failed = true;
      if (choice===entry) { setSubtitle(null);restoreSubtitles(); }
    });
  });
  var changedSubtitles=false;
  function restoreSubtitles() {
    if(closed||live||changedSubtitles)return;
    var saved=synced.subtitles;
    if(saved===undefined&&Object.prototype.hasOwnProperty.call(preferences,'subtitle')){
      saved=preferences.subtitle||'off';
    }
    var wanted=preferred&&preferred!=='original'?preferred:saved;
    if(wanted===undefined){
      var audio=video.audioTracks, active='';
      for(var i=0;audio&&i<audio.length;i++)if(audio[i].enabled)active=languageCode(audio[i].language);
      if(!active&&audio&&audio.length===1)active=nativeLanguage;
      if(active&&active!=='eng'&&active!=='ita'){
        wanted=tracks.some(function(entry){return !entry.failed&&entry.code==='eng';})?'eng':'ita';
      }
    }
    var selected=tracks.filter(function(entry){return !entry.failed&&entry.code===wanted;})[0]||null;
    if(choice!==selected)setSubtitle(selected);
  }

  function discoverSubtitle(track) {
    if((track.kind!=='subtitles'&&track.kind!=='captions')||tracks.some(function(entry){
      return entry.track===track;
    }))return;
    if(!live)track.mode='disabled';
    tracks.push({track:track,label:track.label||track.language||'Subtitles',code:languageCode(track.language)});
    track.addEventListener('cuechange',updateCaption);
    restoreSubtitles();
    if(live)displayLive();
  }

  function section(label) {
    var heading = document.createElement('h3');
    heading.textContent = label;
    menu.appendChild(heading);
  }

  function option(label, selected, group, action) {
    var button = document.createElement('button');
    button.type = 'button';
    button.setAttribute('aria-pressed',String(selected));
    button.textContent = label;
    button.dataset.trackGroup=group;
    function confirm() {
      if(!button.isConnected)return;
      Array.prototype.forEach.call(menu.querySelectorAll('[data-track-group="'+group+'"]'),function(track){
        track.setAttribute('aria-pressed',String(track===button));
      });
    }
    button.onclick = function () {
      if (action(confirm)!==false) confirm();
      button.focus();
    };
    menu.appendChild(button);
    return button;
  }

  var savingFuture=false;

  function openMenu() {
    cancelAutoNext(false);
    menu.textContent = '';
    var audio = video.audioTracks, firstAudio, selectedAudio;
    if (audio && audio.length) {
      section('Audio');
      for (var i=0;i<audio.length;i++) {
        (function (index) {
          var track=audio[index], code=languageCode(track.language);
          var label=code==='ita'?'Italian':code==='eng'?'English':track.label||code.toUpperCase()||'Track '+(index+1);
          var button=option(label,track.enabled,'audio',function () {
            selectAudio(audio,index);
            restoredAudio=true;
            remember('audio',{code:code,label:track.label||'',item:cacheId,index:index});
            restoreSubtitles();
          });
          if(!firstAudio)firstAudio=button;
          if(track.enabled)selectedAudio=button;
        }(i));
      }
    }
    section('Subtitles');
    var selected = option('Off',!choice,'subtitles',function () {
      changedSubtitles=true;setSubtitle(null);remember('subtitle','off');
    });
    tracks.filter(function (entry) { return !entry.failed; }).forEach(function (entry) {
      var button = option(entry.label,choice===entry,'subtitles',function () {
        changedSubtitles=true;setSubtitle(entry);
        if(entry.code)remember('subtitle',entry.code);
      });
      if (choice===entry) selected = button;
    });
    if (!tracks.some(function (entry) { return !entry.failed; })) {
      var note = document.createElement('p');
      note.textContent = 'No subtitles available';
      menu.appendChild(note);
    }
    if(episodeActions&&episodeActions.recheckTrack){
      var activeAudio=audio&&Array.prototype.find.call(audio,function(track){return track.enabled;});
      var currentAudio=activeAudio&&languageCode(activeAudio.language);
      var reports=[['Audio','audio',currentAudio],['Subtitles','subtitles',choice&&choice.code]];
      reports.forEach(function(report){
        var code=report[2];
        if(!code||!(code==='ita'||code==='eng'||code===nativeLanguage))return;
        option('Recheck '+report[0].toLowerCase()+' timing',false,'report-'+report[1],function(){
          var message=menu.querySelector('[data-report-status]');
          if(!message){
            message=document.createElement('p');
            message.setAttribute('role','status');
            message.dataset.reportStatus='';
            menu.appendChild(message);
          }
          if(message.dataset.sending==='yes')return false;
          message.dataset.sending='yes';
          message.textContent='Sending to the Mini…';
          episodeActions.recheckTrack(report[1],code==='ita'||code==='eng'?code:'original',function(reply){
            message.dataset.sending='no';
            message.textContent=reply?reply.message:'Reply unavailable. Check On the Mini before trying again.';
          });
          return false;
        });
      });
    }
    if (future) {
      section('Future episodes');
      var status = document.createElement('p');
      status.setAttribute('role','status');
      var choices=[{code:'ita',label:'Italian'},{code:'eng',label:'English'},{code:'original',label:'Original'}];
      choices.forEach(function(entry){
        option(entry.label,future.current()===entry.code,'future',function(confirm){
          if (savingFuture) return false;
          savingFuture=true;
          status.textContent='Saving…';
          future.save(entry.code,function(ok){
            savingFuture=false;
            if(ok)confirm();
            status.textContent=ok?'':'Couldn’t save. Try again.';
            // The menu might have been reopened while the request was in flight.
            var rows=menu.querySelectorAll('[data-track-group="future"]');
            if(!status.isConnected && rows.length===choices.length){
              Array.prototype.forEach.call(rows,function(row,index){
                row.setAttribute('aria-pressed',String(future.current()===choices[index].code));
              });
              menu.querySelector('[data-future-status]').textContent=status.textContent;
            }
          });
          return false;
        });
      });
      status.dataset.futureStatus='';
      menu.appendChild(status);
    }
    menu.hidden = false;
    updateSkipIntro();
    languages.setAttribute('aria-expanded','true');
    updateCaption();
    showControls();
    (selectedAudio||firstAudio||selected).focus();
  }

  function closeMenu() {
    menu.hidden = true;
    updateSkipIntro();
    languages.setAttribute('aria-expanded','false');
    languages.focus();
    updateCaption();
    showControls();
  }

  function close(replaced) {
    if (closed) return false;
    savePosition();
    activity('pause');
    closed = true;
    cancelAutoNext(false);
    clearTimeout(hideTimer);
    clearTimeout(fallbackTimer);
    clearInterval(liveTimer);
    window.removeEventListener('keydown', onKey, true);
    window.removeEventListener('letto-cache-state',updateNext);
    window.removeEventListener('letto-cache-state',updateUhd);
    window.removeEventListener('pagehide',savePosition);
    document.removeEventListener('visibilitychange', onVisibility);
    if(audioTracks&&audioTracks.removeEventListener){
      audioTracks.removeEventListener('addtrack',restoreAudio);
      audioTracks.removeEventListener('change',restoreSubtitles);
    }
    video.pause();
    video.removeAttribute('src');
    video.load();
    panel.parentNode.removeChild(panel);
    if (previousFocus && document.body.contains(previousFocus)) previousFocus.focus();
    back(replaced,uhdFailed);
    return true;
  }

  function rememberFallbackPosition() {
    if (!compatibleUrl || !resumeLoaded || !(video.duration>0) || !isFinite(video.duration)) return;
    var at = resumeTarget===null ? video.currentTime : resumeTarget;
    if (at>0 && at<video.duration) fallbackPosition = {position:at,duration:video.duration};
  }

  function updateUhd() {
    switchUhd.hidden=!!(closed||nativeUhd||uhdFailed||compatibleUrl||!episodeActions||
                       !episodeActions.canSwitchUhd||!episodeActions.canSwitchUhd());
    switchUhd.disabled=uhdSwitching;
  }

  function changePicture(url, paused) {
    started = resumeLoaded = restoredAudio = false;
    resumeTarget = null;
    previousTime = 0;
    video.src = url;
    if(paused)video.load();else play();
  }

  switchUhd.onclick=function(){
    if(closed||uhdSwitching||switchUhd.hidden)return;
    uhdSwitching=true;
    updateUhd();
    episodeActions.switchUhd(function(url,ordinary){
      if(closed)return;
      uhdSwitching=false;
      if(!url){updateUhd();return;}
      var paused=video.paused;
      compatibleUrl=ordinary;
      rememberFallbackPosition();
      nativeUhd=true;
      changePicture(url,paused);
      updateUhd();
      toggle.focus();
    });
  };

  function armFallback() {
    clearTimeout(fallbackTimer);
    if (!closed && live) fallbackTimer = setTimeout(failed, 9000);
    if (!closed && compatibleUrl) fallbackTimer = setTimeout(failed, 12000);
  }

  function failed() {
    cancelAutoNext(true);
    if (closed) return;
    if (compatibleUrl) {
      clearTimeout(fallbackTimer);
      rememberFallbackPosition();
      var url = compatibleUrl;
      compatibleUrl = null;
      if(nativeUhd){
        nativeUhd=false;uhdFailed=true;
        episodeActions.reportUhd(false);
      }
      changePicture(url,false);
      updateUhd();
      return;
    }
    if (!started && unavailable) { close(); unavailable(); return; }
    clearTimeout(fallbackTimer);
    if(live)video.pause();
    fault = live?'Channel unavailable':'Playback unavailable';
    updateSkipIntro();
    display();
    showControls();
  }

  function play() {
    var current = ++attempt;
    armFallback();
    try {
      var result = video.play();
      if (result && result.catch) result.catch(function (error) {
        // A newer source or a pause aborts the old request. That is not a playback failure.
        if (current===attempt && !(error && error.name==='AbortError')) failed();
      });
    } catch (error) {
      failed();
    }
  }

  function togglePlay() {
    if (video.paused) { cancelAutoNext(false); fault=''; play(); } else video.pause();
    showControls();
  }

  function seek(target) {
    if (isFinite(video.duration) && video.duration>0) {
      cancelAutoNext(false);
      resumeTarget=null;
      seekedToEnd=target>=video.duration;
      advanced=false;previousTime=target;
      video.currentTime = Math.max(0,Math.min(video.duration,target));
      display();
    }
  }

  function recordWatched() {
    if ((!episodeIdentity && !movieIdentity) || !episodeActions || !advanced || seekedToEnd || completionSent) return;
    resume.clear(cacheId);
    if (episodeIdentity) {
      episodeActions.complete();
    } else {
      clearMovieResume();
      activity('finish');
    }
    completionSent=true;
  }

  function clearMovieResume() {
    if (!episodeActions || movieResumeCleared) return;
    movieResumeCleared=true;
    episodeActions.checkpoint(null);
  }

  function onVisibility() {
    if (document.hidden) close();
  }

  function onKey(e) {
    var key = e.keyCode;
    var media = e.key==='MediaPlay' || key===415 ? 'play' :
      e.key==='MediaPause' || key===19 ? 'pause' :
      e.key==='MediaPlayPause' || key===179 ? 'toggle' : '';
    var zap=live&&(key===33||key===34||e.key==='ChannelUp'||e.key==='ChannelDown');
    if (!zap && !media && [13,27,37,38,39,40,461].indexOf(key)<0) return;
    e.preventDefault();
    e.stopImmediatePropagation();
    var controlsHidden=panel.classList.contains('playerPlaying');
    showControls();
    if(!autoNext.hidden&&!media){
      if((key===27||key===461)&&!e.repeat)autoNextCancel.click();
      else if(key===37||key===39){
        (document.activeElement===autoNextPlay?autoNextCancel:autoNextPlay).focus();
      }else if(key===13&&!e.repeat){
        (document.activeElement===autoNextCancel?autoNextCancel:autoNextPlay).click();
      }else if((key===38||key===40)&&document.activeElement!==autoNextCancel)autoNextPlay.focus();
      return;
    }
    if(!skipIntro.hidden&&menu.hidden){
      if(key===13&&!e.repeat&&(controlsHidden||document.activeElement===skipIntro)){
        skipIntro.click();return;
      }
      if((key===27||key===461)&&!e.repeat&&controlsHidden){
        skipIntroDismissed=true;updateSkipIntro();panel.classList.add('playerPlaying');return;
      }
      if(!controlsHidden&&document.activeElement===skipIntro&&key===40){
        scrubber.focus();return;
      }
      if(!controlsHidden&&document.activeElement===scrubber&&key===38){
        skipIntro.focus();return;
      }
    }
    if(zap){
      if(e.repeat)return;
      var step=key===33||e.key==='ChannelUp'?-1:1;
      tune((live.index+step+live.channels.length)%live.channels.length);
    } else if (media) {
      if(live){
        if(!e.repeat&&fault&&media!=='pause')tune(live.index);
        return;
      }
      if (e.repeat) return;
      if (media==='toggle') togglePlay();
      if (media==='play' && video.paused) { cancelAutoNext(false); fault=''; play(); }
      if (media==='pause' && !video.paused) video.pause();
    } else if (key===27 || key===461) {
      if (!e.repeat) {
        if(!menu.hidden)closeMenu();
        else if(live&&!liveList.hidden)showLiveList(false);
        else close();
      }
    } else if (!menu.hidden) {
      var buttons = Array.prototype.slice.call(menu.querySelectorAll('button'));
      var current = buttons.indexOf(document.activeElement);
      if (key===13 && current>=0 && !e.repeat) buttons[current].click();
      if (key===38 || key===40) buttons[Math.max(0,Math.min(buttons.length-1,current+(key===38?-1:1)))].focus();
    } else if(live){
      if((key===38||key===40)&&!e.repeat){
        var shift=key===38?-1:1;
        tune((live.index+shift+live.channels.length)%live.channels.length);
      }else if(key===13&&!e.repeat){
        if(document.activeElement===languages)languages.click();
        else showLiveList(liveList.hidden);
      }else if(key===37||key===39){
        if(!liveList.hidden)showLiveList(false);
        if(key===37&&!languages.hidden)languages.focus();else liveLink.focus();
      }
    } else if (key===38 && !e.repeat) {
      scrubber.focus();
    } else if (key===40 && !e.repeat) {
      toggle.focus();
    } else if (key===13 && !e.repeat) {
      var selected=document.activeElement;
      if(selected===scrubber)toggle.focus();
      else if(selected===next||selected===languages||selected===backTen||selected===forwardTen||selected===switchUhd)selected.click();
      else togglePlay();
    } else if (key===37 || key===39) {
      var controls=[backTen,toggle,forwardTen,languages];
      if(!switchUhd.hidden&&!switchUhd.disabled)controls.push(switchUhd);
      if(!next.disabled&&!next.hidden)controls.push(next);
      var index=controls.indexOf(document.activeElement);
      if(document.activeElement===scrubber||index<0)seek(video.currentTime+(key===37?-10:10));
      else controls[Math.max(0,Math.min(controls.length-1,index+(key===37?-1:1)))].focus();
    }
  }

  var audioTracks=video.audioTracks;
  if(audioTracks&&audioTracks.addEventListener){
    audioTracks.addEventListener('addtrack',restoreAudio);
    audioTracks.addEventListener('change',restoreSubtitles);
  }
  if(video.textTracks&&video.textTracks.addEventListener){
    video.textTracks.addEventListener('addtrack',function(event){discoverSubtitle(event.track);});
    video.textTracks.addEventListener('removetrack',function(event){
      tracks=tracks.filter(function(entry){return entry.track!==event.track;});
      if(choice&&choice.track===event.track){setSubtitle(null);restoreSubtitles();}
    });
  }
  video.addEventListener('playing',function () {
    if(live)clearTimeout(fallbackTimer);
    cancelAutoNext(false);
    autoNextCancelled=false;
    if(video.currentTime<video.duration)seekedToEnd=false;
    started=true;restoreAudio();restoreSubtitles();display();updateSkipIntro();showControls();
  });
  video.addEventListener('timeupdate',function () {
    if(live)return;
    if (!closed && started) {
      if (compatibleUrl && !video.paused && video.currentTime!==previousTime) {
        rememberFallbackPosition();
        armFallback();
      }
      var remaining=video.duration-video.currentTime;
      if(!video.paused&&!video.seeking&&video.currentTime>previousTime&&video.currentTime-previousTime<3){
        advanced=true;activity('start');
        if(nativeUhd&&uhdSeeked&&!uhdReported&&episodeActions.reportUhd){
          uhdAdvanced+=video.currentTime-previousTime;
          if(uhdAdvanced>=2&&Date.now()-uhdReportAt>=5000){
            uhdReportAt=Date.now();
            episodeActions.reportUhd(true,function(result){uhdReported=!!(result&&result.ok);});
          }
        }
      }
      previousTime=video.currentTime;
      if (!video.paused && !video.seeking && video.currentTime>0 && remaining>0 && remaining<=watchedSeconds) recordWatched();
      if (!completionSent && Date.now()-lastCheckpoint>=5000) savePosition();
    }
    display();updateSkipIntro();
  });
  video.addEventListener('loadedmetadata',function () {
    Array.prototype.forEach.call(video.textTracks||[],discoverSubtitle);
    loadPosition();restoreAudio();restoreSubtitles();display();updateSkipIntro();
  });
  video.addEventListener('seeked',function () {
    if(closed)return;
    if(nativeUhd&&video.currentTime>.25&&(resumeTarget===null||Math.abs(video.currentTime-resumeTarget)<=2)){
      uhdSeeked=true;
      uhdAdvanced=0;
    }
    savePosition();
    updateSkipIntro();
  });
  video.addEventListener('pause',function () { clearTimeout(fallbackTimer); if (!closed) {savePosition();activity('pause');} display(); showControls(); });
  video.addEventListener('ended',function () {
    if(live){failed();return;}
    clearTimeout(fallbackTimer);
    if(closed)return;
    savePosition();display();showControls();
    if(video.ended)recordWatched();
    updateSkipIntro();
    if(!startAutoNext()&&autoNext.hidden&&!next.disabled)next.focus();
  });
  video.addEventListener('error',failed);
  if(live){
    // Re-arm only after actual playback. Initial waiting can fire repeatedly.
    video.addEventListener('waiting',function(){
      if(started&&!fault&&fallbackTimer===null)armFallback();
    });
    video.addEventListener('playing',function(){fallbackTimer=null;});

  }
  scrubber.oninput = function () { seek(Number(scrubber.value)); };
  toggle.onclick = togglePlay;
  backTen.onclick = function () { seek(video.currentTime-10); };
  forwardTen.onclick = function () { seek(video.currentTime+10); };
  languages.onclick = function () { if (menu.hidden) openMenu(); else closeMenu(); };
  skipIntro.onclick = function () {
    if(!skipIntroRange)return;
    var target=skipIntroRange.end;
    skipIntroDismissed=true;skipIntro.hidden=true;skipIntroRange=null;
    seek(target);showControls();toggle.focus();
  };
  autoNextPlay.onclick = next.onclick = launchNext;
  autoNextCancel.onclick = function () { autoNextCancelled=true;cancelAutoNext(true); };
  panel.addEventListener('mousemove',showControls);
  window.addEventListener('keydown',onKey,true);
  window.addEventListener('letto-cache-state',updateNext);
  window.addEventListener('letto-cache-state',updateUhd);
  window.addEventListener('pagehide',savePosition);
  document.addEventListener('visibilitychange',onVisibility);
  if(!live)toggle.focus();
  video.src = url;
  updateNext();
  updateUhd();
  display();
  play();
};
