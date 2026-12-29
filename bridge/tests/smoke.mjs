import http from "node:http";
import fs from 'node:fs';
import assert from 'node:assert/strict';
import {randomBytes} from 'node:crypto';
import {LINUX_X64_PROFILE} from './napcat-plugin/native-profile.mjs';
import {plugin_init,plugin_cleanup} from './napcat-plugin/index.mjs';
const token=randomBytes(40).toString('hex'), pins={owner:"123456",bot:"98765"};
const sock=process.cwd()+'/control.sock';
fs.writeFileSync('accounts.json',JSON.stringify(pins));
process.env.KOISHI_RTC_QQ_BRIDGE_TOKEN=token;
process.env.KOISHI_RTC_QQ_MEDIA_ENABLED="1";
process.env.KOISHI_RTC_QQ_BRIDGE_PORT="16110";
process.env.KOISHI_RTC_QQ_AV_HOST_PORT="16111";
let listener, commands=[];
const host=http.createServer(async(req,res)=>{
 let data={ready:true,pluginFound:true,methods:['postMessage'],nativeProfile:LINUX_X64_PROFILE,bootId:'boot'};
 if(req.method==='POST'){
 let json='';for await (const chunk of req) json+=chunk;
 commands.push(JSON.parse(json).command);data={posted:true,id:commands.length};
 }
 res.end(JSON.stringify({code:0,data}));
});
await new Promise(r=>host.listen(16111,'127.0.0.1',r));
const service={isNull:()=>false,addKernelAVSDKListener: l=>{listener=l;return 1},removeKernelAVSDKListener(){},setActionFromAVSDK(){},allowAlbumNotify(){}};
const session={getAVSDKService:()=>service,getUixConvertService:()=>({getUin:async()=>({uinInfo:new Map([["caller","123456"]])})})};
const tick=()=>new Promise(r=>setTimeout(r,100));
async function req(path,body,cb=false,auth=true){
 return await new Promise((resolve,reject)=>{
 let request=http.request({...(cb?{host:"127.0.0.1",port:16110}:{socketPath:sock}),path:'/v1/'+path,method:body?"POST":"GET",headers:auth?{Authorization:"Bearer "+token}:{}},async res=>{
 let json='';for await(const chunk of res)json+=chunk; resolve([res.statusCode,JSON.parse(json).data]);
 });request.on('error',reject);request.end(body?JSON.stringify(body):undefined);
 });
}
try{
 await plugin_init({core:{selfInfo:{uin:pins.bot,uid:"self"},context:{session}}});
 await tick();await tick();await tick();
 assert.equal((await req('status',null,false,false))[0],401);
 assert.equal((await req('calls/dial',{}))[0],403);
 assert.equal((await req('groups/start',{}))[0],403);
 assert.equal((await req('calls/accept',{},true))[0],403);
 assert.equal((await req('avsdk/output',{}))[0],403);
 assert.equal((await req('calls/accept',{}))[0],403);
 assert.equal((await req('capabilities'))[1].capabilities['private.accept'].status,'supported');
 listener.onInviteActionToAVSDK({invite_type:1},2,"mock");
 await req('avsdk/output',{command:20006,value:[1,'caller','self',1,'123456',null,null,null,null,null,false,'dsp']},true);
 await tick();
 const call=(await req('calls/current'))[1];
 assert.equal(call.callerUin,pins.owner);
 assert.equal(call.media,"audio");
 const [status,receipt]=await req('calls/accept',{requestId:'one',callId:call.id});
 assert.equal(status,202);assert.equal(receipt.callId,call.id);
 assert.equal(commands.filter(x=>x===5).length,1);
 console.log('PASS simulated login, owner audio, HTTP/UDS separation, denied dial/start');
}finally{await plugin_cleanup();host.close()}
