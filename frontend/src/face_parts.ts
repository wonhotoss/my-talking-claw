// The child's drawn face (scripts/face-sheet), when the device has one: the
// backend serves the set at /api/face if FACE_DIR is set (on the Pi
// ~/claw-data/face - local assets like the family's voice recordings, not in
// git). Without one, the face draws its built-in parametric parts.
// Pure apart from load_face_parts: no React, no DOM.

import type { face_mood } from "./face_shapes";
import type { viseme_kind } from "./speech_track";

export type face_part_box = {
  left: number;
  top: number;
  width: number;
  height: number;
};

// One drawn part; the image is stretched to exactly its box, in the face's
// 0..400 units.
export type face_part = {
  key: string;
  file: string;
  box: face_part_box;
};

export type face_parts = {
  parts: Record<string, face_part>;
};

export const face_parts_url = "/api/face/";

// Without these the face cannot blink or talk. The sheet marks the rest
// optional: base, eyes_half, brows.
const required_parts = [
  "eyes_open",
  "eyes_closed",
  "mouth_a",
  "mouth_ei",
  "mouth_ou",
  "mouth_m",
  "mouth_nx",
  "mouth_idle",
  "mouth_listening",
  "mouth_thinking",
];

// The sheet asks for five talking mouths, not eight: a child cannot tell the
// eight visemes apart, so each drawn mouth stands for the visemes that look alike
// (scripts/face-sheet/sheet/layout.py).
export const viseme_parts: Record<viseme_kind, string> = {
  a: "mouth_a",
  e: "mouth_ei",
  i: "mouth_ei",
  o: "mouth_ou",
  u: "mouth_ou",
  m: "mouth_m",
  n: "mouth_nx",
  x: "mouth_nx",
};

// There is no drawn mouth for talking-between-sounds or for a denied
// microphone; the resting smile stands in (the status label says "denied").
export const mood_parts: Record<face_mood, string> = {
  idle: "mouth_idle",
  listening: "mouth_listening",
  thinking: "mouth_thinking",
  talking: "mouth_idle",
  denied: "mouth_idle",
};

// Eye openness (1 open .. 0 shut, from the blink curve) at and above which each
// drawing shows. Without a half-shut drawing the eyes go straight from open
// to shut at the middle.
const eye_open_from = 0.66;
const eye_half_from = 0.2;

export function eye_part(parts: face_parts, openness: number): string {
  return openness >= eye_open_from
    ? "eyes_open"
    : "eyes_half" in parts.parts
      ? openness >= eye_half_from
        ? "eyes_half"
        : "eyes_closed"
      : openness >= (eye_open_from + eye_half_from) / 2
        ? "eyes_open"
        : "eyes_closed";
}

// Envelope-only fallback, for a track without visemes: the same three vowels
// the parametric face rotates through, below syllable rate, shut when quiet.
const flap_quiet_level = 0.15;

export function flap_part(level: number, time: number): string {
  const phase = (time * 0.9) % 1;

  return level < flap_quiet_level
    ? "mouth_nx"
    : phase < 0.34
      ? "mouth_a"
      : phase < 0.67
        ? "mouth_ei"
        : "mouth_ou";
}

export function check_face_parts(parts: face_parts): face_parts {
  const missing = required_parts.filter((key) => !(key in parts.parts));

  if (missing.length > 0) {
    throw new Error(`drawn face set is missing ${missing.join(", ")} (scripts/face-sheet)`);
  }

  return parts;
}

const retry_ms = 1000;

// 404 is the answer "this device has no drawn face". Anything else that is
// not a success - the backend still starting behind the vite proxy, which the
// kiosk does not wait for - is retried, so the kiosk never settles on the
// built-in face just because it came up first.
export async function load_face_parts(): Promise<face_parts | null> {
  for (;;) {
    const response = await fetch(`${face_parts_url}parts.json`).catch(() => null);

    if (response !== null && response.status === 404) {
      return null;
    }

    if (response !== null && response.ok) {
      return check_face_parts((await response.json()) as face_parts);
    }

    await new Promise((resolve) => window.setTimeout(resolve, retry_ms));
  }
}
