// Full-screen animated face. Rendered by app_shell via createElement(face_view)
// - a snake_case component cannot be a JSX tag, since <face_view /> compiles to
// a literal DOM element (and fails under strict TS).
//
// Rendering contract, and the whole reason this is fast enough for a Pi:
//   1. the rAF loop never calls a state setter; it only writes attributes on
//      a few cached nodes;
//   2. every JSX attribute on a JS-driven node is a module constant, so React
//      writes it once at mount and can never clobber the loop mid-syllable
//      (app_shell re-renders several times per turn via log_system);
//   3. an unchanged attribute is not written at all;
//   4. at rest the loop does not run at all. Day-12 measured on the RPi that
//      the cost is frames, not technique: anything that moves continuously
//      (CSS breathing, a 60 Hz rAF loop with nothing to draw) costs 40-54% /
//      ~7% of a core, while the same face moving only in events - a blink, a
//      glance, a slow drift - costs what a still face does (~10%). So while
//      idle the loop runs until everything has settled, then sleeps on a
//      timer until the next blink or glance (얼굴-설계.md "idle").
// This is the "performance-critical" exception to the declarative rule in
// AGENTS.md, in the same spirit as the lazy model caches in the Python services.

import { useEffect, useRef, useState } from "react";
import type { RefObject } from "react";
import { PanelsTopLeft } from "lucide-react";

import {
  exp_approach,
  mood_shapes,
  mouth_path,
  omega_open,
  spring_step,
  tau_corner,
  tau_round,
  tau_width,
  viseme_shapes,
} from "./face_shapes";
import type { face_mood, mouth_shape, spring_state } from "./face_shapes";
import { eye_part, face_parts_url, flap_part, mood_parts, viseme_parts } from "./face_parts";
import type { face_part, face_parts } from "./face_parts";
import {
  advance_span_cursor,
  caption_lines,
  sample_envelope,
  voiced_progress,
} from "./speech_track";
import type { playback_clock, speech_segment, speech_track } from "./speech_track";

export type face_view_props = {
  // The child's drawn face, or null for the built-in parametric one. Fixed for
  // the page's lifetime (main.tsx loads it before the first render).
  parts: face_parts | null;
  mood: face_mood;
  // What the system is doing right now, shown in the caption area while the
  // face is not speaking. Empty shows nothing (the kiosk at rest).
  status_label: string;
  read_playback: playback_clock;
  speech_track_ref: RefObject<speech_track | null>;
  // True while the queue still has something to say. Holds the last caption
  // through the src swap between utterances - the track is null for ~100ms
  // there, which would otherwise flash the status label between every pair of
  // sentences.
  speech_pending: boolean;
  on_tap: () => void;
  // null in the kiosk: there is nowhere to go back to, so no button is drawn.
  on_exit: (() => void) | null;
};

// Output buffering means the audible position lags audio.currentTime, so the
// face renders slightly in the past. One knob; raise the magnitude for
// Bluetooth output.
const sync_offset_seconds = -0.04;
// Quiet but voiced passages should still open the mouth.
const envelope_gain = 1.35;
// Blinks and expression eases do not need 60fps.
const idle_frame_interval_ms = 33;

const eye_ry_open = 27;
const eye_ry_closed = 2.5;
const blink_ms = 130;
// A slow, contented blink, now and then while idle.
const slow_blink_ms = 420;
const double_blink_gap_ms = 190;

// Gaze, in viewBox units. The eyes take the whole offset and the brows a
// fraction of it, which reads as a slight turn of the head rather than as
// eyeballs sliding inside a fixed face. Vertical 10 (2026-11-11, the user
// asked for more): up, the eye still clears the following brow by ~14 units;
// down, it stops just short of the cheeks.
const glance_reach_x = 11;
const glance_reach_y = 10;
const brow_gaze_follow = 0.4;
// A saccade: quick to move, then perfectly still until the next glance, so a
// resting gaze writes nothing.
const tau_gaze = 0.05;

