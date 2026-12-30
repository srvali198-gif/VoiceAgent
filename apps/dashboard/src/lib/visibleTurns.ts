// Callwise writes an agent turn once at synthesis and once after playback.
// Match only paired events within the same ten-index turn window.
export function visibleTurns<T extends {turn_index:number; speaker:string; message:string}>(rows: T[]): T[] {
  const sorted = [...rows].sort((a,b) => a.turn_index - b.turn_index);
  return sorted.filter((row, i) => {
    if (!/[\p{L}\p{N}]/u.test(row.message) && !row.message.trim().match(/^[*#]+$/)) return false;
    const prev = sorted[i - 1];
    return !(prev && row.speaker === "agent" && prev.speaker === "agent" &&
      prev.turn_index % 10 === 1 && row.turn_index === prev.turn_index + 1 &&
      row.message.trim() === prev.message.trim());
  });
}
