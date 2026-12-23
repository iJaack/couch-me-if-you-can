// Account-scoped outbox. Only the Mini speaks to Trakt.
window.lettoTrakt = (function(){
  'use strict';
  var state=null, request, changed, busy=false, loading=false, queue=[], last=0, serial=0;
  var storage='letto.trakt.v1';
  try{var disk=JSON.parse(localStorage.getItem(storage));if(Array.isArray(disk))queue=disk;}catch(ignore){}
  function store(){try{localStorage.setItem(storage,JSON.stringify(queue));}catch(ignore){}}
  function enabled(){return !!(state&&state.account);}
  function local(){return enabled()?queue.filter(function(q){return q.account===state.account;}):[];}
  function changes(){return enabled()?(state.changes||[]).concat(local()):[];}
  function poll(force){
    if(loading||!request||(!force&&Date.now()-last<12000))return;
    loading=true;
    request('GET','trakt',null,function(data){
      loading=false;last=Date.now();
      if(data&&Array.isArray(data.watchlist)&&Array.isArray(data.ratings)&&Array.isArray(data.history)){
        state=data;
        drain();
      }else if(state)state.available=false;
      if(changed)changed();
    });
  }
  function connect(send,update){request=send;changed=update;poll(false);}
  function reset(){state=null;last=0;busy=loading=false;}
  function selectProfile(suffix){
    reset();request=null;queue=[];storage='letto.trakt.v1'+suffix;
    try{var saved=JSON.parse(localStorage.getItem(storage));if(Array.isArray(saved))queue=saved;}catch(ignore){}
  }
  function drain(){
    var entry=local()[0];
    if(!entry||busy||!request)return;
    busy=true;
    request('POST','trakt',entry,function(reply){
      busy=false;
      if(!reply){if(state)state.available=false;return;}
      if(!reply.ok&&['play','conflict'].indexOf(reply.reason)<0){poll(false);return;}
      queue=queue.filter(function(q){return q.request!==entry.request;});store();
      if(enabled()&&state.account===entry.account&&reply.ok){
        state.changes=(state.changes||[]).concat([entry]);
        state.pending=(state.pending||0)+1;
      }
      if(local().length)drain();
      else [350,2200,6200].forEach(function(delay){setTimeout(function(){poll(true);},delay);});
    });
  }
  function send(op,key,extra){
    if(!enabled())return;
    var now=Date.now();
    var entry=Object.assign({key:key,op:op,account:state.account,at:now/1000,
      request:'tv-'+now.toString(36)+'-'+(++serial)+'-'+Math.random().toString(36).slice(2)},extra);
    queue.push(entry);store();drain();
  }
  function key(t){
    if(!t||!enabled())return '';
    var id=t.activityId||window.lettoCache.cardId(t)||t.traktId||'';
    return /^(?:[ms]-\d+|e-\d+-\d+-\d+)$/.test(id)?id:'';
  }
  function family(id){return id.indexOf('e-')===0?'s-'+id.split('-')[1]:id;}
  function saved(t){
    var id=family(key(t));
    if(!id)return false;
    var found=state.watchlist.some(function(c){return c.id===id;});
    changes().forEach(function(q){if(family(q.key)===id&&/^(un)?save$/.test(q.op))found=q.op==='save';});
    return found;
  }
  function toggle(t){var id=family(key(t));if(id)send(saved(t)?'unsave':'save',id);}
  function rating(id){
    if(!enabled())return;
    var found=state.ratings.find(function(c){return c.id===id;});
    var score=found&&found.rating;
    changes().forEach(function(q){if(q.key===id&&/^(un)?rate$/.test(q.op))score=q.rating;});
    return score;
  }
  function date(at){
    var d=new Date(at*1000);
    return d.toLocaleDateString('en-GB',{day:'numeric',month:'short',year:'numeric'})+' · '+
      ('0'+d.getHours()).slice(-2)+':'+('0'+d.getMinutes()).slice(-2);
  }
  function history(id){
    return enabled()?state.history.filter(function(c){
      return c.id===id&&!changes().some(function(q){return q.op==='remove'&&q.historyId===c.historyId;});
    }):[];
  }
  function point(id){return enabled()&&state.progress&&state.progress[id];}
  function status(){
    if(!enabled())return state?'Trakt disconnected':'';
    var count=local().length+(state.pending||0);
    return [state.available?'':'Trakt offline',count?count+' pending':''].filter(Boolean).join(' · ');
  }
  function retry(){
    if(!enabled()){poll(true);return;}
    request('POST','trakt',{op:'retry',account:state.account},function(){
      drain();poll(true);
      [800,2800,6400].forEach(function(delay){setTimeout(function(){poll(true);},delay);});
    });
  }
  function shelves(items,library){
    if(!enabled())return items;
    var byId={}, result=[], used={};
    items.forEach(function(t){
      var id=key(t);
      if(id){byId[id]=t;byId[family(id)]=byId[family(id)]||t;}
    });
    function card(c,section,detail){
      var episode=c.episode?'S'+c.season+' · E'+c.episode:'';
      var found=byId[c.id];
      var t=Object.assign({},found||{name:c.name,source:'Trakt',color:'#214761',art:c.poster}, {
        collection:section,activityId:c.id,up:false,score:c.score,historyId:c.historyId,watchedAt:c.watchedAt,
        episode:[episode,detail||c.year].filter(Boolean).join(' · '),description:c.synopsis||'',traktOnly:!found
      });
      if(c.id.indexOf('s-')===0&&found&&key(found).indexOf('e-')===0&&section==='Watchlist'){
        t.activityId=key(found);t.episode=found.episode;
      }
      if(section==='History')t.activityBadge=date(c.watchedAt).split(' · ')[0];
      if(section==='Ratings')t.activityBadge=detail;
      return t;
    }
    if(!library){
      items.forEach(function(t){if(key(t))used[family(key(t))]=true;});
      (state.recommendations||[]).forEach(function(c){
        if(!used[c.id]){used[c.id]=true;result.push(card(c,'Recommended by Trakt'));}
      });
      return items.concat(result);
    }
    state.watchlist.forEach(function(c){
      if(saved({activityId:c.id})&&!used[c.id]){used[c.id]=true;result.push(card(c,'Watchlist'));}
    });
    items.forEach(function(t){
      var id=family(key(t));
      if(id&&saved(t)&&!used[id]){used[id]=true;result.push(Object.assign({},t,{collection:'Watchlist',up:false}));}
    });
    state.history.forEach(function(c){
      if(!changes().some(function(q){return q.op==='remove'&&q.historyId===c.historyId;}))
        result.push(card(c,'History',date(c.watchedAt)));
    });
    state.ratings.forEach(function(c){
      if(rating(c.id))result.push(card(c,'Ratings',rating(c.id)+'/10'));
    });
    return result.concat(items.filter(function(t){return t.collection!=='Watchlist';}));
  }
  return {selectProfile:selectProfile,connect:connect,reset:reset,enabled:enabled,key:key,family:family,send:send,saved:saved,toggle:toggle,
    rating:rating,history:history,date:date,point:point,status:status,retry:retry,shelves:shelves,
    refresh:function(){poll(true);}};
}());
