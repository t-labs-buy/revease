import { test } from "node:test";
import assert from "node:assert/strict";

import { cutWindows, transitionLevel } from "./transitions";

// same cases as apps/workers/tests/test_transitions.py
test("windows sit on the cuts and shrink for short clips", () => {
  assert.deepEqual(cutWindows([2000, 3000, 1000]), [[2000, 400], [5000, 400]]);
  assert.deepEqual(cutWindows([2000, 300, 2000]), [[2000, 150], [2300, 150]]);
  assert.deepEqual(cutWindows([5000]), []);
});

test("the level peaks on a cut and is zero away from it", () => {
  const w = cutWindows([2000, 2000]);
  assert.equal(transitionLevel(w, 2000), 1);
  assert.equal(transitionLevel(w, 1800), 0.5);
  assert.equal(transitionLevel(w, 1000), 0);
  assert.equal(transitionLevel(w, 2400), 0);
});
