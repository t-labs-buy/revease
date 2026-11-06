/**
 * Sizes the editor's preview exactly as the renderer lays out the final video.
 * Pure, so the numbers can be tested against the renderer's.
 *
 * With a backdrop on, the recording takes 88% of the frame's width and height
 * (BG_INSET in worker/pipeline/render.py). The preview used to pad by 2.6% / 1.3%
 * instead: the picture looked bigger than it comes out, and a logo placed in its
 * corner hung over the picture's edge in the video, because logos are positioned
 * against the whole frame.
 */

export const BG_INSET = 0.88;
// how far from 16:9 a recording may be and still fill a 16:9 frame (as the renderer)
const SAME_SHAPE_SLACK = 0.005;

export interface Size {
  w: number;
  h: number;
}

export interface PreviewFrame {
  /** The whole output frame; null when it is simply the video box. */
  outer: Size | null;
  /** The box the video fills. */
  video: Size;
}

const fit = (box: Size, aspect: number): Size => {
  const w = Math.max(0, Math.min(box.w, box.h * aspect));
  return { w: Math.floor(w), h: Math.floor(w / aspect) };
};

export function previewFrame(
  stage: Size,
  videoAspect: number,
  opts: { background: boolean; fixed16x9: boolean },
): PreviewFrame {
  if (!stage.w || !stage.h) return { outer: null, video: { w: 0, h: 0 } };
  const boxed = opts.fixed16x9 && Math.abs(videoAspect / (16 / 9) - 1) > SAME_SHAPE_SLACK;
  if (!boxed && !opts.background) return { outer: null, video: fit(stage, videoAspect) };
  const outer = fit(stage, boxed ? 16 / 9 : videoAspect);
  const inset = opts.background ? BG_INSET : 1;
  return { outer, video: fit({ w: outer.w * inset, h: outer.h * inset }, videoAspect) };
}
