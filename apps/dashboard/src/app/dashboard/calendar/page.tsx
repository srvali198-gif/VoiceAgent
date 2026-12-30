"use client";
import {useEffect,useState,useRef} from "react";
import {CalendarDays} from "lucide-react";
import {useAuth} from "@/context/AuthContext";
import {apiClient} from "@/lib/api/client";

export default function Appointments(){
 const {activeOrg}=useAuth();
 const org=activeOrg?.organization_id;
 const admin=["owner","admin"].includes(activeOrg?.role||"");
 const path="/organizations/"+org+"/calendar";
 const started=useRef(false);
 const [connected,setConnected]=useState(false);
 const [busy,setBusy]=useState(true);
 const [msg,setMsg]=useState("");
 const [slot,setSlot]=useState("");
 const [minutes,setMinutes]=useState(30);
 const [title,setTitle]=useState("");
 const [ticket,setTicket]=useState("");
 const opts={organizationId:org,timeoutMs:30000};
 const button="rounded-full bg-slate-900 text-white px-5 py-3 font-semibold disabled:opacity-40";
 function error(e:unknown){setMsg(e instanceof Error?e.message:"Calendar request failed.");setBusy(false)}
 useEffect(()=>{
   if(!org||!admin||started.current)return;
   started.current=true;
   async function load(){
     const params=new URLSearchParams(location.search);
     if(params.has("code")||params.has("error")){
       history.replaceState(history.state,"",location.pathname);
       const state=params.get("state");
       if(!state||sessionStorage.getItem("calendar:"+org)!==state)throw Error("Open the original workspace and reconnect.");
       sessionStorage.removeItem("calendar:"+org);
       if(!params.has("code"))throw Error("Permission was declined. No new calendar was connected.");
       await apiClient.post(path+"/callback",{code:params.get("code"),state},opts);
       setMsg("Google Calendar connected.");
     }
     const status=await apiClient.get<{connected:boolean;configured:boolean}>(path,opts);
     setConnected(status.connected);
     if(!status.configured)throw Error("Calendar credentials are missing on the server.");
     setBusy(false);
   }
   void load().catch(error);
 },[org,admin,path]);
 async function toggle(){
   if(connected&&!confirm("Disconnect the calendar from this workspace? Existing events will remain on Google."))return;
   setBusy(true);setMsg("");
   try{
    if(connected){
     await apiClient.post(path+"/disconnect",{},opts);setConnected(false);setTicket("");setBusy(false);
    }else{
     const r=await apiClient.post<{url:string;state:string}>(path+"/connect",{},opts);
     if(new URL(r.url).origin!=="https://accounts.google.com")throw Error("Invalid authorization destination.");
     sessionStorage.setItem("calendar:"+org,r.state);location.assign(r.url);
    }
   }catch(e){error(e)}
 }
 async function schedule(){
   setBusy(true);setMsg("");
   const data={start:slot+":00+05:30",minutes};
   try{
    if(!ticket){
     const r=await apiClient.post<{available:boolean}>(path+"/availability",data,opts);
     setTicket(r.available?crypto.randomUUID():"");
     setMsg(r.available?"Time available. Review the details and confirm.":"This time is busy. Choose another time.");
    }else{
     const r=await apiClient.post<{booked:boolean}>(path+"/book",{...data,title,request_id:ticket},opts);
     if(!r.booked)throw Error("Booking unconfirmed. Check Google Calendar.");
     setMsg("Booked for "+slot.replace("T"," ")+" IST.");setTicket("");setTitle("");setSlot("");
    }
    setBusy(false);
   }catch(e){error(e)}
 }
 return <section className="space-y-5 text-sm">
 <h1 className="font-bold text-2xl">Appointments</h1>
 <div className="rounded-2xl border border-black/10 bg-white p-6 space-y-4">
 <CalendarDays size={26}/><h2 className="text-lg font-bold">{activeOrg?.organization_name} · Google Calendar</h2>
 {!admin?<p>Ask a workspace administrator to manage scheduling.</p>:<>
 <p>{connected?"Connected to the approved account’s primary calendar.":"Connect a Google account for this workspace. Choose a different account for each workspace to keep schedules separate."}</p>
 <button className={button} disabled={busy} onClick={toggle}>{connected?"Disconnect":"Connect Google Calendar"}</button>
 {connected&&<fieldset disabled={busy} className="grid gap-4 max-w-xl border-t pt-5">
 <legend className="font-bold">New appointment · India time</legend>
 <label>Title<input className="block w-full border rounded-lg p-3" value={title} maxLength={120} onChange={e=>setTitle(e.target.value)}/></label>
 <label>Date and time<input type="datetime-local" className="block w-full border rounded-lg p-3" value={slot} onChange={e=>{setSlot(e.target.value);setTicket("");setMsg("")}}/></label>
 <label>Duration<select className="ml-3 border rounded-lg p-2" value={minutes} onChange={e=>{setMinutes(Number(e.target.value));setTicket("");setMsg("")}}>{[15,30,45,60].map(n=><option key={n} value={n}>{n} minutes</option>)}</select></label>
 <button className={button} disabled={!slot||!title.trim()||busy} onClick={schedule}>{ticket?"Confirm booking":"Check availability"}</button>
 <a className="underline" href="https://calendar.google.com/" target="_blank" rel="noreferrer">View events in Google Calendar</a>
 </fieldset>}
 <p role="status">{busy?"Checking calendar…":msg}</p></>}
 </div></section>
}
