import {visibleTurns} from "./src/lib/visibleTurns.ts";
import assert from "node:assert/strict";
const a = (turn_index, speaker="agent",message="Hello") => ({turn_index,speaker,message});
assert.deepEqual(visibleTurns([a(2),a(1),a(10,"caller","నేను"),a(11),a(12)]).map(x=>x.turn_index),[1,10,11]);
assert.equal(visibleTurns([a(1,"caller"),a(2,"caller"),a(11),a(12,"agent","Hi")]).length,4);
assert.equal(visibleTurns([a(10,"caller",'"'),a(11)]).length,1);
assert.equal(visibleTurns([a(1),a(11)]).length,2);
