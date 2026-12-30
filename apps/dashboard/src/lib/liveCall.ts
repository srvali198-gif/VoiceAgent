import type {CallResponse} from "@/types/backend";
// Prevent abandoned provider sessions from being shown as live indefinitely.
export function isLiveCall(c:CallResponse,now=Date.now()){
 const start=Date.parse(c.started_at||c.start_time||"");
 return c.status==="in_progress" && !c.ended_at && !c.end_time && now-start<3600000 && now>=start;
}
