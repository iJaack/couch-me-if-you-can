(function () {
  'use strict';
  var system=window.webOSSystem||window.PalmSystem;
  var corner=document.getElementById('corner');
  var picture=document.getElementById('picture');
  var status=document.getElementById('status');
  var key='letto.corner.base.v1';
  var base='', active=false, loaded=false, lastFrame=0;
  var timer, deadline, pending, shown;

  function privateBase(value) {
    return typeof value==='string' && /^http:\/\/(?:10\.[0-9.]+|192\.168\.[0-9.]+|172\.(?:1[6-9]|2[0-9]|3[01])\.[0-9.]+):19187\/[a-f0-9]{48}$/.test(value);
  }

  function passInput() {
    if(!system)return false;
    try {system.setWindowProperty('needFocus','false');} catch(ignore){}
    var region=[{x:0,y:0,width:0,height:0}];
    try {
      system.setInputRegion(region);
    }catch(ignore){
      // webOS 5 accepts a JSON string for the native input region.
      try {system.setInputRegion(JSON.stringify(region));} catch(unavailable){return false;}
    }
    return true;
  }

  function message(text) {
    if(shown){picture.removeChild(shown);shown=null;}
    status.textContent=text;
    status.hidden=false;
  }

  function poll() {
    if(!active||document.hidden||pending)return;
    var image=pending=new Image();
    image.alt='';
    function settle(ok) {
      if(pending!==image)return;
      clearTimeout(deadline);
      image.onload=image.onerror=null;
      pending=null;
      if(ok){
        if(shown)picture.replaceChild(image,shown);
        else picture.appendChild(image);
        shown=image;
        lastFrame=Date.now();
        status.hidden=true;
      }else{
        image.removeAttribute('src');
        if(Date.now()-lastFrame>6000)message('Live feed unavailable');
      }
      timer=setTimeout(poll,ok?250:1000);
    }
    image.onload=function(){settle(true);};
    image.onerror=function(){settle(false);};
    deadline=setTimeout(function(){settle(false);},2600);
    image.src=base+'/api/corner/frame?t='+Date.now();
  }

  function pause() {
    clearTimeout(timer);
    clearTimeout(deadline);
    if(pending){
      pending.onload=pending.onerror=null;
      pending.removeAttribute('src');
      pending=null;
    }
  }

  function close() {
    active=false;
    pause();
    corner.hidden=true;
    window.close();
  }

  function toggle() {
    if(active){close();return;}
    pause();
    var params={};
    try {params=JSON.parse(system.launchParams)||{};} catch(ignore){}
    if(privateBase(params.base)){
      base=params.base;
      try {localStorage.setItem(key,base);} catch(ignore){}
    }else{
      try {base=localStorage.getItem(key);} catch(ignore){}
    }
    var inputReady=passInput();
    setTimeout(function(){if(!corner.hidden)inputReady=passInput()||inputReady;},180);
    setTimeout(function(){if(!corner.hidden&&!passInput()&&!inputReady)close();},600);
    corner.hidden=false;
    if(!privateBase(base)){
      message('Open Canale 5 from the TV Hub first');
      timer=setTimeout(close,4500);
      return;
    }
    active=true;
    lastFrame=Date.now();
    message('Connecting');
    poll();
  }

  function start() {
    if(!loaded){loaded=true;toggle();}
  }
  document.addEventListener('webOSLaunch',start);
  document.addEventListener('webOSRelaunch',function(){loaded=true;toggle();});
  document.addEventListener('keydown',function(event){
    if(corner.hidden||(event.keyCode!==461&&event.keyCode!==27&&event.key!=='Escape'&&event.key!=='GoBack'))return;
    event.preventDefault();
    close();
  });
  document.addEventListener('visibilitychange',function(){
    if(!active)return;
    if(document.hidden)pause();
    else {passInput();lastFrame=Date.now();message('Connecting');poll();}
  });
  window.addEventListener('pagehide',pause);
  passInput();
  setTimeout(start,250);
}());
