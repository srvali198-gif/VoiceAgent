type Turn = {speaker:string;text:string};
export function reviewCall(turns: Turn[]) {
 const lines=turns.filter(t=>t.speaker==="caller").map(t=>t.text.trim()).filter(Boolean);
 const rules=[
  ["No follow-up",/do(?:n't| not) call|stop calling|remove my number|కాల్ చేయక|फोन मत/iu,"Respect the request. Do not call again."],
  ["Not interested",/not interested|no thanks|don't want|do not want|not looking|వద్దు|ఆసక్తి లేదు|दिलचस्पी नहीं|नहीं चाहिए/iu,"Respect the decline. Do not pursue a sale."],
  ["Callback requested",/call me (?:back|later|tomorrow|at|after)|please call me|కాల్ చేయండి|फिर कॉल करें/iu,"Confirm permission and a time before scheduling."],
  ["Interested",/\b(?:i want to|i would like to|i'd like to|i will|please help me) (?:join|enrol[l]?|register|buy|order|book)\b|\bi(?:'m| am) interested\b|చేరాలనుకుంటున్నా|జాయిన్ అవ్వాలి|मुझे दाखिला लेना है/iu,"Clarify the next step without assuming a booking."],
  ["Information requested",/\?|\b(?:what|which|where|how|when|why|details|information|fees?|price|syllabus|batch(?:es)?|address|delivery|refund|status|tell me|explain)\b|ఎంత|ఎక్కడ|వివరాలు|చెప్పండి|ఏంటి|कब|कितना|जानकारी/iu,"Check whether the question was answered. No follow-up consent inferred."]
 ] as const;
 for(const [label,pattern,next] of rules){
  const evidence=lines.slice().reverse().find(line=>pattern.test(line.replace(/[’]/g,"'")));
  if(evidence)return {label,evidence,next};
 }
 return {label:lines.length?"Unclear":"No caller transcript",evidence:"",next:"Review the recording before deciding on follow-up."};
}
