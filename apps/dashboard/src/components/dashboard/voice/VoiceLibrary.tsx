"use client";
import {useEffect,useState} from "react";
import {Check,Crown,Loader2,Play,Search,Square,Star} from "lucide-react";
import type {VoiceItemResponse as Voice} from "@/lib/api/agentsApi";

const languageNames:Record<string,string>={te:"Telugu",en:"English",hi:"Hindi",ta:"Tamil",kn:"Kannada",ml:"Malayalam",mr:"Marathi",bn:"Bengali",gu:"Gujarati",pa:"Punjabi",od:"Odia",or:"Odia"};
const language=(code:string)=>languageNames[code?.split("-")[0]]||code||"Multilingual";
const style=(voice:Voice)=>(voice.tone||"General").replaceAll("_"," ");
export function VoiceLibrary({voices,selected,choose,preview,playing,loading,primary,premiumEnabled,busy,unavailable,scope,retry}:{
 voices:Voice[];selected:string;choose:(v:Voice)=>void;preview:(id:string)=>void;playing:string;loading:boolean;primary:string;
 premiumEnabled:boolean;busy:boolean;unavailable:boolean;scope:string;retry:()=>void;
}){
 const [q,search]=useState(""),[lang,setLang]=useState(""),[tone,setTone]=useState(""),[gender,setGender]=useState("");
 const [only,setOnly]=useState(false),[stars,setStars]=useState<string[]>([]);
 const key="cw:voice-stars:"+scope;
 useEffect(()=>{try{const saved=JSON.parse(localStorage.getItem(key)||"[]");if(Array.isArray(saved))setStars(saved)}catch{}},[key]);
 function star(id:string){
   const next=stars.includes(id)?stars.filter(x=>x!==id):[...stars,id];
   setStars(next);try{localStorage.setItem(key,JSON.stringify(next))}catch{}
 }
 const current=voices.find(v=>v.id===selected);
 const available=voices.filter(v=>(!only||stars.includes(v.id))&&(!lang||language(v.language)===lang)&&(!tone||style(v)===tone)&&(!gender||v.gender===gender)&&[v.name,style(v),language(v.language),v.accent,v.provider].join(" ").toLowerCase().includes(q.trim().toLowerCase()));
 const select=(name:string,value:string,onChange:(s:string)=>void,options:string[])=>
 <select aria-label={name} value={value} onChange={e=>onChange(e.target.value)} className="min-w-0 max-w-44 bg-white border border-stone-200 rounded-full px-3 py-2"><option value="">Any {name}</option>{[...new Set(options)].filter(Boolean).sort().map(s=><option key={s}>{s}</option>)}</select>;
 function panel(premium:boolean){
   const all=voices.filter(v=>(v.provider==="elevenlabs")===premium);
   const rows=available.filter(v=>all.includes(v)).sort((a,b)=>Number(stars.includes(b.id))-Number(stars.includes(a.id))||Number(language(b.language)===language(primary))-Number(language(a.language)===language(primary))||a.name.localeCompare(b.name));
   return <section className={"min-w-0 rounded-2xl border p-3 "+(premium?"bg-amber-50/60 border-amber-200":"bg-stone-50 border-stone-200")}>
    <div className="flex gap-2 items-center flex-wrap pb-1">{premium&&<Crown size={16} className="text-amber-600"/>}
    <h3 className="font-bold text-sm">{premium?"Premium":"Standard"} voices</h3><span className="text-slate-500">{rows.length}</span>
    <span className="ml-auto bg-white rounded-full px-2 py-1 border border-black/10">{premium?"ElevenLabs":"Sarvam"}</span></div>
    <p className="text-slate-600 mb-3">{premium?(premiumEnabled?"Uses ElevenLabs credits. Commercial calls require a licensed subscription.":"Preview available · Premium line required to publish"):"Multilingual · Bulbul v3"}</p>
    <div className="max-h-[345px] overflow-y-auto space-y-2 pr-1 p-0.5">
    {premium&&unavailable?<button onClick={retry} className="p-3 underline">Premium library unavailable · Retry</button>:!rows.length?<p className="p-4">No matching voices</p>:null}
    {rows.map(v=>{
     const active=v.id===selected,matched=language(v.language)===language(primary);
     const compatible=!premium||v.supported_languages?.includes(primary);
     const blocked=!compatible||(premium&&!premiumEnabled);
     const listening=playing===v.id;
     return <div key={v.id} className={"flex items-center gap-2 bg-white border rounded-[28px] p-2 "+(active?"border-slate-900 ring-1 ring-slate-900":"border-stone-200")}>
       <button type="button" disabled={busy} aria-label={(listening?"Stop ":"Preview ")+v.name} title={compatible?"Listen without assigning":"Sample in English · agent language unsupported"} onClick={()=>preview(v.id)}
        className={"rounded-full grid place-items-center border border-stone-200 size-9 shrink-0 "+(listening?"bg-slate-900 text-white":"bg-stone-50 hover:bg-orange-50")}>{listening?(loading?<Loader2 className="animate-spin" size={14}/>:<Square size={13}/>):<Play size={14}/>}</button>
       <button type="button" aria-pressed={active} disabled={busy||blocked} onClick={()=>choose(v)} className="text-left flex-1 min-w-0 py-1 cursor-pointer disabled:cursor-default">
        <span className="flex items-center gap-1 flex-wrap"><b className="break-words">{v.name.split(" - ")[0]}</b>
        <span className="text-[10px] text-slate-700 bg-slate-100 rounded-full px-1.5">{v.gender}</span>
        {!blocked&&<span className={"ml-auto rounded-full px-2 py-1 text-[11px] font-semibold "+(active?"bg-emerald-100 text-emerald-900":"bg-slate-100 text-slate-800")}>{active?"Selected":"Select"}</span>}
        {matched&&compatible&&<span className="text-[10px] text-emerald-800 bg-emerald-100 rounded-full px-1.5">Agent’s language</span>}</span>
        <span className="block text-[11px] text-slate-500">{language(v.language)} · {style(v)}{!compatible?" · "+language(primary)+" unavailable":""}</span>
       </button>
       <button aria-pressed={stars.includes(v.id)} aria-label={"Favorite "+v.name} type="button" onClick={()=>star(v.id)} className="p-1"><Star className={stars.includes(v.id)?"fill-amber-400 text-amber-500":"text-stone-400"} size={15}/></button>
       {active&&<Check size={18} className="bg-slate-900 text-white p-0.5 rounded-full shrink-0"/>}
     </div>
    })}</div></section>
 }
 return <section className="border border-black/10 bg-white rounded-2xl text-xs">
  <div className="flex justify-between flex-wrap gap-2 p-4"><b>Voice</b><span>Selected · <b>{current?.name||selected}</b> ({selected.startsWith("elevenlabs:")?"Premium":"Standard"})</span></div>
  <div className="flex gap-2 items-center flex-wrap p-3 border-y border-stone-100">
   <label className="flex flex-1 min-w-44 gap-2 items-center border border-stone-200 rounded-full px-3 py-2"><Search size={14}/><input aria-label="Search voices" placeholder="Search by name, style or language" className="min-w-0 w-full outline-none" value={q} onChange={e=>search(e.target.value)}/></label>
   {select("language",lang,setLang,voices.map(v=>language(v.language)))}{select("style",tone,setTone,voices.map(style))}{select("gender",gender,setGender,voices.map(v=>v.gender))}
   <button aria-pressed={only} onClick={()=>setOnly(!only)} className={only?"font-bold text-amber-700":""}>Favorites</button>
   <button className="text-slate-600" onClick={()=>{search("");setLang("");setTone("");setGender("");setOnly(false)}}>Clear filters</button>
  </div>
  <div className="grid xl:grid-cols-2 gap-4 p-3">{panel(true)}{panel(false)}</div>
  <p className="px-4 pb-4 text-slate-600">Play a sample without changing your agent. Select a voice, then publish for new calls. Unsupported premium languages use an English sample only.</p>
 </section>
}
