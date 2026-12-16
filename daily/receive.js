'use strict';
// Dedicated SSH forced command. Accept only the feed, never paths or code.
const fs=require('fs'),crypto=require('crypto');
if(process.env.SSH_ORIGINAL_COMMAND!=='letto-feed')process.exit(2);
process.setgroups([]);
process.setgid(20);
process.setuid(501);
const root='/media/developer/apps/usr/palm/applications/com.gathin.tvhome/';
const version=JSON.parse(fs.readFileSync(root+'appinfo.json','utf8')).version;
if(!['1.2.4','1.2.5','1.2.6','1.2.7','1.2.8','1.2.9','1.2.10','1.2.11','1.2.12','1.2.13','1.2.14','1.2.15','1.2.16','1.2.17','1.2.18','1.2.19','1.2.20','1.2.21','1.2.22','1.2.23','1.2.24','1.4.0'].includes(version))process.exit(3);
let size=0,parts=[];
process.stdin.on('data',function(chunk){
  size+=chunk.length;
  if(size>2800000)process.exit(4);
  parts.push(chunk);
});
process.stdin.on('end',function(){
  const raw=Buffer.concat(parts),data=JSON.parse(raw.toString('utf8'));
  if(!/^20\d\d-\d\d-\d\d$/.test(data.date)||!Array.isArray(data.up)||(!data.up.length&&!['1.2.17','1.2.18','1.2.19','1.2.20','1.2.21','1.2.22','1.2.23','1.2.24','1.4.0'].includes(version))||data.up.length>12||
     !Array.isArray(data.picks)||!data.picks.length||data.picks.length>40)process.exit(5);
  for(const item of data.up.concat(data.picks)){
    if(typeof item.name!=='string'||!item.name.trim()||item.name.length>110)process.exit(6);
    if(item.jpeg && (typeof item.jpeg!=='string'||item.jpeg.length>150000||!/^\/9j\/[A-Za-z0-9+/]+=*$/.test(item.jpeg)))process.exit(7);
  }
  for(const item of data.up)if(item.episode!==undefined&&(!Number.isInteger(item.season)||item.season<0||!Number.isInteger(item.episode)||item.episode<1))process.exit(8);
  for(const item of data.picks)if(!Number.isInteger(item.fixed)&&!/^\d{7,9}$/.test(item.netflix))process.exit(9);
  const tmp=root+'.feed-'+crypto.randomBytes(12).toString('hex');
  fs.writeFileSync(tmp,raw,{flag:'wx',mode:420});
  fs.chmodSync(tmp,420);
  fs.renameSync(tmp,root+'daily.json');
  console.log(crypto.createHash('sha256').update(raw).digest('hex'));
});
