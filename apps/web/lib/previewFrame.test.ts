import { test } from "node:test";
import assert from "node:assert/strict";

import { previewFrame } from "./previewFrame";

const stage = { w: 1808, h: 968 };
const a = 1808 / 968;

test("no background: the video fills the stage", () => {
  const f = previewFrame(stage, a, { background: false, fixed16x9: false });
  assert.equal(f.outer, null);
  assert.deepEqual(f.video, { w: 1808, h: 968 });
});

test("background: the recording takes 88% of the frame, as the render does", () => {
  const f = previewFrame(stage, a, { background: true, fixed16x9: false });
  assert.deepEqual(f.outer, { w: 1808, h: 968 });
  assert.ok(Math.abs(f.video.w - 1808 * 0.88) <= 2);
  assert.ok(Math.abs(f.video.h - 968 * 0.88) <= 2);
});

test("margins are the same share of the frame at any editor size", () => {
  for (const w of [640, 960, 1280]) {
    const f = previewFrame({ w, h: w }, a, { background: true, fixed16x9: false });
    assert.ok(f.outer);
    assert.ok(Math.abs(f.video.w / f.outer.w - 0.88) < 0.01);
    assert.ok(Math.abs(f.video.h / f.outer.h - 0.88) < 0.01);
  }
});

test("16:9 shape on a 16:10 recording: matches the render's 1520x950 in 1920x1080", () => {
  const f = previewFrame({ w: 1920, h: 1080 }, 1.6, { background: true, fixed16x9: true });
  assert.deepEqual(f.outer, { w: 1920, h: 1080 });
  assert.ok(Math.abs(f.video.w - 1520) <= 2 && Math.abs(f.video.h - 950) <= 2);
});

test("16:9 shape without a background: the whole recording, full height", () => {
  const f = previewFrame({ w: 1920, h: 1080 }, 1.6, { background: false, fixed16x9: true });
  assert.deepEqual(f.outer, { w: 1920, h: 1080 });
  assert.deepEqual(f.video, { w: 1728, h: 1080 });
});

test("16:9 shape on a 16:9 recording needs no box", () => {
  const f = previewFrame({ w: 1920, h: 1080 }, 16 / 9, { background: false, fixed16x9: true });
  assert.equal(f.outer, null);
});

test("an unmeasured stage is empty", () => {
  assert.deepEqual(previewFrame({ w: 0, h: 0 }, a, { background: true, fixed16x9: false }), {
    outer: null,
    video: { w: 0, h: 0 },
  });
});
