import {redirect} from "next/navigation";
export default async function Page({searchParams}:{searchParams:Promise<{agent?:string}>}){
 const {agent}=await searchParams;redirect("/dashboard/agents"+(agent?"?agent="+encodeURIComponent(agent):""));
}