// Drift: the whole face eases to a slightly different pose every so often,
// and every ten minutes to a different spot on the screen. This is the
// burn-in guard - no high-contrast stroke stays on the same pixels for long -
// and, at a few px and a degree, it also reads as the face shifting its
// weight. Percent of the face box (800x480 on the kiosk: 1% = 8 px across).
const drift_gap_min_ms = 20_000;
const drift_gap_spread_ms = 40_000;
const drift_reach_x = 1.2;
const drift_reach_y = 1.0;
const drift_reach_degrees = 1.2;
const drift_seconds = 1.6;
const relocate_gap_ms = 10 * 60_000;
// On the 800x480 kiosk the face box is ~450 px wide (viewBox 280 units at
// 1.6 px), leaving ~175 px on either side; vertically the thinking brow and
// the widest viseme sit ~15 px inside the stage.
const relocate_reach_x = 6;
const relocate_reach_y = 1.5;
const relocate_seconds = 4;

// Settled means no attribute moved this frame and the mouth spring is at rest.
const resting_velocity = 0.5;
const gaze_settled = 0.05;
// Timers fire a little early now and then; wake just after the event is due.
const wake_margin_ms = 5;

// The drawing is in a 400x400 space, but the parts only use the middle of it.
// The viewBox crops to what moves - the thinking brow (~91), the gaze reach,
// the drift - so the face is drawn as large as the stage allows (2026-11-11:
// ~1.33x on the kiosk). It starts at y 68 rather than 80 so the face sits a
// little lower: centred in the stage above the caption lane it read as pushed
// up (user, same day). The widest viseme's lower lip (~322) then reaches ~4
// units past the bottom, into the 8 px gap above the caption, never the text.
// Nothing that reaches past the box is clipped: .face_svg has overflow: visible.
const face_view_box = "60 68 280 250";
const rest_mouth_d = mouth_path(mood_shapes.idle);
const rest_brow_transform = "translate(0 0)";
const rest_gaze_transform = "translate(0 0)";
// Evaluated once: the effect below is rebuilt several times per turn, and the
// setting does not change under it. Reduced motion keeps lip-sync (it says the
// device is talking) and drops every ambient motion: blinks, glances, drift.
const reduced_motion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

type gaze_point = { x: number; y: number };

// Where the eyes settle when nobody is making them wander: up and aside while
// thinking, straight ahead otherwise - attentive while listening or talking.
function rest_gaze(mood: face_mood): gaze_point {
  return mood === "thinking" ? { x: 9, y: -10 } : { x: 0, y: 0 };
}

// Idle glances drift around and come back to centre about a third of the time,
// so the face keeps returning to look at the room.
function pick_glance(): gaze_point {
  return Math.random() < 0.35
    ? { x: 0, y: 0 }
    : {
        x: (Math.random() * 2 - 1) * glance_reach_x,
        y: (Math.random() * 2 - 1) * glance_reach_y,
      };
}

function next_glance_gap_ms(): number {
  return 1800 + Math.random() * 4200;
}

function next_blink_gap_ms(mood: face_mood): number {
  const base = 2200 + Math.random() * 3600;
  const scale = mood === "listening" ? 1.6 : mood === "thinking" ? 0.8 : 1.0;

  return base * scale;
}

function spread(reach: number): number {
  return (Math.random() * 2 - 1) * reach;
}

// Visemes carry the shape, the envelope carries the amplitude. Together they
// hide most of the coarseness of an eight-shape alphabet.
function speaking_shape(
  track: speech_track,
  time: number,
  level: number,
  cursor: { current: number },
): mouth_shape {
  if (track.visemes.length === 0) {
    return flap_shape(level, time);
  }

  cursor.current = advance_span_cursor(track.visemes, cursor.current, time);

  const base = viseme_shapes[track.visemes[cursor.current].viseme];

  return {
    half_width: base.half_width,
    open: base.open * (0.45 + 0.55 * level),
    round: base.round,
    corner: base.corner,
  };
}

