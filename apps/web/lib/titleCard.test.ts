import { test } from "node:test";
import assert from "node:assert/strict";

import { cardLayout, templateOf, wrap } from "./titleCard";

// the same cases as apps/workers/tests/test_titlecard.py: the two ports must agree

test("unknown or missing template means the plain card", () => {
  assert.equal(templateOf({}), null);
  assert.equal(templateOf({ template: "fancy" }), null);
  assert.equal(templateOf({ template: "split" }), "split");
});

test("wrap breaks long titles and cuts with an ellipsis", () => {
  assert.deepEqual(wrap("Short", 100, 1600, "bold", 3), ["Short"]);
  const lines = wrap("word ".repeat(60), 100, 800, "bold", 2);
  assert.equal(lines.length, 2);
  assert.ok(lines[1].endsWith("…"));
  assert.deepEqual(wrap("caps please", 50, 1600, "caps", 1), ["CAPS PLEASE"]);
});

test("split: panel, label and title placement match the render", () => {
  const card = cardLayout({ template: "split", title: "Running", label: "Part 2" }, [1920, 1080], null, true);
  assert.deepEqual(card.rects[0], { x: 0, y: 0, w: 730, h: 1080, color: "1E8F8E" });
  const label = card.texts.find((t) => t.text === "Part 2")!;
  const title = card.texts.find((t) => t.text === "Running")!;
  assert.ok(label.x < 730 && 730 < title.x);
  assert.equal(card.logo?.anchor, "right");
});

test("classic: centred brand-coloured text, plate behind the logo", () => {
  const card = cardLayout(
    { template: "classic", title: "Hello", subtitle: "World" },
    [1920, 1080],
    { primary_color: "#112233", accent_color: "#445566", text_color: "#ABCDEF" },
    true,
    4,
  );
  assert.deepEqual(card.bg, { c0: "112233", c1: "445566" });
  assert.ok(card.texts.every((t) => t.align === "center" && t.x === 960 && t.color === "ABCDEF"));
  assert.equal(card.rects[0].color, "FFFFFF");
});

test("bold: uppercase heading above a bottom subtitle", () => {
  const card = cardLayout({ template: "bold", title: "make it big", subtitle: "small" }, [1920, 1080], null, false);
  const heading = card.texts.find((t) => t.bold)!;
  const sub = card.texts.find((t) => !t.bold)!;
  assert.equal(heading.text, "MAKE IT BIG");
  assert.ok(sub.y > heading.y);
});

test("a picked background replaces the design's and text stays readable", () => {
  const pale = cardLayout({ template: "classic", title: "Hi", bg_color: "#FFF4D6" }, [1920, 1080], null, true, 4);
  assert.deepEqual(pale.bg, { color: "FFF4D6" });
  assert.equal(pale.texts[0].color, "16283C");
  assert.deepEqual(pale.rects, []);
  const dark = cardLayout({ template: "split", title: "Hi", subtitle: "s", bg_color: "101820" }, [1920, 1080], null, true, 4);
  assert.equal(dark.texts.find((t) => t.text === "Hi")!.color, "FFFFFF");
  assert.equal(dark.texts.find((t) => t.text === "s")!.color, "D5DEE5");
  assert.deepEqual(cardLayout({ template: "bold", bg_color: "red;x" }, [1920, 1080], null, false).bg, { color: "F7F8F6" });
  const split = cardLayout({ template: "split", title: "Hi", label: "Part 2", block_color: "#F5C211" }, [1920, 1080], null, false);
  assert.equal(split.rects[0].color, "F5C211");
  assert.equal(split.rects[1].color, "F5C211");
  assert.equal(split.texts.find((t) => t.text === "Part 2")!.color, "16283C");
});

test("a long title breaks into the same lines as the render", () => {
  // python: wrap("Creating a test suite for the A2A integration flow", 5.6*19.2, 0.84*1920, "bold", 3)
  const card = cardLayout({ template: "classic", title: "Creating a test suite for the A2A integration flow" }, [1920, 1080], null, false);
  assert.deepEqual(card.texts.map((t) => t.text), ["Creating a test suite", "for the A2A integration", "flow"]);
  assert.deepEqual(card.texts.map((t) => [t.x, t.y, t.size]), [[960, 346, 108], [960, 475, 108], [960, 605, 108]]);
});
