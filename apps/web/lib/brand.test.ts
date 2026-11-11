import { test } from "node:test";
import assert from "node:assert/strict";

import type { BrandPackage, EditSpec } from "./api";
import { BRAND_INTRO_ID, BRAND_OUTRO_ID, applyBrand, brandFromPackage, removeBrand } from "./brand";

const spec = (over: Partial<EditSpec> = {}): EditSpec =>
  ({
    graph_version: 1,
    title: "T",
    voice: { voice_id: "af_sarah", speed: 1 },
    aspect: "16:9",
    segments: [],
    inserts: [{ id: "mine", type: "title", title: "Mine", position: "start", duration_ms: 2000 }],
    ...over,
  }) as unknown as EditSpec;

const pkg = (settings: Record<string, unknown>): BrandPackage => ({ id: "p1", name: "Acme", settings });

test("applying copies the brand and turns on its background", () => {
  const out = applyBrand(spec(), pkg({ primary_color: "#112233", bg_color: "abcdef", logo_key: "packages/p1/logo.png" }));
  assert.equal(out.brand?.package_id, "p1");
  assert.equal(out.brand?.primary_color, "#112233");
  assert.equal(out.brand?.bg_color, "#abcdef");
  assert.equal(out.brand?.logo_key, "packages/p1/logo.png");
  assert.deepEqual(out.background, { enabled: true, style: "brand" });
});

test("bad colours fall back instead of reaching the renderer", () => {
  const b = brandFromPackage(pkg({ primary_color: "red; drop", text_color: 42 }));
  assert.equal(b.primary_color, "#1E8F8E");
  assert.equal(b.text_color, "#ffffff");
});

test("intro and outro: a video wins over text, and they wrap the user's own inserts", () => {
  const out = applyBrand(spec(), pkg({ intro: "Hello", intro_video_key: "packages/p1/i.mp4", outro: "Bye" }));
  const ids = (out.inserts ?? []).map((i) => i.id);
  assert.deepEqual(ids, [BRAND_INTRO_ID, "mine", BRAND_OUTRO_ID]);
  assert.equal(out.inserts?.[0].type, "video");
  assert.equal(out.inserts?.[2].title, "Bye");
});

test("applying again replaces the brand's intro and outro instead of doubling them", () => {
  const once = applyBrand(spec(), pkg({ intro: "A", outro: "B" }));
  const twice = applyBrand(once, pkg({ intro: "C" }));
  const ids = (twice.inserts ?? []).map((i) => i.id);
  assert.deepEqual(ids, [BRAND_INTRO_ID, "mine"]);
  assert.equal(twice.inserts?.[0].title, "C");
});

test("applying the same package again keeps the logo size and position set in the video", () => {
  const p = pkg({ logo_key: "packages/p1/logo.png", logo_position: "Top Right" });
  const tuned = applyBrand(spec(), p);
  tuned.brand = { ...tuned.brand, logo_size: 6, logo_position: "Bottom Left", logo_x: 0.4, logo_y: 0.9 };
  const again = applyBrand(tuned, p);
  assert.equal(again.brand?.logo_size, 6);
  assert.equal(again.brand?.logo_x, 0.4);
  assert.equal(again.brand?.logo_y, 0.9);
  assert.equal(again.brand?.logo_position, "Bottom Left");
  // a different package starts from its own settings
  const other = applyBrand(tuned, { ...p, id: "p2" });
  assert.equal(other.brand?.logo_size, undefined);
  assert.equal(other.brand?.logo_position, "Top Right");
});

test("the package voice is used when it has one", () => {
  assert.equal(applyBrand(spec(), pkg({ voice_id: "am_adam", voice_speed: 1.2 })).voice.voice_id, "am_adam");
  assert.equal(applyBrand(spec(), pkg({})).voice.voice_id, "af_sarah");
});

test("removing takes the brand, its background and its cards away, and keeps the rest", () => {
  const out = removeBrand(applyBrand(spec(), pkg({ intro: "A", voice_id: "am_adam" })));
  assert.equal(out.brand, undefined);
  assert.deepEqual((out.inserts ?? []).map((i) => i.id), ["mine"]);
  assert.equal(out.background?.enabled, false);
  assert.equal(out.voice.voice_id, "am_adam");
});

test("removing leaves a non-brand background alone", () => {
  const s = spec({ background: { enabled: true, style: "ocean" } });
  assert.deepEqual(removeBrand(s).background, { enabled: true, style: "ocean" });
});