// Envelope-only fallback, used when the server sent no timeline. A pure
// open/close piston looks like a nutcracker, so rotate through three vowels
// below syllable rate and let the smoothing crossfade them.
function flap_shape(level: number, time: number): mouth_shape {
  const phase = (time * 0.9) % 1;
  const base =
    phase < 0.34
      ? viseme_shapes.a
      : phase < 0.67
        ? viseme_shapes.e
        : viseme_shapes.o;

  return {
    half_width: base.half_width,
    open: base.open * level,
    round: base.round,
    corner: base.corner,
  };
}

// The drawn face's counterpart of speaking_shape: no in-betweens, the drawing
// of the current viseme's group - a swap, like a hand-drawn cartoon.
function speaking_part(
  track: speech_track,
  time: number,
  level: number,
  cursor: { current: number },
): string {
  if (track.visemes.length === 0) {
    return flap_part(level, time);
  }

  cursor.current = advance_span_cursor(track.visemes, cursor.current, time);

  return viseme_parts[track.visemes[cursor.current].viseme];
}

// Drawn parts that swap (eyes, mouths) are all mounted, hidden; the loop shows
// one per slot by its visibility attribute, so a swap never waits on decoding.
function part_image(found: face_part, hidden: boolean, class_name: string) {
  return (
    <image
      key={found.key}
      data-part={found.key}
      className={class_name}
      href={`${face_parts_url}${found.file}`}
      x={found.box.left}
      y={found.box.top}
      width={found.box.width}
      height={found.box.height}
      preserveAspectRatio="none"
      visibility={hidden ? "hidden" : "visible"}
    />
  );
}

function parts_with_prefix(parts: face_parts, prefix: string): face_part[] {
  return Object.values(parts.parts).filter((found) => found.key.startsWith(prefix));
}

// Show next in place of previous; true if anything changed.
function swap_part(nodes: Map<string, Element>, previous: string, next: string): boolean {
  if (previous === next) {
    return false;
  }

  const node = nodes.get(next);

  if (node === undefined) {
    throw new Error(`drawn part ${next} was not mounted`);
  }

  nodes.get(previous)?.setAttribute("visibility", "hidden");
  node.setAttribute("visibility", "visible");

  return true;
}

