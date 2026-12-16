window.lettoSearch = function (cache, makeCard) {
  'use strict';
  var query='', results=[], selected='', status='', timer, generation=0, panel, loading=false;

  function mount(host, actions, back, launch) {
    var field=host.querySelector('.searchField');
    var grid=host.querySelector('.searchPosters');
    var feedback=host.querySelector('.searchStatus');
    var clear=host.querySelector('.searchClear');
    var tabs=Array.prototype.slice.call(host.querySelectorAll('.dock button'));
    tabs.forEach(function(tab,i){
      tab.onclick=function(){clearTimeout(timer);generation++;panel=null;loading=false;actions[i]();};
    });
    panel=grid;
    field.value=query;
    function current(){return panel===grid&&document.body.contains(grid);}

    function focus(button) {
      button.focus();
      if(button.parentNode===grid)button.scrollIntoView({block:'nearest'});
    }

    function paint() {
      if(!current())return;
      var focused=grid.contains(document.activeElement);
      var scroll=grid.scrollTop, restore=null;
      grid.textContent='';
      results.forEach(function(t){
        var button=document.createElement('button');
        button.type='button';
        var art=document.createElement('div');
        art.className='searchPoster';
        if(t.poster){
          var img=document.createElement('img');
          img.alt='';img.src=t.poster;
          img.onerror=function(){if(img.parentNode===art)art.removeChild(img);};
          art.appendChild(img);
        }
        var title=document.createElement('strong');
        title.textContent=t.name;
        var year=document.createElement('span');
        year.textContent=[t.type,t.year].filter(Boolean).join(' · ');
        var meta=document.createElement('span');
        meta.textContent=t.cacheId?['Cached',t.episode].filter(Boolean).join(' · '):t.availability;
        button.appendChild(art);button.appendChild(title);button.appendChild(year);button.appendChild(meta);
        button.onfocus=function(){selected=t.key;};
        button.onmousemove=function(){if(document.activeElement!==button)focus(button);};
        button.onclick=function(){
          if(t.cacheId||t.app)cache.play(t,function(){
            if(t.app)launch(t);
            else feedback.textContent='Cached copy unavailable';
          });
        };
        if(selected===t.key)restore=button;
        grid.appendChild(button);
      });
      feedback.textContent=status;
      grid.scrollTop=scroll;
      if(focused)focus(restore||grid.firstElementChild||field);
    }

    function lookup(resumeAvailability) {
      var term=field.value.trim();
      if(!resumeAvailability&&term===query&&(results.length||loading))return;
      var stamp=++generation;
      if(!resumeAvailability){
        query=term;results=[];selected='';
        status=term.length<2?'Enter at least two characters':'Searching…';
      }
      loading=term.length>=2;
      paint();
      if(term.length<2)return;
      function receive(reply,availability){
        if(stamp!==generation||!current())return;
        loading=false;
        if(!reply||!Array.isArray(reply.titles)){
          if(availability)results.forEach(function(t){if(t.availability==='Checking availability…')t.availability='Availability unknown';});
          else status='Search unavailable. Try again.';
          paint();
          return;
        }
        results=reply.titles.slice(0,15).map(makeCard).filter(Boolean);
        status=results.length?'':'No matching movies or series';
        paint();
        if(!availability&&results.length)cache.search(term,true,function(done){receive(done,true);});
      }
      cache.search(term,resumeAvailability,function(reply){receive(reply,!!resumeAvailability);});
    }

    function leave(){
      clearTimeout(timer);generation++;panel=null;loading=false;back();
    }
    field.oninput=function(){clearTimeout(timer);timer=setTimeout(lookup,260);};
    clear.onclick=function(){
      clearTimeout(timer);
      field.value='';
      lookup();
      field.focus();
    };
    host.onkeydown=function(e){
      if(!current()||document.getElementById('lettoLocalPlayer'))return;
      var key=e.keyCode, active=document.activeElement, buttons=Array.prototype.slice.call(grid.children);
      var i=buttons.indexOf(active), tab=tabs.indexOf(active), target=null;
      if(key===27||key===461){
        if(active===field&&buttons.length)focus(buttons[0]);
        else leave();
        e.preventDefault();e.stopPropagation();return;
      }
      if(active===field){
        if(key===13){
          clearTimeout(timer);lookup();
          if(grid.firstElementChild)focus(grid.firstElementChild);
          else field.blur();
        } else if(key===40)target=buttons[0];
        else if(key===38)target=tabs[2];
        else if(key===39&&!field.value)target=clear;
        else return;
      }else if(tab>=0){
        if(key===40)target=field;
        else if(key===37)target=tabs[tab-1];
        else if(key===39)target=tabs[tab+1];
        else if(key===13&&!e.repeat)active.click();
        else return;
      }else if(active===clear){
        if(key===37)target=field;
        else if(key===38)target=tabs[2];
        else if(key===40)target=buttons[0];
        else if(key===13&&!e.repeat)clear.click();
        else return;
      }else if(i>=0){
        if(key===38)target=i===0?field:buttons[i-1];
        else if(key===40)target=buttons[i+1];
        else if(key===39)target=clear;
        else if(key===13&&!e.repeat)active.click();
        else return;
      }else if(key===40||key===13){target=buttons[0]||field;}
      else return;
      if(target)focus(target);
      e.preventDefault();e.stopPropagation();
    };
    if(!status&&!results.length)status='Enter at least two characters';
    paint();
    var index=results.map(function(t){return t.key;}).indexOf(selected);
    focus(grid.children[index]||field);
    if(query&&!results.length)lookup();
    else if(query&&results.some(function(t){return t.availability==='Checking availability…';}))lookup(true);
  }
  return {mount:mount};
};
