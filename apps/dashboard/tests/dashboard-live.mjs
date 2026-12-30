import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import ts from "typescript";
const read = p=>readFileSync("src/"+p,"utf8");
function compile(code){
 const exports={};
 new Function("exports",ts.transpile(code,{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}))(exports);
 return exports;
}
test("exclude ended, stale and invalid sessions",()=>{
 const {isLiveCall}=compile(read("lib/liveCall.ts"));
 const now=Date.now(),call={status:"in_progress",started_at:new Date(now-5000).toISOString()};
 assert.ok(isLiveCall(call,now));
 assert.ok(!isLiveCall(call,now+3600000));
 assert.ok(!isLiveCall({...call,ended_at:call.started_at},now));
 assert.ok(!isLiveCall({...call,started_at:""},now));
});
test("publish sends one atomic save and confirms success only after it returns",async()=>{
 const source=read("app/dashboard/agents/page.tsx");
 const body=source.slice(source.indexOf("const handlePublish ="),source.indexOf("const handlePreviewVoice"));
 for(const saved of [false,true]){
  let notices=0, requests=0;
  const run=new Function("handleSaveConfig","showNotice",`const audition="",setAudition=()=>{},orgId="test",voiceId="pooja",voiceName=id=>id,selectedAgent={id:"test"},setIsPublishing=()=>{},setErrorMessage=e=>{if(e)throw Error(e)}; ${ts.transpile(body,{target:ts.ScriptTarget.ES2022})};return handlePublish()`);
  await run(async publish=>{assert.equal(publish,true);requests++;return saved},()=>notices++);
  assert.equal(requests,1);
  assert.equal(notices,Number(saved));
 }
});
test("preview requests the auditioned speaker without publishing or changing selection",async()=>{
 const source=read("app/dashboard/agents/page.tsx");
 const body=source.slice(source.indexOf("const handlePreviewVoice ="),source.indexOf("const toggleSupportedLang"));
 const run=new Function("agentsApi",`const voiceId="kavitha",orgId="org",sequence={current:0},audioRef={current:null},playing="",setPlaying=()=>{},setIsPreviewingVoice=()=>{},setErrorMessage=e=>{if(e)throw Error(e)},voices=[],primaryLanguage="te-IN",voiceSpeed=1,previewSampleText="sample";class Audio{async play(){}};${ts.transpile(body,{target:ts.ScriptTarget.ES2022})};return handlePreviewVoice("pooja")`);
 let requested;
 await run({previewVoice:async(org,body)=>{requested=body.voice_id;return {voice_id:requested,audio_base64:"sample"}}});
 assert.equal(requested,"pooja");
});
test("navigation routes exist and use no sample imports",()=>{
 const {DASHBOARD_SEARCH_INDEX:items}=compile(read("data/dashboardSearchIndex.ts"));
 assert.ok(items.length>=14);
 for(const item of items) assert.doesNotMatch(read("app"+item.href+"/page.tsx"),/data\/mock/);
});

test("missing call fields stay unknown, outbound customer is the receiver",()=>{
 const {mapCallResponseToIntelligence:map}=compile(read("lib/utils/callMapping.ts"));
 const row=map({id:"test",status:"completed",direction:"outbound",caller_number:"from",receiver_number:"to",created_at:new Date().toISOString()});
 assert.equal(row.contactPhone,"to");
 assert.equal(row.language,"Unknown");
 assert.equal(row.sentimentScore,undefined);
 assert.equal(row.conversationOutcome,"No useful outcome identified");
});

test("bulk transcript export handles content, missing turns and upstream errors",async()=>{
 const body=read("components/dashboard/call-history/BulkExportModal.tsx").split("const handleExecuteExport =")[1].split("  return (")[0];
 const js=ts.transpile("const handleExecuteExport ="+body,{target:ts.ScriptTarget.ES2022});
 const run=new Function("callsApi","downloadBulkTranscriptsPdf","setFailure",'const selectedCalls=[{id:"c",transcript:[],transcriptStatus:"available"}],exportMode="transcripts_pdf",org="test",scopeTitle="Selected",setIsProcessing=()=>{},setSuccessFeedback=()=>{};'+js+';return handleExecuteExport()');
 for(const kind of ["normal","empty","error"]){
  let result,err;
  await run({getCallDetails:async (org,id)=>{
   assert.equal(org,"test");assert.equal(id,"c");if(kind==="error")throw Error();
   return {transcripts:kind==="normal"?[{speaker:"agent",message:"hello",audio_timestamp_offset_ms:65000}]:[]}
  }},r=>result=r,e=>err=e);
  if(kind==="normal"){assert.equal(result[0].transcript[0].time,"01:05");assert.equal(result[0].transcript[0].text,"hello");}
  else {assert.equal(result,undefined);assert.ok(err)}
 }
});

test("previewing Simran cannot silently republish Kavitha",async()=>{
 const src=read("app/dashboard/agents/page.tsx");
 const body=src.slice(src.indexOf("const handlePublish ="),src.indexOf("const handlePreviewVoice"));
 const run=new Function("window","handleSaveConfig",`const orgId="test",audition="simran",voiceId="kavitha",voiceName=id=>id,selectedAgent={name:"Sana"}; ${ts.transpile(body,{target:ts.ScriptTarget.ES2022})};return handlePublish()`);
 let prompted=false;
 await run({confirm:msg=>{assert.match(msg,/simran.*kavitha.*Sana/);prompted=true;return false}},()=>assert.fail());
 assert.ok(prompted);
});

test("selecting the voice directly sets the publish target without a Use voice step",()=>{
 const src=read("app/dashboard/agents/page.tsx");
 assert.ok(!src.includes("Use {voiceName(audition)}"));
 const action=src.split("choose={v=>{")[1].split("}} preview=")[0];
 let selected;
 new Function("setVoiceId", "const v={id:'pooja',provider:'sarvam'},sequence={current:1},audioRef={},setPlaying=()=>{},setIsPreviewingVoice=()=>{},setAudition=()=>{},setTtsProvider=()=>{},setNoticeMessage=()=>{};"+action)(id=>selected=id);
 assert.equal(selected,"pooja");
});

test("review uses caller words, respects refusal and handles missing evidence",()=>{
 const {reviewCall}=compile(read("lib/reviewCall.ts"));
 const agent={speaker:"agent",text:"I am interested in helping you"};
 const call=(...words)=>reviewCall([agent,...words.map(text=>({speaker:"caller",text}))]);
 assert.equal(call().label,"No caller transcript");
 assert.equal(call("Okay").label,"Unclear");
 assert.equal(call("What is the fee?").label,"Information requested");
 assert.equal(call("Call me tomorrow").label,"Callback requested");
 assert.equal(call("I want to join").label,"Interested");
 assert.equal(call("Please call me","Do not call").label,"No follow-up");
 assert.equal(call("I am not interested").label,"Not interested");
});