export function face_view(props: face_view_props) {
  const svg_ref = useRef<SVGSVGElement | null>(null);
  const mouth_ref = useRef<SVGPathElement | null>(null);
  const eye_left_ref = useRef<SVGEllipseElement | null>(null);
  const eye_right_ref = useRef<SVGEllipseElement | null>(null);
  const gaze_ref = useRef<SVGGElement | null>(null);
  const brow_motion_ref = useRef<SVGGElement | null>(null);

  const open_ref = useRef<spring_state>({ value: mood_shapes.idle.open, velocity: 0 });
  const width_ref = useRef(mood_shapes.idle.half_width);
  const round_ref = useRef(mood_shapes.idle.round);
  const corner_ref = useRef(mood_shapes.idle.corner);

  const fill_ref = useRef<HTMLSpanElement | null>(null);

  const cursor_ref = useRef(0);
  const segment_cursor_ref = useRef(0);
  // Absolute performance.now() timestamps, held in a ref so the blink schedule
  // survives the effect rebuild on every mood change - otherwise a busy turn
  // would keep restarting the timer and the face would never blink.
  const blink_ref = useRef({
    next_ms: 0,
    start_ms: -1,
    duration_ms: blink_ms,
    doubled: false,
  });
  // Current position and target in refs for the same reason. The glance
  // schedule is restarted on every rebuild instead: a mood change is a natural
  // moment to refocus.
  const gaze_state_ref = useRef({ x: 0, y: 0, target: rest_gaze("idle"), next_ms: 0 });
  const last_track_ref = useRef<speech_track | null>(null);
  // Derived from the track once, when the track changes - not every frame.
  const lines_ref = useRef<speech_segment[]>([]);
  const last_mouth_d_ref = useRef(rest_mouth_d);
  const last_eye_ry_ref = useRef(eye_ry_open.toFixed(1));
  const last_gaze_ref = useRef(rest_gaze_transform);
  const last_brow_ref = useRef(rest_brow_transform);
  const last_clip_ref = useRef("");
  // Which drawing each swapping slot shows. The open eyes are mounted visible
  // (reduced motion never blinks, so the loop may never pick an eye); the
  // mouth is shown by the first frame.
  const shown_mouth_part_ref = useRef("");
  const shown_eye_part_ref = useRef("eyes_open");

  // The spoken sentence changes a handful of times per utterance, which is a
  // discrete event, so it goes through React. The karaoke sweep inside it is
  // continuous and is written straight to the DOM like everything else.
  const [subtitle, set_subtitle] = useState("");
  const last_subtitle_ref = useRef("");

  // The loop is rebuilt when the mood changes (4-5 times a turn, free). The
  // interpolation state lives in refs, so it survives the teardown seamlessly.
  useEffect(() => {
    const mouth = mouth_ref.current;
    const eye_left = eye_left_ref.current;
    const eye_right = eye_right_ref.current;
    const gaze_node = gaze_ref.current;
    const brow_motion = brow_motion_ref.current;

    const parts = props.parts;
    const drawn = parts !== null;

    if (
      gaze_node === null ||
      brow_motion === null ||
      svg_ref.current === null ||
      (!drawn && (mouth === null || eye_left === null || eye_right === null))
    ) {
      throw new Error("face nodes were not mounted");
    }

    const part_nodes = new Map(
      Array.from(svg_ref.current.querySelectorAll("[data-part]")).map(
        (node) => [node.getAttribute("data-part") ?? "", node] as const,
      ),
    );

    // Anything but rest keeps the loop running: listening, thinking and
    // talking are short and interactive, and speech starts or ends only through
    // a mood or speech_pending change, which rebuilds this effect. So sleeping
    // is only ever needed - and only ever safe - at rest.
    const busy = props.mood !== "idle" || props.speech_pending;

    let frame = 0;
    let wake_timer = 0;
    let asleep = false;
    let last_ms = performance.now();

    if (blink_ref.current.next_ms === 0) {
      blink_ref.current.next_ms = last_ms + next_blink_gap_ms(props.mood);
    }

    gaze_state_ref.current.target = rest_gaze(props.mood);
    gaze_state_ref.current.next_ms = last_ms + next_glance_gap_ms();

    const wake = () => {
      if (!asleep) {
        return;
      }

      asleep = false;
      last_ms = performance.now();
      frame = window.requestAnimationFrame(step);
    };

    // Reduced motion has no next event: it sleeps until the effect is rebuilt.
    const sleep = () => {
      asleep = true;

      if (reduced_motion) {
        return;
      }

      const due_ms = Math.min(blink_ref.current.next_ms, gaze_state_ref.current.next_ms);
      wake_timer = window.setTimeout(wake, Math.max(due_ms - performance.now(), 0) + wake_margin_ms);
    };

    // The built-in mouth: springs toward the viseme (or mood) shape and writes
    // the path. Returns whether it wrote.
    const step_mouth_path = (
      speaking: speech_track | null,
      lip_time: number,
      level: number,
      delta: number,
    ): boolean => {
      const target =
        speaking !== null
          ? speaking_shape(speaking, lip_time, level, cursor_ref)
          : mood_shapes[props.mood];

      spring_step(open_ref.current, target.open, omega_open, delta);
      width_ref.current = exp_approach(width_ref.current, target.half_width, tau_width, delta);
      round_ref.current = exp_approach(round_ref.current, target.round, tau_round, delta);
      corner_ref.current = exp_approach(corner_ref.current, target.corner, tau_corner, delta);

      const next_mouth_d = mouth_path({
        half_width: width_ref.current,
        open: Math.max(open_ref.current.value, 0),
        round: round_ref.current,
        corner: corner_ref.current,
      });

      // Coordinates are quantised to 0.1 units, so once the smoothing settles
      // the string stops changing and DOM writes drop to zero.
      if (next_mouth_d === last_mouth_d_ref.current) {
        return false;
      }

      // Mounted whenever there is no drawn face (checked above).
      mouth?.setAttribute("d", next_mouth_d);
      last_mouth_d_ref.current = next_mouth_d;

      return true;
    };

    const step = (now_ms: number) => {
      const track = props.speech_track_ref.current;
      const { playing, time: current_time } = props.read_playback();

      if (!playing && now_ms - last_ms < idle_frame_interval_ms) {
        frame = window.requestAnimationFrame(step);
        return;
      }

      const delta = Math.min((now_ms - last_ms) / 1000, 0.05);
      last_ms = now_ms;
      let wrote = false;

      if (track !== last_track_ref.current) {
        last_track_ref.current = track;
        lines_ref.current = track === null ? [] : caption_lines(track);
        cursor_ref.current = 0;
        segment_cursor_ref.current = 0;
      }

      const lip_time = Math.max(current_time + sync_offset_seconds, 0);
      const level =
        playing && track !== null
          ? Math.min(
              sample_envelope(track.envelope, track.envelope_hz, lip_time) *
                envelope_gain,
              1,
            )
          : 0;
      if (drawn) {
        const next_part =
          playing && track !== null
            ? speaking_part(track, lip_time, level, cursor_ref)
            : mood_parts[props.mood];

        wrote = swap_part(part_nodes, shown_mouth_part_ref.current, next_part) || wrote;
        shown_mouth_part_ref.current = next_part;
      } else {
        wrote = step_mouth_path(playing && track !== null ? track : null, lip_time, level, delta) || wrote;
      }

      const lines = lines_ref.current;
      const captioned = playing && track !== null && lines.length > 0;

      if (captioned) {
        segment_cursor_ref.current = advance_span_cursor(
          lines,
          segment_cursor_ref.current,
          current_time,
        );
      }

      const spoken = captioned ? lines[segment_cursor_ref.current] : null;

      if (spoken !== null && track !== null) {
        // Karaoke sweep: the fill layer is clipped from the right, so the
        // highlight grows left-to-right over the base text.
        const swept = voiced_progress(
          track.envelope,
          track.envelope_hz,
          spoken,
          current_time,
        );
        const next_clip = `inset(0 ${((1 - swept) * 100).toFixed(1)}% 0 0)`;

        if (next_clip !== last_clip_ref.current && fill_ref.current !== null) {
          fill_ref.current.style.clipPath = next_clip;
          last_clip_ref.current = next_clip;
        }
      }

      const next_subtitle =
        spoken === null
          ? props.speech_pending
            ? last_subtitle_ref.current
            : ""
          : spoken.text;

      if (next_subtitle !== last_subtitle_ref.current) {
        last_subtitle_ref.current = next_subtitle;
        last_clip_ref.current = "";
        set_subtitle(next_subtitle);
      }

      const blink = blink_ref.current;
      const gaze = gaze_state_ref.current;

      if (!reduced_motion) {
        if (blink.start_ms < 0 && now_ms >= blink.next_ms) {
          blink.start_ms = now_ms;
          // The second half of a double blink is always a quick one.
          blink.duration_ms =
            props.mood === "idle" && !blink.doubled && Math.random() < 0.2
              ? slow_blink_ms
              : blink_ms;
        }

        const blink_elapsed =
          blink.start_ms < 0 ? blink.duration_ms : now_ms - blink.start_ms;

        if (blink.start_ms >= 0 && blink_elapsed >= blink.duration_ms) {
          // A doubled blink never chains into a third, and a slow one is never
          // doubled - the pair would read as a twitch after a sigh.
          blink.doubled =
            !blink.doubled && blink.duration_ms === blink_ms && Math.random() < 0.15;
          blink.next_ms =
            now_ms +
            (blink.doubled ? double_blink_gap_ms : next_blink_gap_ms(props.mood));
          blink.start_ms = -1;
        }

        const openness =
          blink_elapsed >= blink.duration_ms
            ? 1
            : 1 - Math.sin(Math.PI * (blink_elapsed / blink.duration_ms));
        if (drawn) {
          const next_part = eye_part(parts, openness);

          wrote = swap_part(part_nodes, shown_eye_part_ref.current, next_part) || wrote;
          shown_eye_part_ref.current = next_part;
        } else {
          const eye_ry = (
            eye_ry_closed +
            (eye_ry_open - eye_ry_closed) * openness
          ).toFixed(1);

          if (eye_ry !== last_eye_ry_ref.current) {
            // Mounted whenever there is no drawn face (checked above).
            eye_left?.setAttribute("ry", eye_ry);
            eye_right?.setAttribute("ry", eye_ry);
            last_eye_ry_ref.current = eye_ry;
            wrote = true;
          }
        }

        if (props.mood === "idle" && now_ms >= gaze.next_ms) {
          gaze.target = pick_glance();
          gaze.next_ms = now_ms + next_glance_gap_ms();
        }

        gaze.x = exp_approach(gaze.x, gaze.target.x, tau_gaze, delta);
        gaze.y = exp_approach(gaze.y, gaze.target.y, tau_gaze, delta);

        const next_gaze = `translate(${gaze.x.toFixed(1)} ${gaze.y.toFixed(1)})`;

        if (next_gaze !== last_gaze_ref.current) {
          gaze_node.setAttribute("transform", next_gaze);
          last_gaze_ref.current = next_gaze;
          wrote = true;
        }

        const next_brow = `translate(${(gaze.x * brow_gaze_follow).toFixed(1)} ${(
          -5 * level +
          gaze.y * brow_gaze_follow
        ).toFixed(1)})`;

        if (next_brow !== last_brow_ref.current) {
          brow_motion.setAttribute("transform", next_brow);
          last_brow_ref.current = next_brow;
          wrote = true;
        }
      }

      const settled =
        !busy &&
        !playing &&
        !wrote &&
        blink.start_ms < 0 &&
        Math.abs(open_ref.current.velocity) < resting_velocity &&
        (reduced_motion ||
          (Math.abs(gaze.x - gaze.target.x) < gaze_settled &&
            Math.abs(gaze.y - gaze.target.y) < gaze_settled));

      if (settled) {
        sleep();
        return;
      }

      frame = window.requestAnimationFrame(step);
    };

    frame = window.requestAnimationFrame(step);

    return () => {
      window.cancelAnimationFrame(frame);
      window.clearTimeout(wake_timer);
    };
    // speech_pending is read inside the loop, so it has to be a dependency: the
    // rAF closure is long-lived and a non-dependency prop would stay frozen at
    // mount, making the flicker look intermittent rather than fixed. Rebuilding
    // is free - it already happens on every mood change, and all interpolation
    // state lives in refs.
  }, [props.parts, props.mood, props.speech_pending, props.read_playback, props.speech_track_ref]);

  // Drift lives outside the loop: a CSS transition on the <svg> element, so
  // the compositor draws the in-between frames and JS wakes once per move.
  // Independent of mood - a slow shift reads fine while talking too.
  useEffect(() => {
    const svg = svg_ref.current;

    if (svg === null) {
      throw new Error("face svg was not mounted");
    }

    if (reduced_motion) {
      return;
    }

    let home = { x: 0, y: 0 };
    let next_relocate_ms = performance.now() + relocate_gap_ms;
    let timer = 0;

    const move = () => {
      const now_ms = performance.now();
      const relocating = now_ms >= next_relocate_ms;

      if (relocating) {
        home = { x: spread(relocate_reach_x), y: spread(relocate_reach_y) };
        next_relocate_ms = now_ms + relocate_gap_ms;
      }

      svg.style.transitionDuration = `${relocating ? relocate_seconds : drift_seconds}s`;
      svg.style.transform =
        `translate(${(home.x + spread(drift_reach_x)).toFixed(2)}%, ` +
        `${(home.y + spread(drift_reach_y)).toFixed(2)}%) ` +
        `rotate(${spread(drift_reach_degrees).toFixed(2)}deg)`;
      timer = window.setTimeout(move, drift_gap_min_ms + Math.random() * drift_gap_spread_ms);
    };

    timer = window.setTimeout(move, drift_gap_min_ms + Math.random() * drift_gap_spread_ms);

    return () => window.clearTimeout(timer);
  }, []);

  return (
    <div className="face_stage_wrap">
      <button
        className="face_stage"
        type="button"
        onClick={props.on_tap}
        aria-label="말하기"
      >
        <svg
          ref={svg_ref}
          className={`face_svg face_${props.mood}`}
          viewBox={face_view_box}
          preserveAspectRatio="xMidYMid meet"
          aria-hidden="true"
        >
          <circle className="face_ring" cx={200} cy={205} r={122} />
          {/* A drawn face brings its own cheeks (and anything else that never
              moves) in its base. */}
          {props.parts === null ? (
            <>
              <circle className="face_cheek" cx={104} cy={232} r={22} />
              <circle className="face_cheek" cx={296} cy={232} r={22} />
            </>
          ) : (
            "base" in props.parts.parts && part_image(props.parts.parts.base, false, "face_base")
          )}
          {/* Two nested groups: CSS owns the outer transform (mood), JS owns
              the inner one. A CSS transform on a node silently defeats the SVG
              transform attribute, so they must never be the same element.
              A drawn face without brows has none: the child chose not to. */}
          <g className="face_brows">
            <g ref={brow_motion_ref} transform={rest_brow_transform}>
              {props.parts === null ? (
                <>
                  <path className="face_ink face_brow_left" d="M 112 116 L 164 110" />
                  <path className="face_ink face_brow_right" d="M 236 110 L 288 116" />
                </>
              ) : (
                <>
                  {"brows_left" in props.parts.parts &&
                    part_image(props.parts.parts.brows_left, false, "face_brow_left")}
                  {"brows_right" in props.parts.parts &&
                    part_image(props.parts.parts.brows_right, false, "face_brow_right")}
                </>
              )}
            </g>
          </g>
          {/* ry is JS-owned for blinking, so "wide eyes" while listening comes
              from a CSS scale on this wrapper, never from ry. Gaze is the
              JS-owned inner group, split off for the same reason as the brows. */}
          <g className="face_eyes">
            <g ref={gaze_ref} transform={rest_gaze_transform}>
              {props.parts === null ? (
                <>
                  <ellipse
                    ref={eye_left_ref}
                    className="face_ink"
                    cx={138}
                    cy={168}
                    rx={23}
                    ry={eye_ry_open}
                  />
                  <ellipse
                    ref={eye_right_ref}
                    className="face_ink"
                    cx={262}
                    cy={168}
                    rx={23}
                    ry={eye_ry_open}
                  />
                </>
              ) : (
                parts_with_prefix(props.parts, "eyes_").map((found) =>
                  part_image(found, found.key !== "eyes_open", "face_eye_part"),
                )
              )}
            </g>
          </g>
          {props.parts === null ? (
            <path ref={mouth_ref} className="face_ink face_mouth" d={rest_mouth_d} />
          ) : (
            <g className="face_mouth_parts">
              {parts_with_prefix(props.parts, "mouth_").map((found) =>
                part_image(found, true, "face_mouth_part"),
              )}
            </g>
          )}
        </svg>
      </button>

      {/* pointer-events: none in CSS, so taps fall through to the face button. */}
      <div className="face_caption" aria-live="polite">
        {subtitle === "" ? (
          <p className="face_status">{props.status_label}</p>
        ) : (
          <p className="face_subtitle">
            <span className="face_subtitle_base">{subtitle}</span>
            {/* Same text on top, clipped from the right by the rAF loop. */}
            <span className="face_subtitle_fill" ref={fill_ref} aria-hidden="true">
              {subtitle}
            </span>
          </p>
        )}
      </div>

      {/* Sibling of the face button, not a child: interactive elements cannot
          nest, and hit-testing on a nested one is undefined. */}
      {props.on_exit !== null && (
        <button
          className="face_exit"
          type="button"
          onClick={props.on_exit}
          aria-label="콘솔로 돌아가기"
        >
          <PanelsTopLeft size={18} />
          <span>콘솔</span>
        </button>
      )}
    </div>
  );
}
